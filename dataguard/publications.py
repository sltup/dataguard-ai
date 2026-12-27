"""Fixed public feeds. Discovery never changes effective rules or follows arbitrary links."""
import argparse
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin

import httpx

from . import basel,cbr
from .regulatory_corpus import ROOT

HOMES={"cbr":cbr.HOME, "minfin":"https://minfin.gov.ru/ru/document/", "basel":basel.ROOT}
MINFIN=r"https://minfin\.gov\.ru/ru/document/?\?id(?:_[0-9]{1,2})?=[0-9]{1,12}"
CARD=re.compile("("+MINFIN+r")(?:-[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,400})?")
MINFIN_FILE=re.compile(
    r"https://minfin\.gov\.ru/common/(?:upload/library/[0-9]{4}/(?:0[1-9]|1[0-2])/main/"
    r"|img/uploaded/library/(?:[0-9]{4}/(?:0[1-9]|1[0-2])|no_date/[0-9]{4})/)"
    r"[a-zA-Z0-9_][a-zA-Z0-9_().-]{0,190}\.(?:docx?|xlsx|pdf|zip)",re.ASCII|re.I)


def public_file(url):
    return ".." not in url and MINFIN_FILE.fullmatch(url) is not None


CBR=r"https://(?:www\.)?cbr\.ru/(?:Crosscut/LawActs/File/\d+|Queries/UniDbQuery/File/\d+/\d+)"
BIS=re.escape(basel.ROOT)+r"/standard/[a-z]{3}/\d{2}/inforce/\d{4}-\d\d-\d\d/published/\d{4}-\d\d-\d\d"


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls=set()
        self.text={}
        self.current=None

    def handle_starttag(self,tag,attrs):
        if tag=="a":
            self.current=None
            link=dict(attrs).get("href") or ""
            if ".." in link or "\\" in link or any(c.isspace() for c in link):
                return
            match=CARD.fullmatch(urljoin(HOMES["minfin"],link))
            if match:
                self.current=match[1].replace("/document/?","/document?")
                self.urls.add(self.current)

    def handle_data(self,data):
        if self.current and data.strip():
            self.text.setdefault(self.current,set()).add(" ".join(data.split())[:1024])

    def handle_endtag(self,tag):
        if tag=="a":
            self.current=None


def discover(source,html):
    if source=="cbr":
        items=cbr.parse(html)
        rows=[(r["id"],r["number"] or r["id"],r["url"],r["date"],r["title"]) for r in items]
        if any(not cbr.allowed(url) or not re.fullmatch(r"(?:official)?\d+",ref)
               or not stamp or not title for ref,_,url,stamp,title in rows):
            raise ValueError("Unexpected catalogue")
    elif source=="basel":
        rows=[(ref,ref,url,stamp,"") for ref,(url,stamp) in basel.chapter_links(html).items()]
    elif source=="minfin":
        links=Links()
        links.feed(html)
        rows=[(url.split("=")[-1],url.split("=")[-1],url,""," ".join(sorted(links.text.get(url,()))))
              for url in sorted(links.urls)]
    else:
        raise ValueError
    if not rows or len(rows)>500 or len(set(r[0] for r in rows))!=len(rows):
        raise ValueError("Empty or ambiguous catalogue")
    return [(ref, number[:80],url,stamp,hashlib.sha256(json.dumps(row).encode()).hexdigest())
            for row in rows for ref,number,url,stamp,_ in [row]]


def get(url,transport=None):
    if url not in HOMES.values() and not public_file(url) and not any(re.fullmatch(p,url,re.I) for p in (CBR,BIS,MINFIN)):
        raise ValueError("Forbidden destination")
    # New client per request so that response cookies cannot travel between fetches.
    with httpx.Client(verify=True,trust_env=False,follow_redirects=False,timeout=12,transport=transport) as client:
        with client.stream("GET",url,headers={"Accept-Encoding":"identity"}) as response:
            if response.status_code!=200 or response.headers.get("content-encoding","identity")!="identity":
                raise ValueError("Feed unavailable")
            raw=bytearray()
            for chunk in response.iter_bytes(65536):
                if len(raw)+len(chunk)>8*1024**2:
                    raise ValueError("Oversized response")
                raw.extend(chunk)
            return bytes(raw)


