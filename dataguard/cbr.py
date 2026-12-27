"""Public Bank of Russia catalogue. No user data or external model calls."""
import argparse
import gzip
import hashlib
import io
import json
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from datetime import date, datetime, timedelta, timezone
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile, ZipInfo

import httpx

from . import cbr_notes
from .regulatory_index import normalize
from .regulatory_text import excerpt
from .reporting_guides import CODE, LABELS, normalize_numbers, references, relation, relation_request

ROOT = Path("var/cbr")
HOME = "https://cbr.ru/na/"
LIMIT = 256 * 1024 * 1024
PART_SIZE = 48 * 1024**2


def allowed(url):
    u = urlsplit(url)
    return (u.scheme == "https" and u.netloc in {"cbr.ru", "www.cbr.ru"}
            and ".." not in u.path and u.path.lower().startswith(("/crosscut/lawacts/", "/queries/", "/content/", "/statichtml/", "/na/", "/publ/vestnik/", "/ref/vestnik/", "/banking_sector/acts/", "/psystem/acts/", "/analytics/na_vr/")))


class Parser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.items = []
        self.field = ""
        self.depth = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = a.get("class", "").split()
        if "cross-result" in cls:
            self.items.append(dict(id=a.get("data-doc-id", ""), number="", date="", title="", source="", subtitle="", url=""))
            self.field = ""
        if not self.items:
            return
        if self.field:
            if tag == self.tag:
                self.depth += 1
        elif tag == "a" and a.get("href") and not self.items[-1]["url"]:
            self.items[-1]["url"] = urljoin(HOME, a["href"])
            self.field, self.tag, self.depth = "title", tag, 1
        elif cls and cls[0] in ("number", "date", "source", "subtitle"):
            self.field, self.tag, self.depth = cls[0], tag, 1

    def handle_data(self, data):
        if self.field:
            self.items[-1][self.field] += data

    def handle_endtag(self, tag):
        if self.field and self.tag == tag:
            self.depth -= 1
            if not self.depth:
                self.field = ""


def parse(html):
    parser = Parser()
    parser.feed(html)
    for row in parser.items:
        row.update({k: " ".join(v.split()) for k, v in row.items()})
        if not row["id"]:
            row["id"] = "official" + row["url"].split("/")[-1]
            row["source"] = row["title"].split("«")[0].strip()[:65]
        row["number"] = row["number"].removeprefix("№").strip()
        match = re.search(r"(\d\d)\.(\d\d)\.(\d{4})", row["date"])
        if match:
            row["date"] = "-".join(reversed(match.groups()))
    return parser.items


def validate(rows, count):
    if not count or len(rows) != count or len({r["id"] for r in rows}) != count:
        raise ValueError(f"Expected {count}, received {len(rows)}, unique {len({r['id'] for r in rows})}")
    if not all(re.fullmatch(r"(?:official)?[0-9]+", r["id"]) for r in rows):
        raise ValueError("Invalid catalogue identifier")


def fetch(client, url, redirects=0):
    if not allowed(url) or redirects > 4:
        raise ValueError("Unexpected source")
    for attempt in range(3):
        time.sleep(0.25)
        try:
            with client.stream("GET", url) as response:
                if response.has_redirect_location:
                    return fetch(client, urljoin(url, response.headers["location"]), redirects+1)
                response.raise_for_status()
                result = bytearray()
                for part in response.iter_bytes(65536):
                    result.extend(part)
                    if len(result) > LIMIT:
                        raise ValueError("Size limit")
                return bytes(result)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (429, 500, 502, 503, 504) or attempt == 2:
                raise
            time.sleep(30 if exc.response.status_code == 429 else 2 ** attempt)
        except httpx.TransportError:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def save(path, data):
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        tmp = Path(folder) / path.name
        tmp.write_bytes(data)
        tmp.replace(path)


