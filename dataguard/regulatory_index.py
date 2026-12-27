"""Build the local, public-only PDF library with python -m dataguard.regulatory_index."""

import argparse
import hashlib
import re
import sqlite3
import subprocess
import tempfile
import unicodedata
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import httpx

from . import basel
from .regulatory_text import excerpt

ROOT = Path("var/regulations")
INDEX = ROOT / "index.sqlite3"
CBR = "https://www.cbr.ru/Queries/XsltBlock/File/105012/-1/"
BIS = "https://www.bis.org/"
MAX_BYTES = 32 * 1024 * 1024


@dataclass(frozen=True)
class Document:
    title: str
    url: str
    first: int
    last: int
    sha256: str | None  # The consolidated BIS PDF is regenerated with a date on each page.


DOCUMENTS = {
    "cbr": Document("220-И · 26.05.2025", CBR + "2563", 3, 132,
                    "3b4e7a8495e1e866c803388bf42503006c87f2cc52d443740b54a5c126e095b3"),
    "basic": Document("221-И · 26.05.2025", CBR + "2564", 18, 66,
                      "0f923fcf4500095be2e7cb895978c76a99ae680ae9057a1586070c1fc82336bb"),
    "group": Document("729-П · 15.07.2020", CBR + "2220", 30, 55,
                      "d406e262cd231643cd12f42a1ab48916ba61d04bb78d2275a6fa82e85bd83a04"),
    "nkl": Document("864-П · 31.07.2025", CBR + "2574", 9, 50,
                    "db0b0a9a371e5aae1bb836081b0fe1fe5bceab411555e4301be15326dc9b1ea5"),
    "nsfr": Document("596-П · 26.07.2017", CBR + "1914", 49, 64,
                     "198a81072d3d01a731713d09e7a0990854573744622a1c938c9462dbf7630d3a"),
    "nsfr_update": Document("7334-У · 31.03.2026 · изменения 596-П", CBR + "2607", 64, 69,
                            "b3da8aa57cd3dc6f34080ee67b1e2e473aa2eede931ea911fe0443757016739b"),
    "basel": Document("Basel Framework", BIS + "committees/bcbs/basel-framework/basel-framework.pdf", 1, 1430, None),
    "bcbs239": Document("BCBS 239 · 2013", BIS + "publications/201301-guidelines-principles-effective-risk-data-aggregation-and-risk-reporting.pdf",
                        1, 25, "eca689016cde471d8718a6897b08368fbae300ce5f5e6d70fb6838fb64380172"),
}


def download(doc):
    data = bytearray()
    with httpx.stream("GET", doc.url, follow_redirects=False, timeout=60) as response:
        response.raise_for_status()
        for chunk in response.iter_bytes(chunk_size=65536):
            if len(data) + len(chunk) > MAX_BYTES:
                raise ValueError(f"{doc.title} — публикация превышает лимит")
            data.extend(chunk)
    return bytes(data)


def normalize(text):
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"(?<=\d)[\u00ad-]\s*\n\s*(?=\w)", "-", text)
    text = re.sub(r"(?<=[^\W\d_])[\u00ad-]\s*\n(?=\w)", "", text)
    return " ".join(text.replace("\u00ad", "").split())


def extract(doc, data):
    if len(data) > MAX_BYTES or not data.startswith(b"%PDF-"):
        raise ValueError(f"{doc.title} — неверный формат или размер PDF")
    if doc.sha256 and hashlib.sha256(data).hexdigest() != doc.sha256:
        raise ValueError(f"{doc.title} — публикация изменилась, требуется сверка")
    result = subprocess.run(["pdftotext", *(["-layout"] if not doc.sha256 else []), "-q", "-enc", "UTF-8", "-", "-"], input=data,
                            capture_output=True, check=True, timeout=90)
    pages = result.stdout.decode().split("\f")
    if not pages[-1].strip():
        pages.pop()
    from .source_markdown import from_pdf_text
    pages = from_pdf_text(data, pages)
    if len(pages) < doc.last:
        raise ValueError(f"{doc.title} — неполная публикация")
    if not doc.sha256:
        anchors = {1: "The Basel Framework", 139: "4.5% of risk-weighted assets", 789: "3% leverage ratio",
                   823: "situation of financial stress", 912: "at least 100%", 943: "25% of the bank"}
        if len(pages) != doc.last or any(term not in normalize(pages[n-1]) for n, term in anchors.items()):
            raise ValueError("Basel Framework — проверьте новую версию и номера страниц")
        return list(enumerate(pages, 1))
    return [(n, normalize(pages[n-1])) for n in range(doc.first, doc.last+1) if pages[n-1].strip()]


