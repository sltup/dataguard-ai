"""Reproducible, offline January 2027 evidence. Keep the December edition independently usable."""
from contextlib import closing
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile

from . import basel, source_markdown

EDITION = "2027-01-01"
PDF = "83a2d979a990b3b1ed2d2471666bc0c7ecf85fa48293d72f6b105aa245b5c15b"
MANIFEST = "1ad33df4f489f863c9e3e28f7bb693bebf5f952e18d51e7ff2b71daa2ec0dab3"
ROOT = Path("var/bis") / EDITION
INDEX = "evidence.sqlite3"
REFERENCE_KEYS = "45c9e03284dfbf9ef5e66c28864f122f0af4a6471c6ed0449e8042096cb42d65"


@lru_cache(maxsize=1)
def page_keys():
    raw=basel.SNAPSHOT.with_name("page-keys-"+EDITION+".txt").read_bytes()
    if sha256(raw).hexdigest()!=REFERENCE_KEYS:
        raise ValueError("Changed Basel page keys")
    return dict(line.split(" ",1) for line in raw.decode("ascii").splitlines())


def correct_passage(ref,start,end,stamp,body):
    row=json.dumps([ref,start,end,stamp,body],ensure_ascii=False,separators=(",",":"))
    return page_keys().get(ref)==sha256(row.encode()).hexdigest()


@lru_cache(maxsize=1)
def chapters():
    raw = Path(__file__).with_name("basel_2027.json").read_bytes()
    if sha256(raw).hexdigest() != MANIFEST:
        raise ValueError("Changed Basel chapter manifest")
    return json.loads(raw)


def locator(ref):
    chapter = ref.split(".")[0]
    meta = chapters()[chapter]
    if ref != chapter and not (re.fullmatch(r"[A-Z]{3}[0-9]{2}\.[1-9][0-9]{0,3}", ref)
                               and int(ref[6:]) <= meta["paragraphs"]):
        raise ValueError("Unknown paragraph")
    return meta["url"] + ("#" + ref[3:] if "." in ref else "")


def supplements(chapter, html):
    """Include standalone headings, tables and unnumbered subpoints in version comparisons."""
    from .basel_text_math import blocks
    return [(b["reference"], b["anchor"], b["text"]) for b in blocks(chapter, html)
            if b["location"] != "paragraph"]


