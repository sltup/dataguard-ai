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

from . import cbr, discovery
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
            db.executescript(discovery.SCHEMA)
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
                number=discovery.add(db,key,doc,url,locator,PATTERNS,stats)
                if locator in ("ocr", "supplement", "worksheet", "annex"):
                    # Reference-only copies and OCR cannot seed a binding.
                    continue
                for i,item in enumerate(candidates(doc,english)):
                    content = item["text"]
                    identity = hashlib.sha256(json.dumps([*key,i,item],sort_keys=True).encode()).hexdigest()
                    row = db.execute("INSERT INTO fragments VALUES(?,?,?,?,?,?,?,?)",
                                     (content,*key,item["page"],identity,url,locator)).lastrowid
                    if number and not discovery.outside(digest,item["page"]):
                        db.execute("INSERT INTO rule_sources VALUES(?,?)",(number,row))
                    tags = [k for k,p in PATTERNS.items() if p.search(content)] or ["other"]
                    db.executemany("INSERT INTO products VALUES(?,?)",[(tag,row) for tag in tags])
                    stats["candidates"] += 1
            if not stats["documents"]:
                raise ValueError("No verified Markdown files")
            discovery.finish(db)
            db.executemany("INSERT INTO stats VALUES(?,?)", stats.items())
        os.replace(path, root/"index.sqlite3")
    return dict(stats)


def indexes(root):
    for path in (root/"minfin/index.sqlite3",root/"updates/index.sqlite3",root/"index.sqlite3",
                 root/"recovery/index.sqlite3",root/"annex/index.sqlite3"):
        if path.is_file():
            yield path.resolve().as_uri()+"?mode=ro"


def citation(root, key):
    for path in indexes(root):
        with closing(sqlite3.connect(path,uri=True)) as db:
            db.row_factory=sqlite3.Row
            row=db.execute("SELECT id,authority,document,digest,page,url,locator FROM fragments WHERE id=? LIMIT 1",(key,)).fetchone()
            if row and not discovery.outside(row["digest"],row["page"]):
                return dict(row)
    return None


def mentions(root,query,authority=None,product=None):
    results=discovery.discover(root,query,authority,product,only_mentions=True)
    return [dict(row,status="mention") for row in results["items"]]


def search(root, query, authority=None, product=None):
    from .act_search import accepted, replace_spans
    from .property_search import TextIndex, identifiers, search as rank, words
    requested={hit.number for hit in accepted(query)}
    if len(requested)>1 or (not requested and any(discovery.readings(query))):
        return []
    number=next(iter(requested),None)
    if number:
        query=replace_spans(query,remove=True)
    tokens = list(dict.fromkeys(words(query)))[:9]
    codes = {c for c in identifiers(query) if c.startswith("Н") and c[1:2].isdigit()}
    if not tokens and not codes and not number:
        return []
    suggested=set()
    references=set()
    if not codes and not number and authority in (None,"cbr","basel"):
        match=rank(query,authority=authority,product=product)
        if match["suggestion"]:
            from .rule_graph import catalog
            for key in match["items"][0]["cases"]:
                case=catalog()[key]
                if case["kind"]=="threshold":
                    suggested.add(case["code"])
                    references.add((case["document"],case["url"].split("#page=")[-1]))
    anchors = codes | suggested
    results=[]
    for path in indexes(root):
        if anchors:
            results.extend(_search(path,list(anchors),authority,product,number))
        if not codes:
            results.extend(_search(path,[] if number else tokens,authority,product,number))
            if number and tokens:
                results.extend(_search(path,tokens,authority,product,number))
    if not results:
        return []
    model=TextIndex([item["text"][:1500] for item in results])
    ranked=[]
    for score,row in zip(model.score(query),results):
        if discovery.outside(row["digest"],row["page"]):
            continue
        if number:
            score+=.2
        body=row["text"]
        mentioned = {k for k in identifiers(body) if k.startswith("Н") and k[1:2].isdigit()}
        if not codes <= mentioned or (suggested and mentioned and not suggested & mentioned):
            continue
        anchored=bool(anchors & (mentioned | set(identifiers(body)))) or any(
            k.isascii() and re.search(r"\b"+re.escape(k)+r"\b",body,re.I) for k in anchors)
        numeric=bool(re.search(r"(?:[0-9]\s*(?:%|про-?\s*цент)|допустимое числовое значение)",body,re.I))
        if anchored:
            score+=.1 + .38*numeric
            if (row["document"],str(row["page"])) in references:
                score+=.58 if numeric else .28
            elif row["document"].startswith(("220-И ·","221-И ·","729-П ·","Basel Framework")):
                score+=.17
        if row["document"].startswith("Вестник Банка России · выпуск целиком"):
            score*=.62
        if not numeric and ("таблиц" in body.lower() or re.search(r"\b[ХX]\b",body)):
            score*=.48
        ranked.append((score,row))
    ranked.sort(key=lambda p:-p[0])
    candidates={}
    for score,row in ranked:
        if score>=0.105:
            candidates.setdefault(row["id"],row)
    return list(candidates.values())[:20]


