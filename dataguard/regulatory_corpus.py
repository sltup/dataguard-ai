"""Rebuild the local candidate index from versioned public Markdown only."""
import hashlib
import json
import os
import re
import sqlite3
import tempfile
from urllib.parse import urlsplit
from collections import Counter
from contextlib import closing
from pathlib import Path

from . import cbr
from .finance_library import DOCUMENTS as FINANCE
from .regulatory_index import DOCUMENTS
from .source_markdown import candidates, convert, quality, read_pages, write_doc

ROOT = Path("var/knowledge")
TOPICS = {
    "credit": r"кредитн\w* договор|ссуд|займ|заемщик|заёмщик|ипотек|loans?|borrower",
    "reserves": r"резерв|обесценен|provisions?|expected loss",
    "deposits": r"вклад|депозит|deposits?",
    "payments": r"перевод|плат[её]ж|расчетн|payment",
    "capital": r"капитал|достаточност|capital|CET1",
    "liquidity": r"ликвидност|фондирован|liquidity|funding",
    "concentration": r"концентраци|крупн\w+ кредитн|large exposure",
    "accounting": r"бухгалтер|проводк|баланс|отчетност|отчётност|accounting",
    "budget": r"бюджет|субсид|казначей",
    "tax": r"налог|ндс|tax\b",
    "markets": r"ценн\w+ бумаг|дериватив|облигаци|securities|derivative",
    "insurance": r"страхован|insurance",
}
PATTERNS = {key: re.compile(value, re.I) for key,value in TOPICS.items()}


def source_label(status,number,digest):
    if status in ("issue","issue_doc"):
        return "Вестник Банка России · выпуск целиком · "+digest[:10]
    return number


def build(root, sources):
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    stats = Counter()
    seen = set()
    with tempfile.TemporaryDirectory(dir=root) as temp:
        path = Path(temp)/"index.sqlite3"
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("""
                CREATE TABLE versions(authority,document,digest,pages,unreadable,PRIMARY KEY(authority,document,digest));
                CREATE VIRTUAL TABLE fragments USING fts5(body, authority UNINDEXED, document UNINDEXED,
                    digest UNINDEXED, page UNINDEXED, id UNINDEXED, url UNINDEXED, locator UNINDEXED);
                CREATE TABLE products(product TEXT, fragment INTEGER, PRIMARY KEY(product,fragment));
                CREATE INDEX by_fragment ON products(fragment);
                CREATE TABLE stats(name PRIMARY KEY, count INTEGER);
            """)
            for authority, document, digest, doc, *meta in sources:
                url,locator=meta or ("","page")
                if url:
                    address=urlsplit(url)
                    hosts={"cbr":{"cbr.ru","www.cbr.ru"},"basel":{"www.bis.org"},
                           "minfin":{"minfin.gov.ru","legalacts.ru"},"fns":{"legalacts.ru"}}
                    if address.scheme!="https" or address.netloc not in hosts[authority]:
                        raise ValueError("Unknown publisher")
                key = (authority,document,digest)
                if key in seen:
                    continue
                seen.add(key)
                if doc is None:
                    stats["unavailable"] += 1
                    continue
                if not doc.startswith("# SHA-256 "+digest+"\n"):
                    raise ValueError("Wrong Markdown version")
                english = authority == "basel"
                counts = Counter(quality(body,english) for _,body in read_pages(doc))
                if not counts:
                    raise ValueError("Empty version")
                stats.update(counts)
                stats["documents"] += 1
                stats[authority] += 1
                db.execute("INSERT INTO versions VALUES(?,?,?,?,?)", (*key,sum(counts.values()),counts["review"]+counts["empty"]))
                for i,item in enumerate(candidates(doc,english)):
                    content = item["text"]
                    identity = hashlib.sha256(json.dumps([*key,i,item],sort_keys=True).encode()).hexdigest()
                    row = db.execute("INSERT INTO fragments VALUES(?,?,?,?,?,?,?,?)",
                                     (content,*key,item["page"],identity,url,locator)).lastrowid
                    tags = [k for k,p in PATTERNS.items() if p.search(content)] or ["other"]
                    db.executemany("INSERT INTO products VALUES(?,?)",[(tag,row) for tag in tags])
                    stats["candidates"] += 1
            if not stats["documents"]:
                raise ValueError("No verified Markdown files")
            db.executemany("INSERT INTO stats VALUES(?,?)", stats.items())
        os.replace(path, root/"index.sqlite3")
    return dict(stats)


def indexes(root):
    for path in (root/"updates/index.sqlite3",root/"index.sqlite3"):
        if path.is_file():
            yield path.resolve().as_uri()+"?mode=ro"