def supplement_digest(rows):
    return sha256(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def verify_chapter(key, html):
    meta = chapters()[key]
    rows = basel.web_passages(key, html)
    if supplement_digest(supplements(key, html)) != meta["supplement_sha256"]:
        raise ValueError(f"{key} table or heading mismatch")
    body = "".join(ref + "\t" + text + "\n" for ref,text in rows)
    if len(rows) != meta["paragraphs"] or sha256(body.encode()).hexdigest() != meta["text_sha256"]:
        raise ValueError(f"{key} text mismatch")
    return rows


def verify_web(folder):
    """Match the numbered body, independently of navigation banners or download times."""
    links = basel.chapter_links((folder/"index.html").read_text(encoding="utf-8"))
    if set(links) != set(chapters()):
        raise ValueError("Incomplete Basel chapter set")
    result = {}
    for key, meta in chapters().items():
        if links[key] != (meta["url"], meta["effective"]):
            raise ValueError(f"{key} edition mismatch")
        src = folder / (key + ".html")
        if src.is_symlink() or src.stat().st_size > 10_000_000:
            raise ValueError("Invalid chapter")
        result.update(verify_chapter(key, src.read_text(encoding="utf-8")))
    return result


def verified_pdf(path):
    if path.is_symlink() or path.stat().st_size > 32*1024**2:
        raise ValueError("Invalid Basel PDF")
    data = path.read_bytes()
    if sha256(data).hexdigest() != PDF:
        raise ValueError("Wrong January Basel edition")
    return data


def passages(pages):
    if len(pages) != 1430 or any(not page.strip() for page in pages):
        raise ValueError("Truncated Basel PDF")
    rows = list(basel.passages(enumerate(pages,1)))
    codes = {chapter for chapter in chapters()}
    codes.update(f"{ch}.{i}" for ch, meta in chapters().items() for i in range(1,meta["paragraphs"]+1))
    if len(rows) != len(codes) or {r[0] for r in rows} != codes:
        raise ValueError("Unexpected Basel paragraph map")
    for ref, start, end, effective, body in rows:
        meta = chapters()[ref[:5]]
        if (effective != meta["effective"] or not 1 <= start <= end <= 1430
                or not correct_passage(ref,start,end,effective,body)
                or len(ref) == 5 and start != meta["page"]):
            raise ValueError("Basel source mismatch")
    return rows


def source_pages(folder=ROOT):
    data = verified_pdf(Path(folder)/"basel-framework.pdf")
    process = subprocess.run(["pdftotext","-layout","-q","-enc","UTF-8","-","-"],
                             input=data, capture_output=True, check=True, timeout=360)
    pages = process.stdout.decode("utf-8").split("\f")
    if not pages[-1].strip():
        pages.pop()
    return pages


def build(folder=ROOT):
    """Only supplied public source files. A failed refresh leaves the previous index intact."""
    folder = Path(folder)
    pages = source_pages(folder)
    web = verify_web(folder)
    rows = passages(pages)
    if set(web) != {ref for ref,*_ in rows if "." in ref}:
        raise ValueError("PDF and HTML coverage differ")
    indexed = datetime.now(timezone.utc).isoformat()
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        dest = Path(temp)
        markdown = source_markdown.write_doc(PDF, pages, dest)
        if len(list(source_markdown.read_pages(markdown))) != len(pages):
            raise ValueError("Incomplete Markdown")
        path = dest/INDEX
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(basel.SCHEMA)
            db.execute("CREATE TABLE originals(ref TEXT PRIMARY KEY, body TEXT, digest TEXT)")
            for ref, start, end, effective, body in rows:
                db.execute("INSERT INTO basel VALUES(?,?,?,?,?,?,?,?,?)",
                           (body,ref,start,end,effective,"pdf",locator(ref),PDF,indexed))
                if ref in web:
                    db.execute("INSERT INTO originals VALUES(?,?,?)",
                               (ref,web[ref],chapters()[ref[:5]]["text_sha256"]))
            db.execute("INSERT INTO basel(basel) VALUES('integrity-check')")
        (dest/(PDF+".md")).replace(folder/(PDF+".md"))
        path.replace(folder/INDEX)
    return dict(pages=len(pages), chapters=len(chapters()), paragraphs=len(web), sha256=PDF,
                markdown=sha256(markdown.encode()).hexdigest())


def search(question, *, examples=None, folder=ROOT):
    """Explicit requests for this date never silently fall back to another edition."""
    from .regulatory_text import excerpt
    from . import basel_library as language
    path = folder / INDEX
    if not path.is_file() or path.is_symlink():
        return []
    refs = list(dict.fromkeys(basel.REFERENCE.findall(question.upper())))[:2]
    terms = []
    if not refs:
        refs, terms = language.lookup_refs(folder, question)
    translate = bool(terms or re.search(r"\b(?:перев(?:од|ед|ест)\w*|русск\w+|translate|translation)\b", question, re.I))
    facts = []
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=1)) as db:
            for ref in refs:
                if len(facts) == 2:
                    break
                row = db.execute("SELECT * FROM basel WHERE ref=? AND digest=? LIMIT 1", (ref,PDF)).fetchone()
                if not row:
                    continue
                text, _, start, last, stamp, _, url, _, indexed = row
                if (stamp != chapters()[ref[:5]]["effective"] or url != locator(ref)
                        or not correct_passage(ref,start,last,stamp,text)):
                    continue
                fact = dict(kind="publication", project="Архив публикаций", title="Basel Framework · 01.01.2027",
                            clause=f"{ref} · PDF · с. {start}", reference=ref, source="pdf", effective=stamp,
                            url=url, sha256=PDF, indexed=indexed, page=start, end_page=last, local_pdf=False)
                original = excerpt(text, [], fact, examples, limit=400)
                if not original:
                    continue
                snippet = original
                if translate:
                    ru = language.translation_for(folder, ref, text)
                    copy = excerpt(ru, terms, fact, None, limit=600) if ru else ""
                    if terms and not copy:
                        continue
                    if copy:
                        fact.update(translation_status=language.VALIDATED, original_excerpt=original,
                                    translation_official=False)
                        snippet = "Неофициальный перевод после машинной проверки. " + copy
                    else:
                        fact.update(translation_status="unavailable")
                        snippet = "Проверенного перевода нет. Оригинал на английском. " + original
                facts.append(dict(fact,summary=f"Редакция главы с {stamp}. {snippet}"))
    except (sqlite3.Error, KeyError, ValueError):
        return []
    return facts


if __name__ == "__main__":
    print(json.dumps(build(), sort_keys=True))