def catalog(root=ROOT):
    root.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=40) as client, ThreadPoolExecutor(3) as pool:
        first = fetch(client, HOME).decode("utf-8-sig")
        count = int(re.search(r'class="results_counter">\s*(\d+)', first)[1])
        block = re.search(r'/Crosscut/LawActs/Page/(\d+)\?', first)[1]
        rows = parse(first)
        size = len(rows)
        print("catalog", count, size, flush=True)

        def page(n):
            url = f"https://cbr.ru/Crosscut/LawActs/Page/{block}?Date.Time=Any&Page={n}"
            return parse(fetch(client, url).decode("utf-8-sig"))

        for i, batch in enumerate(pool.map(page, range(1, (count+size-1)//size)), 1):
            rows.extend(batch)
            if i % 50 == 0:
                print(i, len(rows), flush=True)
        validate(rows, count)
        snapshot = dict(fetched=datetime.now(timezone.utc).isoformat(), count=count, items=rows)
        save(root / "catalog.json", json.dumps(snapshot, ensure_ascii=False, indent=2).encode())


def merge(items, publications):
    result = list(items)
    known = {(r["number"], r["date"]): i for i, r in enumerate(items)}
    for pub in publications:
        key = pub["number"], pub["date"]
        if key not in known:
            result.append(pub)
        else:
            i = known[key]
            row = result[i]
            url = row["url"]
            if url.startswith(HOME) or "/vestnik/" in url.lower() or "/acts/" in url.lower():
                url = pub["url"]
            result[i] = {**row, "url":url, "official":pub["url"], "subtitle":pub["subtitle"]}
    return result


def supplement(root=ROOT):
    snapshot = json.loads((root / "catalog.json").read_text())
    def period(start, end):
        url = ("https://cbr.ru/analytics/na_vr/?UniDbQuery.Posted=True"
               f"&UniDbQuery.From={start:%d.%m.%Y}&UniDbQuery.To={end:%d.%m.%Y}")
        html = fetch(client, url).decode("utf-8-sig")
        items = parse(html)
        if len(items) >= 200 and start < end:
            mid = start + (end - start) // 2
            return period(start, mid) + period(mid + timedelta(days=1), end)
        if not items or len(items) >= 200:
            raise ValueError(url)
        return items

    with httpx.Client(timeout=45) as client:
        records = period(date(2016, 2, 4), date.today())
    validate(records, len(records))
    combined = merge(snapshot["items"], records)
    validate(combined, len(combined))
    print("official", len(records), "merged", len(combined))
    snapshot.update(items=combined, count=len(combined), official=len(records), primary=snapshot["count"])
    save(root / "combined.json", json.dumps(snapshot, ensure_ascii=False, indent=2).encode())


def format_of(data):
    if data.startswith(b"%PDF-"):
        return "pdf"
    if data.startswith(b"Rar!\x1a\x07"):
        return "rar"
    if data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "ole"
    if data.startswith(b"PK\x03\x04"):
        try:
            with ZipFile(io.BytesIO(data)) as z:
                if "word/document.xml" in z.namelist():
                    return "docx"
                return "zip"
        except BadZipFile:
            pass
    raise ValueError("Unexpected file signature")


def document_text(data):
    from defusedxml.ElementTree import fromstring
    from .rule_documents import W
    with ZipFile(io.BytesIO(data)) as z:
        info = z.getinfo("word/document.xml")
        if info.file_size > 32 * 1024**2 or info.flag_bits & 1:
            raise ValueError("Unsafe document")
        body = fromstring(z.read(info), forbid_dtd=True)
    return [normalize("".join(t.text or "" for t in p.iter(W+"t"))) for p in body.iter(W+"p")]


def existing(path):
    return next((file for file in (path, path.with_suffix(".attachment")) if file.exists()), path)


def archive(client, row, folder, refresh=False):
    if row["url"] == HOME or not allowed(row["url"]) or not re.fullmatch(r"(?:official)?[0-9]+", row["id"]):
        raise ValueError("Invalid source")
    key = hashlib.sha256(row["url"].encode()).hexdigest()[:16]
    path = existing(folder / f"{row['id']}-{key}.pdf")
    if refresh or not path.exists():
        data = fetch(client, row["url"])
        kind = format_of(data)
        path = path.with_suffix(".pdf" if kind == "pdf" else ".attachment")
        save(path, data)
    return path


def snapshot_at(root):
    primary = json.loads((root / "catalog.json").read_text())
    path = root / "combined.json"
    if path.exists():
        combined = json.loads(path.read_text())
        if combined["fetched"] == primary["fetched"]:
            return combined
    return primary


def download(root=ROOT, refresh=False, extra=False):
    snapshot = snapshot_at(root)
    if extra:
        original = {r["id"]:r["url"] for r in json.loads((root / "catalog.json").read_text())["items"]}
        snapshot["items"] = [r for r in snapshot["items"] if original.get(r["id"]) != r["url"]]
        snapshot["count"] = len(snapshot["items"])
    validate(snapshot["items"], snapshot["count"])
    folder = root / "files"
    folder.mkdir(exist_ok=True)
    failed = {}
    with httpx.Client(timeout=50) as client, ThreadPoolExecutor(3 if extra else 5) as pool:
        def retrieve(row):
            try:
                archive(client, row, folder, refresh)
            except httpx.HTTPStatusError as exc:
                return str(exc.response.status_code)
            except (ValueError, httpx.TransportError) as exc:
                return type(exc).__name__

        for i, (row, error) in enumerate(zip(snapshot["items"], pool.map(retrieve, snapshot["items"])), 1):
            if error:
                failed[row["id"]] = error
            if i % 100 == 0:
                print(i, "failed", len(failed), flush=True)
    save(root / ("extra_failed.json" if extra else "failed.json"), json.dumps(failed).encode())
    print("errors", len(failed))


def pages(data, cache):
    cache.mkdir(exist_ok=True)
    path = cache / (hashlib.sha256(data).hexdigest()+".json.gz")
    if path.exists():
        return json.loads(gzip.decompress(path.read_bytes()))
    result = subprocess.run(["pdftotext", "-q", "-enc", "UTF-8", "-", "-"],
                            input=data, capture_output=True, check=True, timeout=480)
    parts = result.stdout.decode().split("\f")
    if parts and not parts[-1].strip():
        parts.pop()
    from .source_markdown import from_pdf_text
    parts = from_pdf_text(data, parts)
    texts = [normalize(t) for t in parts]
    save(path, gzip.compress(json.dumps(texts, ensure_ascii=False).encode(), compresslevel=2))
    return texts


def analyze(row):
    title = row["title"].lower()
    flags = []
    for key, pattern in [("amendment", r"внесени[ия] изменени|изменени[яй] в "),
                         ("repeal", r"утративш|отмен[аеуы] |недействующ"),
                         ("capital", r"капитал|собственных средств"),
                         ("liquidity", r"ликвидност|стабильного финансирования"),
                         ("concentration", r"концентраци|крупных кредитных рисков"),
                         ("reporting", r"отчетност|отчётност|бухгалтерск")]:
        if re.search(pattern, title):
            flags.append(key)
    refs = sorted(references(title))
    return dict(flags=flags, references=refs)


def changes(before, after):
    return dict(new=sorted(after.keys()-before.keys()), missing=sorted(before.keys()-after.keys()),
                changed=sorted(k for k in before.keys() & after.keys() if before[k] != after[k]))


def local_path(row, root):
    key = hashlib.sha256(row["url"].encode()).hexdigest()[:16]
    return existing(root / "files" / f"{row['id']}-{key}.pdf")


def checked(path):
    if path.stat().st_size > LIMIT:
        raise ValueError("PDF exceeds size limit")
    data = path.read_bytes()
    format_of(data)
    return data


def connection(root):
    path = (root / "index.sqlite3").resolve()
    return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True))


def russian_text(text):
    if re.search(r"ÂÅÑÒÍÈÊ|ÁÀÍÊÀ ÐÎÑÑÈÈ|Áàíêà Ðîññèè", text):
        return text.translate(str.maketrans({n: bytes([n]).decode("cp1251") for n in range(192, 256)}))
    return text


def legacy_text(data):
    """Read only one bounded DOC in memory. Never unpack paths or run Office."""
    if data.startswith(b"PK"):
        with ZipFile(io.BytesIO(data)) as z:
            members = z.infolist()
            if len(members) != 1:
                return []
            item = members[0]
            if (not item.filename.lower().endswith(".doc") or item.file_size > 32*1024**2
                    or item.flag_bits & 1 or item.compress_type not in (0, 8)):
                return []
            data = z.read(item)
    if not data.startswith(bytes.fromhex("d0cf11e0a1b11ae1")) or len(data) > 32*1024**2:
        return []
    if tool := shutil.which("antiword"):
        command = [tool, "-m", "UTF-8.txt", "-"]
    elif tool := shutil.which("textutil"):
        command = [tool, "-convert", "txt", "-format", "doc", "-noload", "-stdin", "-stdout"]
    else:
        return []
    result = subprocess.run(command, input=data, capture_output=True, check=True, timeout=30)
    return [normalize(line) for line in russian_text(result.stdout.decode()).splitlines() if line.strip()]


def index_text(data, cache):
    kind = format_of(data)
    try:
        if kind in {"zip", "ole"}:
            lines = legacy_text(data)
            return ("doc", lines) if lines else ("attachment", [])
        if kind == "docx":
            return kind, document_text(data)
        if kind == "pdf":
            texts = pages(data, cache)
            return ("pdf", texts) if any(len(t) >= 8 for t in texts) else ("scan", [])
    except (subprocess.SubprocessError, ValueError, BadZipFile, SyntaxError):
        return "unreadable", []
    return "attachment", []


def build(root=ROOT):
    snapshot = snapshot_at(root)
    validate(snapshot["items"], snapshot["count"])
    previous = {}
    db_old_pdf = {}
    target = root / "index.sqlite3"
    if target.exists():
        with connection(root) as db:
            db_old_pdf = dict(db.execute("SELECT id, digest FROM acts"))
            previous = dict(db.execute("SELECT id, fingerprint FROM acts"))
    current = {}
    seen = set()
    with tempfile.TemporaryDirectory(dir=root) as folder:
        tmp = Path(folder) / target.name
        with closing(sqlite3.connect(tmp)) as db, db:
            db.executescript("""
                CREATE TABLE acts(id TEXT PRIMARY KEY, number TEXT, stamp TEXT, title TEXT, kind TEXT,
                    url TEXT, digest TEXT, status TEXT, review TEXT, fetched TEXT, fingerprint TEXT);
                CREATE INDEX by_number ON acts(number);
                CREATE TABLE links(target TEXT, act TEXT);
                CREATE INDEX by_target ON links(target);
                CREATE VIRTUAL TABLE fulltext USING fts5(body, act UNINDEXED, page UNINDEXED);
                CREATE VIRTUAL TABLE titles USING fts5(title, act UNINDEXED);
                CREATE TABLE delta(action TEXT, id TEXT);
            """)
            for row in snapshot["items"]:
                doc = row["id"]
                path = local_path(row, root)
                status, digest = "metadata", None
                if allowed(row["url"]) and path.is_file():
                    data = checked(path)
                    digest = hashlib.sha256(data).hexdigest()
                    status, texts = index_text(data, root / "text")
                    issue = "/vestnik/" in row["url"].lower()
                    if status == "doc" and "вестникбанкароссии" in "".join(texts[:8]).lower().replace(" ", ""):
                        issue = True
                        status = "issue_doc"
                    if issue and status == "pdf":
                        status = "issue"
                    if not issue or digest not in seen:
                        db.executemany("INSERT INTO fulltext VALUES (?,?,?)",
                                       ((t, doc, n) for n, t in enumerate(texts, 1) if t))
                    seen.add(digest)
                elif doc in previous and db_old_pdf.get(doc):
                    raise ValueError("Missing previously available PDF " + doc)
                db.execute("INSERT INTO titles VALUES(?,?)", (row["title"], doc))
                review = analyze(row)
                review["subtitle"] = row["subtitle"]
                current[doc] = hashlib.sha256(json.dumps([row, digest], sort_keys=True).encode()).hexdigest()
                db.execute("INSERT INTO acts VALUES(?,?,?,?,?,?,?,?,?,?,?)", (
                    doc, row["number"].upper(), row["date"], row["title"], row["source"], row["url"],
                    digest, status, json.dumps(review, ensure_ascii=False), snapshot["fetched"], current[doc]))
                db.executemany("INSERT INTO links VALUES (?,?)", ((ref, doc) for ref in review["references"]))
            if previous:
                for action, ids in changes(previous, current).items():
                    db.executemany("INSERT INTO delta VALUES (?,?)", ((action, i) for i in ids))
            db.execute("INSERT INTO fulltext(fulltext) VALUES('optimize')")
        tmp.replace(target)


def report(root=ROOT):
    with connection(root) as db:
        return {
            "catalogue": db.execute("SELECT COUNT(*) FROM acts").fetchone()[0],
            "files": db.execute("SELECT COUNT(DISTINCT digest) FROM acts").fetchone()[0],
            "status": dict(db.execute("SELECT status, COUNT(*) FROM acts GROUP BY status")),
            "delta": dict(db.execute("SELECT action, COUNT(*) FROM delta GROUP BY action")),
            "topics": dict(db.execute("""SELECT f.value, COUNT(*) FROM acts, json_each(review,'$.flags') f
                                          GROUP BY f.value""")),
            "passages": db.execute("SELECT COUNT(*) FROM fulltext").fetchone()[0],
            "references": db.execute("SELECT COUNT(*) FROM links").fetchone()[0],
        }


def text_quality(sample):
    """Triage Russian OCR for review, never infer enforceability from this signal."""
    if not sample.strip():
        return "empty"
    letters = sum(ch.isalpha() for ch in sample)
    if letters < 300:
        return "short"
    return "low_cyrillic" if len(re.findall("[а-яА-ЯёЁ]", sample)) < letters * 0.6 else "text"


def quality_by_file(db):
    samples = {}
    for digest, text in db.execute("""SELECT digest, substr(body,1,6000) FROM fulltext
                                      JOIN acts ON act=id ORDER BY fulltext.rowid"""):
        if len(samples.get(digest, "")) < 6000:
            samples[digest] = (samples.get(digest, "") + text)[:6000]
    return {digest:text_quality(text) for digest,text in samples.items()}


def export_review(root=ROOT):
    with connection(root) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("""SELECT id, action, number, stamp, kind, title, url, status, digest, review
                             FROM acts LEFT JOIN delta USING(id) ORDER BY stamp DESC""")
        quality = quality_by_file(db)
        review = [{**dict(row), "review":json.loads(row["review"]),
                   "text_quality": quality.get(row["digest"], "empty" if row["digest"] else "no_file")}
                  for row in rows]
        review.extend(dict(id=row[0], action="missing") for row in db.execute(
            "SELECT id FROM delta WHERE action='missing'"))
    save(root / "review.json", json.dumps(review, ensure_ascii=False, indent=2).encode())


def verified_docs():
    from .regulatory_index import DOCUMENTS, CBR
    return {key: doc for key, doc in DOCUMENTS.items() if doc.url.startswith(CBR)}


def install_verified(path, root):
    """Keep the text edition and its original page numbers together."""
    from .regulatory_index import extract
    with tempfile.TemporaryDirectory(dir=root) as tmp, ZipFile(path) as archive:
        target = Path(tmp) / "verified.sqlite3"
        with closing(sqlite3.connect(target)) as db, db:
            db.execute("CREATE TABLE sources(key TEXT PRIMARY KEY, sha256 TEXT, indexed TEXT, original BLOB)")
            db.execute("CREATE VIRTUAL TABLE pages USING fts5(body, source UNINDEXED, page UNINDEXED)")
            for key, doc in verified_docs().items():
                name = key + ".pdf"
                if name not in archive.namelist() or archive.getinfo(name).file_size > 32*1024**2:
                    raise ValueError("Missing or oversized text edition")
                data = archive.read(name)
                if hashlib.sha256(data).hexdigest() != doc.sha256:
                    raise ValueError("Unexpected text edition")
                db.execute("INSERT INTO sources VALUES(?,?,?,?)",
                           (key, doc.sha256, datetime.now(timezone.utc).isoformat(), data))
                db.executemany("INSERT INTO pages VALUES(?,?,?)",
                               ((text,key,n) for n,text in extract(doc,data)))
        target.replace(root / "verified.sqlite3")


def verified_key(doc):
    return "verified" + doc.url.rsplit("/", 1)[1]


def pdf(doc, digest):
    for key, publication in verified_docs().items():
        if doc == verified_key(publication) and digest == publication.sha256:
            path = (ROOT / "verified.sqlite3").resolve()
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                row = db.execute("SELECT original FROM sources WHERE key=?", (key,)).fetchone()
            if row and hashlib.sha256(row[0]).hexdigest() == digest:
                return row[0]
            raise ValueError("Missing text edition")
    if not re.fullmatch(r"(?:official)?[0-9]+", doc) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("Invalid document ID")
    with connection(ROOT) as db:
        row = db.execute("SELECT url FROM acts WHERE id=? AND digest=? AND status IN ('pdf','scan','issue')", (doc, digest)).fetchone()
    if not row:
        raise ValueError("Unknown version")
    data = checked(local_path(dict(id=doc, url=row[0]), ROOT))
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Invalid document hash")
    return data


PAGE = re.compile(r"(?<!\w)(?:СТРАНИЦ[АЕУЫ]?|СТР\.?|С\.|PAGE)\s*№?\s*(\d+)(?!\w)")


def page_request(question, *, examples=None):
    """Use physical page numbers of the standalone original, including blank pages."""
    normalized = normalize_numbers(question).replace("–", "-").replace("‑", "-")
    numbers = set(CODE.findall(normalized))
    requested = list(PAGE.finditer(normalized))
    if not requested or not numbers:
        return None
    suffix = normalized[requested[0].end():]
    if (len(numbers) != 1 or len(requested) != 1
            or re.match(r"\s*(?:[-—,.]|ПО\b|И\b)\s*\d+(?![\d-])", suffix)):
        return [], "Укажи один номер акта и одну страницу, например «590-П, стр. 42»."
    number = numbers.pop()
    try:
        with connection(ROOT) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("SELECT * FROM acts WHERE number=? LIMIT 2", (number,)).fetchall()
        if len(rows) != 1 or rows[0]["status"] not in {"pdf", "scan"}:
            return [], f"Для {number} нет однозначного отдельного PDF. Сверь номер и дату акта в каталоге."
        row = dict(rows[0])
        if not local_path(row, ROOT).is_file():
            return [], "Локальный PDF отсутствует. Восстанови библиотеку из архива."
        # The cache preserves physical positions, unlike the text index which omits blanks.
        path = ROOT / "text" / (row["digest"] + ".json.gz")
        with gzip.open(path, "rb") as stream:
            raw = stream.read(32 * 1024**2 + 1)
        if len(raw) > 32 * 1024**2:
            return [], "Кэш документа слишком велик для постраничного просмотра."
        texts = json.loads(raw)
        if not isinstance(texts, list) or not texts:
            return [], "Не удалось проверить число страниц в оригинале."
        page = int(requested[0][1])
        if not 1 <= page <= len(texts):
            return [], f"В PDF {number} доступны страницы 1–{len(texts)}. Уточни номер страницы."
        body = texts[page - 1]
        if not isinstance(body, str):
            return [], "Не удалось прочитать страницу. Проверь локальный индекс."
    except (OSError, EOFError, ValueError, sqlite3.Error):
        return [], "Не удалось проверить страницу. Проверь локальный индекс и кэш Банка России."

    ocr = ROOT / "ocr.sqlite3"
    recognized = None
    if ocr.is_file():
        try:
            with closing(sqlite3.connect(ocr.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
                recognized = db.execute("SELECT body FROM ocr WHERE digest=? AND page=? LIMIT 1",
                                        (row["digest"],page)).fetchone()
        except sqlite3.Error:
            pass
    if recognized and recognized[0].strip():
        body = recognized[0]
        note = "OCR · сверь числа и даты с оригиналом."
    elif not body.strip():
        note = "На странице нет текста для поиска. Открой оригинал или запусти OCR."
    elif text_quality(body) == "low_cyrillic":
        body = ""
        note = "Текст распознан ненадёжно. Сверь страницу оригинала или запусти OCR."
    else:
        note = "Фрагмент оригинала. Проверь применимость."
    row.update(page=page, excerpt=body)
    hit = card(row)
    location = f"PDF · с. {page} из {len(texts)}"
    preview = excerpt(body, [], hit, examples, limit=390)
    if body and not preview:
        return [], "На странице нет подходящего фрагмента. Сверь исходную публикацию."
    hit.update(page_count=len(texts), clause=location,
               summary=f"{hit['title']} · {location}. {note} {preview}".strip())
    return [hit], None


def search_terms(question):
    tokens = re.findall(r"[а-яёa-z0-9]{3,}", CODE.sub("", question).lower())
    skip = {"как", "что", "где", "какой", "для", "это", "про", "найди", "какие", "документ",
            "текст", "цбр", "банка", "россии", "покажи", "положение", "инструкция", "указание", "pdf"}
    return [re.sub(r"ость$|ости$|остью$", "ост", t) for t in tokens if t not in skip]


def search(question, *, examples=None):
    question = normalize_numbers(question)
    numbers = references(question)
    if len(numbers) > 1:
        return []
    exact = next(iter(numbers), None)
    related = exact and relation_request(question)
    terms = search_terms(question)
    if terms and exact and not related:
        from .regulatory_index import search_pages
        for key, publication in verified_docs().items():
            if publication.title.split()[0] == exact:
                hits = search_pages(" ".join(terms), ROOT / "verified.sqlite3", source=key, examples=examples)
                if hits:
                    return [dict(hit, cbr_pdf=verified_key(publication)) for hit in hits]
    try:
        with connection(ROOT) as db:
            db.row_factory = sqlite3.Row
            if re.fullmatch(r"(?:ОБНОВЛЕНИЯ|ИЗМЕНЕНИЯ) ЦБ(?: РФ)?[?]?", question.strip()):
                rows = db.execute("""SELECT acts.*, NULL AS page, '' AS excerpt, action FROM acts
                    JOIN delta USING(id) ORDER BY stamp DESC LIMIT 8""").fetchall()
                return [card(r, "Новая запись" if r["action"] == "new" else "Изменилась карточка или файл")
                        for r in rows]
            if not exact and re.fullmatch(r"[А-Я0-9][А-Я0-9./@-]{2,64}", question) and re.search(r"\d", question):
                exact, terms = question, []
            if related:
                return _related(db, exact, related, cbr_notes.point_filter(question))
            elif terms:
                query = " AND ".join(f'"{t[:48]}"*' for t in terms[:8])
                ocr = ROOT / "ocr.sqlite3"
                if exact and ocr.exists():
                    try:
                        db.execute("ATTACH DATABASE ? AS scans", (ocr.resolve().as_uri() + "?mode=ro",))
                        matches = db.execute("""SELECT acts.*, ocr.page, substr(ocr.body,1,64000) AS excerpt
                            FROM scans.ocr JOIN acts ON acts.digest=ocr.digest WHERE ocr MATCH ?
                            AND acts.number=? ORDER BY rank LIMIT 32""", (query,exact)).fetchall()
                        if matches:
                            hits = _passages(matches, terms, examples, "OCR · возможны ошибки, сверь страницу оригинала")
                            if hits:
                                return hits
                    except sqlite3.Error:
                        pass
                rows = db.execute("""SELECT acts.*, page, substr(fulltext.body,1,64000) AS excerpt
                    FROM fulltext JOIN acts ON act=id WHERE fulltext MATCH ?
                    AND (? IS NULL OR (number=? AND status IN ('pdf','docx','doc'))) ORDER BY rank LIMIT 32""",
                                  (query, exact, exact)).fetchall()
                if rows:
                    return _passages(rows, terms, examples)
                if not rows:
                    rows = db.execute("""SELECT acts.*, NULL AS page, '' AS excerpt
                        FROM titles JOIN acts ON act=id WHERE titles MATCH ?
                        AND (? IS NULL OR number=?) ORDER BY rank LIMIT 5""", (query, exact, exact)).fetchall()
            elif exact:
                rows = db.execute("""SELECT *, CASE WHEN status='pdf' THEN 1 END AS page, '' AS excerpt
                    FROM acts WHERE number=? ORDER BY stamp DESC LIMIT 5""", (exact,)).fetchall()
            else:
                return []
    except sqlite3.Error:
        return []
    return [card(r) for r in rows]


def reviewed_amendment(row, root, target, category):
    """Return a page guide and the exact bytes it describes, or no guide."""
    number = row["number"]
    if (target != "590-П" or category != "amendment" or number not in cbr_notes.PINS
            or row["status"] not in ("pdf", "scan") or row["digest"] != cbr_notes.PINS[number]
            or not re.fullmatch(r"(?:official)?[0-9]+", row["id"]) or not allowed(row["url"])):
        return None
    try:
        raw = checked(local_path(row, root))
    except (OSError, ValueError):
        return None
    if hashlib.sha256(raw).hexdigest() != row["digest"]:
        return None
    return cbr_notes.reading(number), raw


def _related(db, target, requested, point):
    # Older snapshots did not index every dash spelling. Only inspect candidate titles.
    candidates = db.execute("""SELECT acts.*, NULL AS page, '' AS excerpt FROM acts
        WHERE id IN (SELECT act FROM links WHERE target=?) OR instr(title,?)>0
        ORDER BY stamp DESC,id""", (target, target.split("-")[0]))
    hits = []
    for row in candidates:
        if normalize_numbers(row["number"]) == target or target not in references(row["title"]):
            continue
        category = relation(row["title"], row["kind"])
        if requested not in ("all", category):
            continue
        note = f"{LABELS[category]} по заголовку · требуется сверка с {target}"
        reviewed = reviewed_amendment(row, ROOT, target, category)
        if point is not None and (not reviewed or reviewed[0]["point"] != point):
            continue
        hit = dict(card(row, note), relation=category, target=target)
        if reviewed:
            reading = reviewed[0]
            hit.update(reading=reading, clause="Выбранный пункт · разбор DataGuard",
                       summary=f"{hit['title']}. {reading['change']} (с. {reading['page']}). "
                               f"{reading['timing']} (с. {reading['timing_page']}). "
                               "Сверьте редакцию на дату отчёта. Разбор охватывает один пункт.")
        hits.append(hit)
    return [dict(hit, related_count=len(hits)) for hit in hits[:24]]


def _passages(rows, terms, examples, note=""):
    hits = []
    for row in rows:
        preview = excerpt(row["excerpt"], terms[:8], card(row, note), examples, limit=390)
        if preview:
            hits.append(card(dict(row, excerpt=preview), note))
    return hits[:5]


def card(row, note=""):
    page, status = row["page"], row["status"]
    stamp = row["stamp"] if row["stamp"] != "0001-01-01" else "дата не указана"
    title = f"{row['number']} · {stamp}"
    if status in {"issue", "issue_doc"} and page:
        title = "Вестник Банка России · выпуск целиком"
    label = {"scan":"PDF требует распознавания", "metadata":"Только карточка каталога",
             "issue":"Вестник Банка России", "issue_doc":"Вестник Банка России · DOC", "pdf":"Публикация ЦБ", "docx":"DOCX", "doc":"DOC",
             "unreadable":"Ошибка извлечения текста", "attachment":"Вложение без текста"}[status]
    if note:
        label = note + " · " + label
    url = row["url"] if allowed(row["url"]) else HOME
    snippet = row["excerpt"] or row["title"]
    result = dict(kind="publication", project="Архив Банка России", title=title,
                  page=page, indexed=row["fetched"], sha256=row["digest"],
                  clause=label + (f", с. {page}" if page else ""),
                  url=url + (f"#page={page}" if page else ""),
                  summary=f"{title}. {label}. Проверь редакцию и применимость. {snippet[:390]}")
    if status == "issue_doc" and page:
        result.update(page=None, clause=f"Вестник · DOC · фрагмент {page}", url=url)
    if status in {"docx", "doc"} and page:
        result.update(page=None, clause=f"{status.upper()} · фрагмент {page}", url=url)
    if row["digest"] and status in {"pdf","issue","scan"}:
        result["cbr_pdf"] = row["id"]
    return result


def attachment(row, html):
    found = set()
    anchors = re.finditer(r'<a\b[^>]*?href="([^"]+)"[^>]*>(.*?)</a>', html, re.I | re.S)
    for match in anchors:
        path, body = match.groups()
        comment = re.match(r'\s*</div>\s*<div class="document-regular_comment">([^<]+)</div>',
                           html[match.end():match.end()+500])
        if comment:
            detail = " ".join(unescape(comment[1]).split())
            expected = ".".join(reversed(row["date"].split("-")))
            if expected not in detail or not detail.endswith("№ " + row["number"]):
                continue
            body = detail
        url = urljoin(HOME, unescape(path))
        if not allowed(url) or "/file/" not in url.lower():
            continue
        label = " ".join(unescape(re.sub("<[^>]+>", "", body)).split())
        filename = row["number"].lower().translate(str.maketrans("ипу", "ipu")) + ".pdf"
        if (re.search(r"(?<!\w)" + re.escape(row["number"]) + r"(?!\w)", label, re.I)
                or urlsplit(url).path.lower().endswith("/" + filename)):
            found.add(url)
    return found.pop() if len(found) == 1 else None


def resolve(root=ROOT):
    data = snapshot_at(root)
    with httpx.Client(timeout=35) as client:
        for row in data["items"]:
            url = row["url"]
            if url == HOME or not allowed(url) or not re.match(r"/(na|psystem/acts|banking_sector/acts)/", urlsplit(url).path, re.I):
                continue
            try:
                link = attachment(row, fetch(client, url).decode("utf-8-sig"))
            except (ValueError, httpx.HTTPError):
                continue
            if link:
                try:
                    archive(client, dict(row, url=link), root / "files")
                except (ValueError, httpx.HTTPError):
                    continue
                row.update(landing=url, url=link)
    save(root / "combined.json", json.dumps(data, ensure_ascii=False, indent=2).encode())


def bundle(root=ROOT):
    """Ship originals and their provenance only. Build the search index locally."""
    snapshot = snapshot_at(root)
    with connection(root) as db:
        digests = dict(db.execute("SELECT id,digest FROM acts"))
        versions = dict(db.execute("SELECT id,fingerprint FROM acts"))
    pack(snapshot, digests, versions, root, root / "release")


def next_volume(size, addition):
    # Keep an oversized original intact in its own ZIP.
    return size > 0 and size + addition > PART_SIZE


def pack(snapshot, digests, versions, root, release):
    release.mkdir(exist_ok=True)
    part = 0
    size = 0
    shipped = set()
    with ExitStack() as stack:
        for row in snapshot["items"]:
            digest = digests[row["id"]]
            if hashlib.sha256(json.dumps([row, digest], sort_keys=True).encode()).hexdigest() != versions[row["id"]]:
                raise ValueError("Rebuild index before publishing")
            row["sha256"] = digest
            if not digest or digest in shipped:
                continue
            data = checked(local_path(row, root))
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError("PDF differs from index")
            if not part or next_volume(size, len(data)):
                stack.close()
                part += 1
                size = 0
                name = release / f"cbr-{part:03}.zip"
                volume = stack.enter_context(ZipFile(name, "w"))
                volume.comment = b"Bank of Russia https://cbr.ru/na/ and https://cbr.ru/analytics/na_vr/; see sources.zip"
            volume.writestr(ZipInfo(digest + "." + format_of(data)), data)
            shipped.add(digest)
            size += len(data)
    if not shipped:
        raise ValueError("No originals")
    snapshot["parts"] = part
    with ZipFile(release / "sources.zip", "w", compression=ZIP_DEFLATED) as z:
        z.writestr(ZipInfo("sources.json"), json.dumps(snapshot, ensure_ascii=False, indent=2), compress_type=ZIP_DEFLATED)
    names = ["sources.zip"] + [f"cbr-{i:03}.zip" for i in range(1, part + 1)]
    with (release / "SHA256SUMS").open("w") as checks:
        for name in names:
            with (release / name).open("rb") as f:
                print(hashlib.file_digest(f, "sha256").hexdigest(), name, sep="  ", file=checks)
    print(len(shipped), "unique originals in", part, "parts")


def restore(release, root=ROOT):
    if (root / "catalog.json").exists():
        raise ValueError("Use a fresh destination to keep the current library intact")
    checks = {}
    for line in (release / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split()
        if not re.fullmatch(r"(?:sources|cbr-\d{3})\.zip", name):
            raise ValueError("Unexpected archive name")
        with (release / name).open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != digest:
                raise ValueError("Archive checksum mismatch: " + name)
        checks[name] = digest
    if "sources.zip" not in checks:
        raise ValueError("No sources")
    with ZipFile(release / "sources.zip") as z:
        if z.getinfo("sources.json").file_size > LIMIT:
            raise ValueError("Invalid metadata size")
        snapshot = json.loads(z.read("sources.json"))
    validate(snapshot["items"], snapshot["count"])
    wanted = {}
    for row in snapshot["items"]:
        digest = row.pop("sha256")
        if digest:
            if not allowed(row["url"]):
                raise ValueError("Untrusted source")
            wanted.setdefault(digest, []).append(row)
    (root / "files").mkdir(exist_ok=True, parents=True)
    for name in sorted(checks.keys() - {"sources.zip"}):
        with ZipFile(release / name) as z:
            for info in z.infolist():
                key = info.filename.split(".")[0]
                if key not in wanted or info.file_size > LIMIT:
                    raise ValueError("Unexpected PDF")
                data = z.read(info)
                if hashlib.sha256(data).hexdigest() != key or info.filename != key + "." + format_of(data):
                    raise ValueError("Invalid PDF")
                for row in wanted.pop(key):
                    path = local_path(row, root)
                    save(path if format_of(data) == "pdf" else path.with_suffix(".attachment"), data)
    if wanted:
        raise ValueError("Incomplete release")
    save(root / "catalog.json", json.dumps(snapshot, ensure_ascii=False).encode())
    build(root)
    if (release / "verified.zip").exists():
        install_verified(release / "verified.zip", root)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["report", "sync", "bundle", "restore", "resolve", "build", "catalog", "download", "supplement"])
    parser.add_argument("--extra", action="store_true")
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--release", type=Path, default=ROOT / "release")
    args = parser.parse_args()
    if args.command == "sync":
        catalog()
        supplement()
        download(refresh=args.refresh)
        resolve()
        build()
        export_review()
        print(report())
    elif args.command == "report":
        export_review()
        print(report())
    elif args.command == "bundle":
        bundle()
    elif args.command == "restore":
        restore(args.release)
    elif args.command == "resolve":
        resolve()
    elif args.command == "build":
        build()
    elif args.command == "catalog":
        catalog()
    elif args.command == "supplement":
        supplement()
    else:
        download(refresh=args.refresh, extra=args.extra)