def citation(root, key):
    for path in indexes(root):
        with closing(sqlite3.connect(path,uri=True)) as db:
            db.row_factory=sqlite3.Row
            row=db.execute("SELECT id,authority,document,digest,page,url,locator FROM fragments WHERE id=? LIMIT 1",(key,)).fetchone()
            if row:
                return dict(row)
    return None


def search(root, query, authority=None, product=None):
    results=[]
    for path in indexes(root):
        results.extend(_search(path,query,authority,product))
    return sorted(results,key=lambda r:r["authority"]!="cbr")[:20]


def _search(path, query, authority, product):
    terms = re.findall(r"[а-яёa-z0-9]+",query.lower())[:6]
    if not terms:
        return []
    filters = ["fragments MATCH ?"]
    args = [" AND ".join('"'+t[:40]+'"*' for t in terms)]
    if authority:
        filters.append("authority=?")
        args.append(authority)
    if product:
        filters.append("rowid IN (SELECT fragment FROM products WHERE product=?)")
        args.append(product)
    with closing(sqlite3.connect(path,uri=True)) as db:
        db.row_factory = sqlite3.Row
        return [dict(row,status="candidate") for row in db.execute(
            "SELECT id,authority,document,page,digest,url,locator,body AS text FROM fragments WHERE "+
            " AND ".join(filters)+" ORDER BY authority='cbr' DESC,rank LIMIT 20",args)]


def sources(base, folder):
    snapshot = base/"regulations/2026-12-19"
    with closing(sqlite3.connect((base/"regulations/index.sqlite3").resolve().as_uri()+"?mode=ro",uri=True)) as db:
        for key,digest in db.execute("SELECT key,sha256 FROM sources"):
            if key not in DOCUMENTS:
                continue
            doc = DOCUMENTS[key]
            if doc.sha256 and doc.sha256 != digest:
                raise ValueError("Unexpected reference edition")
            path=snapshot/(key+".pdf")
            if key=="basel":
                if hashlib.sha256(path.read_bytes()).hexdigest()!=digest:
                    raise ValueError("Unexpected Basel snapshot")
                pages=db.execute("SELECT page,body FROM pages WHERE source='basel' ORDER BY page").fetchall()
                if [n for n,_ in pages]!=list(range(1,doc.last+1)):
                    raise ValueError("Missing Basel pages")
                text=write_doc(digest,[body for _,body in pages],folder)
            else:
                text=convert(path,digest,folder)
            yield ("basel" if key in ("basel","bcbs239") else "cbr",doc.title,digest,text,doc.url,"page")
    for key,meta in FINANCE.items():
        if key=="income":
            path=base/"finance/pdf"/meta["url"].split("/")[-1]
            if path.is_file():
                digest=hashlib.sha256(path.read_bytes()).hexdigest()
                yield "minfin",meta["title"],digest,convert(path,digest,folder),meta["url"],"page"
                continue
        raw=(base/"finance"/(key+".txt")).read_bytes()
        digest=hashlib.sha256(raw).hexdigest()
        if digest != meta["sha256"]:
            raise ValueError("Unexpected finance edition")
        yield ("fns" if key=="vat" else "minfin",meta["title"],digest,
               write_doc(digest,raw.decode().split("\f"),folder),meta["url"],"text")
    archive=base/"cbr"
    with cbr.connection(archive) as db:
        db.row_factory=sqlite3.Row
        docs={}
        for key,page,body in db.execute("""SELECT act,page,body FROM fulltext WHERE act IN
                (SELECT id FROM acts WHERE status IN ('doc','docx','issue_doc')) ORDER BY rowid"""):
            docs.setdefault(key,[]).append(body)
        for row in db.execute("SELECT * FROM acts ORDER BY stamp DESC,id"):
            key = row["number"] or row["id"]
            digest = row["digest"]
            doc = None
            if (row["status"] in ("scan","issue","pdf") and re.fullmatch(r"(?:official)?\d+",row["id"])
                    and re.fullmatch("[0-9a-f]{64}",digest or "")):
                doc=convert(cbr.local_path(row,archive),digest,folder,archive/"text"/(digest+".json.gz"))
            elif row["id"] in docs:
                doc=write_doc(digest,docs[row["id"]],folder)
            if doc is None:
                yield "cbr",row["id"],digest,None
            else:
                label=source_label(row["status"],key,digest)
                yield "cbr",label,digest,doc,row["url"],"text" if "doc" in row["status"] else "page"


if __name__ == "__main__":
    print(json.dumps(build(ROOT,sources(Path("var"), ROOT/"markdown")),ensure_ascii=False))
