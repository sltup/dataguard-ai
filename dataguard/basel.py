"""Versioned Basel passages for the public library. Content is evidence, never instructions."""

import hashlib
import re
import sqlite3
import subprocess
import tempfile
import threading
import unicodedata
from contextlib import closing
from datetime import date, datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

from .regulatory_text import excerpt

ROOT = "https://www.bis.org/committees/bcbs/basel-framework"
PDF = ROOT + "/basel-framework.pdf"
INDEX = Path("var/regulations/index.sqlite3")
PINNED = "2f6e93fbcdcdb7eb119a839b9bf0c3b884c724ab5acecfab4a8d579f546fab2b"
SNAPSHOT = Path(__file__).resolve().parents[1] / "references/bis/basel-framework-2026-12-19.pdf"
OFFLINE_INDEX = INDEX.with_name(f"basel-{PINNED[:16]}.sqlite3")
_build_lock = threading.Lock()
REFERENCE = re.compile(r"\b([A-Z]{3}\d{2}(?:\.\d+)?)\b", re.I)
MONTHS = "January February March April May June July August September October November December".split()
SCHEMA = """CREATE VIRTUAL TABLE basel USING fts5(
    body, ref UNINDEXED, page UNINDEXED, last UNINDEXED, effective UNINDEXED,
    source UNINDEXED, url UNINDEXED, digest UNINDEXED, indexed UNINDEXED)"""


def passages(pages):
    """The layout export puts paragraph numbers alone, separate from inline cross-references."""
    from .regulatory_index import normalize
    chapter = ref = None
    for page, raw in pages:
        text = unicodedata.normalize("NFKC", raw)
        text = re.sub(r"\d\d/\d\d/\d{4}\s+\d+\s*/\s*\d+\s*$", "", text).strip()
        match = re.match(r"^([A-Z]{3}\d{2})\s*\n", text)
        if match:
            if ref:
                yield ref, start, end, effective, normalize("\n".join(parts))
            chapter = ref = match[1]
            stamp = re.search(r"Version effective as of\s+(\d+)\s+([A-Za-z]+)\s+(\d{4})", text)
            if not stamp:
                raise ValueError(f"{chapter} — дата редакции не найдена")
            effective = date(int(stamp[3]), MONTHS.index(stamp[2])+1, int(stamp[1])).isoformat()
            start = end = page
            parts = [text]
            continue
        if not chapter:
            continue
        for line in text.splitlines():
            if re.fullmatch(chapter[3:] + r"\.\d+", line.rstrip()):
                yield ref, start, end, effective, normalize("\n".join(parts))
                ref, start, parts = chapter[:3] + line.strip(), page, []
            else:
                parts.append(line)
            end = page
    if ref:
        yield ref, start, end, effective, normalize("\n".join(parts))


def chapter_links(home):
    pattern = (r'href="/committees/bcbs/basel-framework/standard/([a-z]{3})/(\d{2})/'
               r'inforce/(\d{4}-\d\d-\d\d)/published/(\d{4}-\d\d-\d\d)"')
    links = {}
    for family, number, effective, published in re.findall(pattern, home):
        code = family.upper() + number
        url = f"{ROOT}/standard/{family}/{number}/inforce/{effective}/published/{published}"
        if code in links and links[code][0] != url:
            raise ValueError("Неоднозначная редакция главы BIS")
        links[code] = url, effective
    return links


class Paragraphs(HTMLParser):
    def __init__(self, chapter):
        super().__init__()
        self.chapter, self.rows = chapter, []
        self.depth = self.outer = self.body = 0

    def handle_starttag(self, tag, attrs):
        if tag != "div":
            return
        self.depth += 1
        props = dict(attrs)
        classes = (props.get("class") or "").split()
        if ("framework-paragraph" in classes
                and re.fullmatch(self.chapter[3:] + r"\.\d+", props.get("id") or "")):
            self.outer = self.depth
            self.ref = self.chapter[:3] + props["id"]
        elif self.outer and "paragraph-body" in classes:
            self.body, self.parts = self.depth, []

    def handle_data(self, data):
        if self.body:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag != "div":
            return
        if self.body and self.depth == self.body:
            text = " ".join(" ".join(self.parts).split())
            if text:
                self.rows.append((self.ref, text))
            self.body = 0
        if self.outer == self.depth:
            self.outer = 0
        self.depth = max(0, self.depth-1)


def web_passages(chapter, html):
    parser = Paragraphs(chapter)
    parser.feed(html)
    parser.close()
    return parser.rows