def _search(path, terms, authority, product, number=None):
    filters = ["fragments MATCH ?"] if terms else []
    # Full words and prefixes recall inflected and slightly misspelled candidates.
    # Keep numeric codes exact. Untrusted tokens never become raw MATCH syntax.
    patterns = set()
    for t in terms:
        patterns.add('"'+t+'"')
        if t.isalpha() and len(t)>4:
            patterns.add('"'+t[:3]+'"*')
    args = [" OR ".join(sorted(patterns))] if terms else []
    if authority:
        filters.append("authority=?")
        args.append(authority)
    if product:
        filters.append("rowid IN (SELECT fragment FROM products WHERE product=?)")
        args.append(product)
    with closing(sqlite3.connect(path,uri=True)) as db:
        db.row_factory = sqlite3.Row
        if number:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='rule_sources'").fetchone():
                filters.append("rowid IN (SELECT fragment FROM rule_sources WHERE number=?)")
                args.append(number)
            else:
                filters.append("(document=? OR document LIKE ?)")
                args.extend((number,number+" ·%"))
        return [dict(row,status="candidate") for row in db.execute(
            "SELECT id,authority,document,page,digest,url,locator,body AS text FROM fragments WHERE "+
            " AND ".join(filters)+(" ORDER BY rank" if terms else " ORDER BY rowid")+" LIMIT 48",args)]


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
                from . import basel, basel_markdown
                if digest==basel.PINNED:
                    yield ("basel",doc.title,digest,basel_markdown.verified_document(folder),doc.url,"page")
                    continue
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


def reindex(root=ROOT):
    """Upgrade an existing verified snapshot from local Markdown. No download or PDF conversion."""
    path=root/"index.sqlite3"
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
        versions=list(db.execute("SELECT authority,document,digest,pages FROM versions ORDER BY rowid"))
        origins={}
        hashes={}
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='publications'").fetchone():
            for a,n,h,url,loc,digest in db.execute("SELECT authority,document,digest,url,locator,md_hash FROM publications"):
                origins[a,n,h]=(url,loc)
                hashes[h]=digest
        else:
            for a,n,h,url,loc in db.execute("SELECT DISTINCT authority,document,digest,url,locator FROM fragments"):
                origins[a,n,h]=(url,loc)
            for file,query in ((root.parent/"cbr/index.sqlite3","SELECT digest,url,status FROM acts"),
                               (root.parent/"watch.sqlite3","SELECT digest,url,authority FROM queue")):
                if file.exists():
                    with closing(sqlite3.connect(file.resolve().as_uri()+"?mode=ro",uri=True)) as source:
                        for h,url,status in source.execute(query):
                            if h and url:
                                origins.setdefault(h,(url,"paragraph" if status=="basel" else "text" if "doc" in status else "page"))
        omitted=db.execute("SELECT count FROM stats WHERE name='unavailable'").fetchone()
        original={row[0] for row in db.execute("SELECT id FROM fragments")}

    def cached():
        for a,n,h,pages in versions:
            if not re.fullmatch("[0-9a-f]{64}",h):
                raise ValueError("Invalid source digest")
            data=(root/"markdown"/(h+".md")).read_bytes()
            doc=data.decode()
            if (h in hashes and hashes[h]!=hashlib.sha256(data).hexdigest()
                    or sum(1 for _ in read_pages(doc))!=pages):
                raise ValueError("Markdown does not match the saved revision")
            yield a,n,h,doc,*origins.get((a,n,h),origins.get(h,("","page")))
        for i in range(omitted[0] if omitted else 0):
            yield "cbr",str(i),None,None

    with tempfile.TemporaryDirectory(dir=root) as temp:
        stats=build(Path(temp),cached())
        updated=Path(temp)/path.name
        with closing(sqlite3.connect(updated)) as db:
            if {r[0] for r in db.execute("SELECT id FROM fragments")}!=original:
                raise ValueError("Candidate IDs changed during reindex")
        os.replace(updated,path)
        return stats


if __name__ == "__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("--markdown-only",action="store_true",help="Reindex existing snapshot and updates")
    if parser.parse_args().markdown_only:
        for folder in (ROOT/"updates",ROOT):
            if (folder/"index.sqlite3").exists():
                print(folder,json.dumps(reindex(folder),ensure_ascii=False),flush=True)
    else:
        print(json.dumps(build(ROOT,sources(Path("var"), ROOT/"markdown")),ensure_ascii=False))