def refresh(root=ROOT,transport=None):
    root.mkdir(exist_ok=True,parents=True,mode=0o700)
    report={}
    with closing(sqlite3.connect(root/"watch.sqlite3")) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS queue(authority, ref, number, url, stamp, version PRIMARY KEY,
                observed, status DEFAULT 'pending', digest);
            CREATE TABLE IF NOT EXISTS feeds(authority PRIMARY KEY, checked, state, last_ok, size);
        """)
        for authority,url in HOMES.items():
            now=datetime.now(timezone.utc).isoformat()
            try:
                rows=discover(authority,get(url,transport).decode("utf-8-sig"))
                last=db.execute("SELECT size FROM feeds WHERE authority=?",(authority,)).fetchone()
                if last and last[0] and len(rows)<.9*last[0]:
                    raise ValueError("Incomplete publication list")
            except (ValueError,httpx.HTTPError,UnicodeError):
                with db:
                    db.execute("""INSERT INTO feeds VALUES(?,?,'unavailable',NULL,NULL)
                        ON CONFLICT(authority) DO UPDATE SET checked=excluded.checked,state=excluded.state""",
                        (authority,now))
                report[authority]={"state":"unavailable"}
                continue
            with db:
                before=db.total_changes
                db.executemany("""INSERT OR IGNORE INTO queue(authority,ref,number,url,stamp,version,observed)
                    VALUES(?,?,?,?,?,?,?)""",[(authority,*row,now) for row in rows])
                report[authority]={"state":"ok","seen":len(rows),"new":db.total_changes-before}
                db.execute("INSERT OR REPLACE INTO feeds VALUES(?,?,'ok',?,?)",(authority,now,now,len(rows)))
    return report


def changes(root=ROOT):
    if not (root/"watch.sqlite3").is_file():
        return []
    with closing(sqlite3.connect((root/"watch.sqlite3").resolve().as_uri()+"?mode=ro",uri=True)) as db:
        db.row_factory=sqlite3.Row
        return [dict(row) for row in db.execute("""SELECT authority,ref,number,url,stamp,version,observed,status
              FROM queue ORDER BY observed DESC, authority='cbr' DESC LIMIT 200""")]


def convert_public(data):
    """Parse an untrusted public PDF in a separate resource-limited process."""
    import os
    import subprocess
    import sys
    if os.name!="posix" or not data.startswith(b"%PDF-"):
        raise ValueError("Unsupported format")
    worker = """
import resource,sys,logging
resource.setrlimit(resource.RLIMIT_CPU,(45,45))
resource.setrlimit(resource.RLIMIT_FSIZE,(0,0))
if sys.platform=="linux":
    resource.setrlimit(resource.RLIMIT_AS,(2*1024**3,2*1024**3))
logging.disable(logging.CRITICAL)
sys.path.insert(0,sys.argv[1])
from dataguard.source_markdown import pdf_markdown
sys.stdout.buffer.write(pdf_markdown(sys.stdin.buffer.read()).encode())
"""
    from pathlib import Path
    result=subprocess.run([sys.executable,"-I","-B","-c",worker,str(Path(__file__).resolve().parents[1])],
                          env={"PATH":os.defpath,"OMP_NUM_THREADS":"1"},input=data,stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL,timeout=60,check=True)
    return result.stdout.decode()


def ingest(root=ROOT,limit=6,transport=None):
    """Process bounded batches. Never expose a partly parsed document."""
    from .source_markdown import read_pages,write_doc
    from .regulatory_corpus import build
    from .minfin_archive import stage_card, saved_card
    import subprocess
    if not 1<=limit<=16:
        raise ValueError("Invalid batch size")
    dest=root/"updates"
    folder=dest/"markdown"
    with closing(sqlite3.connect(root/"watch.sqlite3")) as db:
        rows=db.execute("""SELECT authority,ref,number,url,version FROM queue WHERE status='pending'
                         ORDER BY authority='cbr' DESC,observed DESC LIMIT ?""",(limit,)).fetchall()
        staged=[]
        for authority,ref,number,url,version in rows:
            try:
                if not re.fullmatch({"cbr":CBR,"minfin":MINFIN,"basel":BIS}[authority],url,re.I):
                    raise ValueError
                data=get(url,transport)
                digest=hashlib.sha256(data).hexdigest()
                if authority=="minfin":
                    digest=stage_card(dest/"minfin",url,data,transport)
                    staged.append((authority,number,digest,version))
                    continue
                if authority=="basel":
                    pages=[f"{label} {body}" for label,body in basel.web_passages(ref,data.decode())]
                elif data.startswith(b"%PDF-"):
                    pages=[body for _,body in read_pages(convert_public(data))]
                else:
                    raise ValueError
                if not pages or not any(p.strip() for p in pages):
                    raise ValueError
                write_doc(digest,pages,folder)
                staged.append((authority,number,digest,version))
            except (ValueError,httpx.HTTPError,subprocess.SubprocessError,OSError):
                with db:
                    db.execute("UPDATE queue SET status='manual' WHERE version=?",(version,))
        if staged:
            saved=db.execute("SELECT authority,number,digest,version FROM queue WHERE status='review'").fetchall()
            def documents():
                for authority,number,digest,version in saved+staged:
                    if not re.fullmatch("[0-9a-f]{64}",digest):
                        raise ValueError
                    url=db.execute("SELECT url FROM queue WHERE version=?",(version,)).fetchone()[0]
                    if authority=="minfin":
                        yield from saved_card(dest/"minfin",url,digest)
                        continue
                    yield authority,number,digest,(folder/(digest+".md")).read_text(),url,"paragraph" if authority=="basel" else "page"
            build(dest,documents())
            with db:
                db.executemany("UPDATE queue SET status='review',digest=? WHERE version=?",
                               [(d,v) for _,_,d,v in staged])
    return {"review":len(staged),"manual":len(rows)-len(staged)}


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("--ingest",action="store_true")
    args=cli.parse_args()
    print(json.dumps(refresh()),flush=True)
    if args.ingest:
        print(json.dumps(ingest()))