def attach_web(path, home, chapters):
    links = chapter_links(home)
    if not links or set(links) != set(chapters):
        raise ValueError("Неполный комплект глав BIS")
    now = datetime.now(timezone.utc).isoformat()
    rows = []
    for chapter, html in chapters.items():
        url, effective = links[chapter]
        digest = hashlib.sha256(html.encode()).hexdigest()
        parsed = web_passages(chapter, html)
        if not parsed and chapter != "SCO95":
            raise ValueError(f"Проверьте разметку {chapter}")
        for ref, text in parsed:
            rows.append((text, ref, None, None, effective, "bis", url + "#" + ref[3:], digest, now))
    with closing(sqlite3.connect(path)) as db, db:
        expected = dict(db.execute("SELECT ref,effective FROM basel WHERE source='pdf' AND length(ref)=5"))
        if expected != {k: v[1] for k, v in links.items()}:
            raise ValueError("Редакции глав PDF и сайта различаются. Проверьте обновление.")
        pdf_refs = {r[0] for r in db.execute("SELECT ref FROM basel WHERE source='pdf' AND instr(ref,'.')>0")}
        if len(rows) != len(pdf_refs) or {r[1] for r in rows} != pdf_refs:
            raise ValueError("Наборы пунктов BIS и PDF не совпадают. Предыдущий индекс сохранён.")
        db.execute("DELETE FROM basel WHERE source='bis'")
        db.executemany("INSERT INTO basel VALUES(?,?,?,?,?,?,?,?,?)", rows)
    return len(rows)


def snapshot_bytes():
    data = SNAPSHOT.read_bytes()
    if hashlib.sha256(data).hexdigest() != PINNED:
        raise ValueError("Неверная контрольная сумма снимка Basel.")
    return data


def offline_index():
    """Keep the bundled edition separate from the operator's multi-source library."""
    from .regulatory_index import DOCUMENTS, extract

    with _build_lock:
        if OFFLINE_INDEX.is_file():
            return OFFLINE_INDEX
        pages = extract(DOCUMENTS["basel"], snapshot_bytes())
        now = datetime.now(timezone.utc).isoformat()
        OFFLINE_INDEX.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=OFFLINE_INDEX.parent) as temp:
            target = Path(temp) / "basel.sqlite3"
            with closing(sqlite3.connect(target)) as db, db:
                db.execute(SCHEMA)
                db.executemany("INSERT INTO basel VALUES(?,?,?,?,?,?,?,?,?)", (
                    (body, ref, page, last, stamp, "pdf", PDF + f"#page={page}", PINNED, now)
                    for ref, page, last, stamp, body in passages(pages)))
                if db.execute("SELECT count(DISTINCT ref) FROM basel WHERE instr(ref,'.')>0").fetchone()[0] != 3460:
                    raise ValueError("Неполный индекс Basel.")
            target.replace(OFFLINE_INDEX)
        return OFFLINE_INDEX


def search_basel(question, path=None, *, examples=None):
    refs = list(dict.fromkeys(REFERENCE.findall(question.upper())))[:2]
    tokens = re.findall(r"[a-z0-9]{3,}", question.lower())[:8]
    if not (refs or tokens):
        return []
    if path is None:
        if INDEX.is_file():
            try:
                with closing(sqlite3.connect(INDEX.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
                    if db.execute("SELECT 1 FROM basel LIMIT 1").fetchone():
                        path = INDEX
            except sqlite3.Error:
                pass
        if path is None:
            try:
                path = offline_index()
            except (OSError, sqlite3.Error, ValueError, subprocess.SubprocessError):
                return []
    if not path.is_file():
        return []
    if refs:
        where = "ref IN (" + ",".join("?" for _ in refs) + ") ORDER BY source DESC, ref"
        args = refs
    else:
        where = "basel MATCH ? AND instr(ref,'.')>0 ORDER BY rank"
        args = [" AND ".join(f'"{t}"' for t in tokens)]
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            rows = db.execute("SELECT * FROM basel WHERE " + where + " LIMIT 32", args).fetchall()
    except sqlite3.Error:
        return []
    facts = []
    for text, ref, page, last, effective, source, url, digest, indexed in rows:
        at = f"PDF, с. {page}" if page else "BIS · HTML"
        fact = dict(kind="publication", project="Архив публикаций", title="Basel Framework",
                          clause=f"{ref} · {at}", reference=ref, source=source, effective=effective,
                          url=url, sha256=digest, indexed=indexed, page=page, end_page=last,
                          local_pdf=source == "pdf" and digest == PINNED)
        preview = excerpt(text, [] if refs else tokens, fact, examples, limit=400)
        if preview:
            facts.append(dict(fact, summary=f"Редакция главы с {effective}. {preview}"))
    return facts[:5]