def build(path=INDEX, folder=None):
    """Publish a complete snapshot atomically. No uploaded tables or agent prompts enter this file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        target = Path(temp) / "index.sqlite3"
        with closing(sqlite3.connect(target)) as db, db:
            db.execute("CREATE TABLE sources (key TEXT PRIMARY KEY, title TEXT, url TEXT, sha256 TEXT, indexed TEXT, pages INTEGER)")
            db.execute("CREATE VIRTUAL TABLE pages USING fts5(body, source UNINDEXED, page UNINDEXED)")
            db.execute(basel.SCHEMA)
            for key, doc in DOCUMENTS.items():
                data = (folder / f"{key}.pdf").read_bytes() if folder else download(doc)
                pages = extract(doc, data)
                if not pages:
                    raise ValueError(f"{doc.title} — отсутствует текст")
                db.execute("INSERT INTO sources VALUES (?,?,?,?,?,?)",
                           (key, doc.title, doc.url, hashlib.sha256(data).hexdigest(),
                            datetime.now(timezone.utc).isoformat(), len(pages)))
                if key == "basel":
                    digest = hashlib.sha256(data).hexdigest()
                    now = datetime.now(timezone.utc).isoformat()
                    db.executemany("INSERT INTO basel VALUES(?,?,?,?,?,?,?,?,?)", (
                        (body, ref, page, last, stamp, "pdf", doc.url + f"#page={page}", digest, now)
                        for ref, page, last, stamp, body in basel.passages(pages)))
                db.executemany("INSERT INTO pages VALUES (?,?,?)", ((normalize(body), key, n) for n, body in pages))
        target.replace(path)


def search_pages(question, path=INDEX, *, source=None, examples=None):
    tokens = re.findall(r"[а-яёa-z0-9]{3,}", question.casefold())
    terms = [t for t in tokens if t not in {"как", "что", "где", "какой", "для", "это", "про", "найди", "какие"}]
    # Retain the stem for common Russian case endings, e.g. ликвидность / ликвидности.
    terms = [re.sub(r"(?:ость|ости|остью|остей)$", "ост", t) for t in terms]
    if not path.is_file() or not terms:
        return []
    query = " AND ".join(f'"{t[:48]}"*' for t in dict.fromkeys(terms[:10]))
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            rows = db.execute("""
                SELECT source, page, substr(pages.body,1,64000), sha256, indexed
                FROM pages JOIN sources ON source=key WHERE pages.pages MATCH ? AND (? IS NULL OR source=?) ORDER BY rank LIMIT 32
            """, [query,source,source]).fetchall()
    except sqlite3.Error:
        return []
    hits = []
    for key, page, text, digest, indexed in rows:
        if key not in DOCUMENTS:
            continue
        fact = {"kind": "publication", "project": "Архив публикаций", "title": DOCUMENTS[key].title,
                "clause": f"PDF, с. {page}", "url": DOCUMENTS[key].url + f"#page={page}",
                "sha256": digest, "indexed": indexed, "page": page}
        preview = excerpt(text, terms[:10], fact, examples)
        if preview:
            hits.append(dict(fact,summary=f"Фрагмент публикации, применимость требует сверки. {preview}"))
    return hits[:5]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-dir", type=Path, help="Local PDFs named after the manifest keys")
    build(folder=parser.parse_args().from_dir)
    with closing(sqlite3.connect(INDEX)) as db:
        for title, count in db.execute("SELECT title, pages FROM sources"):
            print(f"{title} — {count}")
