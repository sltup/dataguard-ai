"""Build the agent's read-only chapter and paragraph search from verified local Markdown."""

from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import unicodedata

from . import basel, basel_evidence as evidence, source_markdown

_LOCK = threading.RLock()
_current = None
_FOOTER = re.compile(r"\d\d/\d\d/\d{4}\s+\d+\s*/\s*\d+\s*$")
# Only the seven numeric line wraps verified in this exact edition. Do not repair
# the underlying evidence or apply general-purpose edits to amounts or formulas.
_WRAPS = {235:("5business","5-business"), 237:("10business","10-business"),
          616:("0.25year","0.25-year"), 677:("12- month","12-month"),
          883:("30day","30-day"), 884:("30day","30-day"), 1301:("12- month","12-month")}


def _snapshot_line(text):
    """Match the December 2026 Markdown conversion used for the pinned graphic and text maps."""
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"(?<=\w)[\u00ad-]\s*\n(?=\w)", "", text)
    return " ".join(text.replace("\u00ad", "").split())


def prepare(folder=None):
    """Only a clean installation needs a one-time conversion. Never replace an unknown copy."""
    from .regulatory_index import DOCUMENTS, extract
    folder = evidence.MARKDOWN if folder is None else folder
    path = folder / (basel.PINNED + ".md")
    with _LOCK:
        if path.is_symlink():
            raise ValueError("Unexpected Markdown link")
        if path.exists():
            return path
        pages = extract(DOCUMENTS["basel"], basel.snapshot_bytes())
        if [n for n,_ in pages] != list(range(1,1431)):
            raise ValueError("Incomplete Basel conversion")
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=folder) as temp:
            temp = Path(temp)
            source_markdown.write_doc(basel.PINNED, [_snapshot_line(body) for _,body in pages], temp)
            evidence.read_markdown(temp)
            # Atomic publication without replacing a concurrently supplied source.
            try:
                path.hardlink_to(temp / path.name)
            except FileExistsError:
                evidence.read_markdown(folder)
        return path


def verified_document(folder):
    """The shared discovery index must consume the very same Markdown as paragraph search."""
    path = prepare(folder)
    if path.stat().st_size>16*1024**2:
        raise ValueError("Oversized Basel source")
    text = path.read_text("utf-8")
    evidence.checked_markdown(text)
    return text


def passages(pages):
    """Split numbered paragraphs, preserving layout-free references and continuation pages."""
    from .regulatory_index import normalize
    meta = evidence.shipped()
    chapters = meta["chapters"]
    if (len(pages)!=meta["pages"] or
            any(n!=i or not body.strip() for i,(n,body) in enumerate(pages,1)) or
            evidence.headings(pages)!={ch:(d["start_page"],d["effective"]) for ch,d in chapters.items()}):
        raise ValueError("Incomplete Markdown or wrong Basel edition")
    starts = {d["start_page"]:ch for ch,d in chapters.items()}
    figures = {}
    for item in meta["assets"]:
        ref = item["reference"]
        figures[ref] = max(item["page"], figures.get(ref,0))

    def finish():
        # A word broken across physical pages must retain its internal hyphen, e.g. SEC-SA.
        text = re.sub(r"(?<=\w)-\n(?=[A-Za-z])", "-", "\n".join(parts))
        return (ref, start, max(last,figures.get(ref,0)), chapters[chapter]["effective"],
                normalize(text))

    def check_count():
        if number!=chapters[chapter]["paragraphs"]:
            raise ValueError("Missing Basel paragraph")

    chapter = None
    for page,raw in pages:
        text = _FOOTER.sub("",raw).strip()
        if page in _WRAPS:
            text = text.replace(*_WRAPS[page])
        if page in starts:
            if chapter:
                check_count()
                yield finish()
            chapter = ref = starts[page]
            marker = re.compile(r"(?<!\S)"+chapter[3:]+r"\.(\d+)(?!\S)")
            number = 0
            start = last = page
            parts = [text]
            continue
        if not chapter:
            continue
        pos = 0
        for match in marker.finditer(text):
            preceding = text[pos:match.start()].strip()
            if preceding:
                parts.append(preceding)
                last = page
            yield finish()
            number += 1
            # The pinned HTML and page 1346 both print BCP02.11 before BCP02.10.
            expected = {10:11,11:10}.get(number,number) if chapter=="BCP02" else number
            if match[1]!=str(expected):
                raise ValueError("Non-sequential Basel paragraph")
            ref = chapter[:3]+match[0]
            start = last = page
            parts = []
            pos = match.end()
        if rest := text[pos:].strip():
            parts.append(rest)
            last = page
    check_count()
    yield finish()


def _stat(path):
    s = path.stat()
    return path.absolute(), s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def index():
    """Rebuild once per process or after any source/cache change. No user text is persisted."""
    global _current
    with _LOCK:
        path = prepare()
        target = basel.OFFLINE_INDEX
        source = _stat(path)
        if (_current and _current[0]==source and target.is_file() and
                not target.is_symlink() and _current[1]==_stat(target)):
            return target, _current[2]
        pages,digest = evidence.read_markdown(path.parent)
        chapters = evidence.shipped()["chapters"]
        now = datetime.now(timezone.utc).isoformat()
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as temp:
            out = Path(temp) / "index.sqlite3"
            with closing(sqlite3.connect(out)) as db, db:
                db.execute(basel.SCHEMA)
                db.execute("CREATE TABLE refs (code TEXT PRIMARY KEY, id INTEGER NOT NULL UNIQUE) WITHOUT ROWID")
                for ref,page,last,stamp,body in passages(pages):
                    url = chapters[ref[:5]]["url"] + ("#"+ref[3:] if "." in ref else "")
                    inserted = db.execute("INSERT INTO basel VALUES(?,?,?,?,?,?,?,?,?)",
                                          (body,ref,page,last,stamp,"markdown",url,basel.PINNED,now))
                    db.execute("INSERT INTO refs VALUES(?,?)",(ref,inserted.lastrowid))
                if db.execute("SELECT COUNT(*) FROM refs").fetchone()[0]!=3584:
                    raise ValueError("Incomplete Markdown index")
                db.execute("INSERT INTO basel(basel) VALUES('integrity-check')")
            if source!=_stat(path):
                raise ValueError("Markdown changed while indexing")
            out.replace(target)
        _current = source, _stat(target), digest
        return target, digest


if __name__=="__main__":
    path, digest = index()
    print("Basel Markdown", digest, path)
