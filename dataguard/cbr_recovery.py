"""Resume public CBR OCR by page, retaining the initial Markdown and its hash.

No network. Incomplete files and OCR text are never passed to rule activation.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import closing
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import sqlite3

from . import cbr, regulatory_corpus
from .public_ocr import Tesseract, atomic, inspect_pages, recover, sha
from .source_markdown import quality, read_pages


@dataclass(frozen=True)
class Job:
    digest: str
    document: str
    pdf: Path
    original: Path
    md_hash: str
    weak: int
    url: str


def queue(root):
    folder=root/"knowledge"
    dbfile=(folder/"index.sqlite3").resolve().as_uri()+"?mode=ro"
    with closing(sqlite3.connect(dbfile,uri=True)) as db:
        versions=db.execute("""SELECT v.digest, v.document, p.md_hash, v.unreadable, p.url
            FROM versions v JOIN publications p USING(authority,document,digest)
            WHERE v.authority='cbr' AND v.unreadable>0 ORDER BY v.document""")
        expected={d:(n,h,u,l) for d,n,h,u,l in versions}
    jobs={}
    with cbr.connection(root/"cbr") as db:
        db.row_factory=sqlite3.Row
        rows=db.execute("SELECT id, url, digest FROM acts WHERE status IN ('scan','pdf','issue') ORDER BY id")
        for r in rows:
            d=r["digest"]
            if d not in expected or d in jobs:
                continue
            if not re.fullmatch("[0-9a-f]{64}",d) or not re.fullmatch(r"(?:official)?\d+",r["id"]):
                raise ValueError("Invalid archive key")
            n,h,u,l=expected[d]
            jobs[d]=Job(d,n,cbr.local_path(r,root/"cbr"),folder/"markdown"/(d+".md"),h,u,l)
    return sorted(jobs.values(),key=lambda j:(-j.weak,j.digest))


def execute(job,root,reader):
    if sha(job.pdf)!=job.digest:
        raise ValueError("Changed public PDF")
    output=root/"knowledge/recovery/markdown"
    checkpoint=root/"cbr/recovery"
    checkpoint.mkdir(mode=0o700,parents=True,exist_ok=True)
    file=checkpoint/(job.digest+".sqlite3")
    with closing(sqlite3.connect(file)) as state:
        state.execute("CREATE TABLE IF NOT EXISTS progress(page INTEGER PRIMARY KEY, body TEXT, confidence INTEGER)")
        def cached(path,n):
            row=state.execute("SELECT body,confidence FROM progress WHERE page=?",(n,)).fetchone()
            if row:
                return row
            text,score=reader(path,n)
            with state:
                state.execute("INSERT INTO progress VALUES(?,?,?)",(n,text,score))
            return text,score
        summary=recover(job.pdf,job.original,job.md_hash,output,cached)
        if summary["attempted"]!=job.weak or summary["remaining"]:
            raise ValueError("Incomplete recognition")
    return summary


def snapshot(root,job):
    output=root/"knowledge/recovery/markdown"
    stats=output/(job.digest+".json")
    if not stats.is_file():
        return None
    meta=json.loads(stats.read_text())
    content=output/(job.digest+".md")
    if (meta["digest"]!=job.digest or meta["source"]!=job.md_hash or meta["remaining"]
            or meta["attempted"]!=job.weak or meta["ocr_hash"]!=sha(content)
            or sha(job.original)!=job.md_hash or sha(job.pdf)!=job.digest
            or meta["status"]!="review_only"):
        raise ValueError("Invalid OCR version")
    original=dict(read_pages(job.original.read_text()))
    weak={n for n,body in original.items() if quality(body)!="text"}
    doc=content.read_text()
    pages=dict(read_pages(doc))
    scores=meta["scores"]
    if (not doc.startswith("# SHA-256 "+job.digest+"\n") or pages.keys()!=original.keys()
            or len(pages)!=meta["pages"] or len(weak)!=job.weak or scores.keys()!={str(n) for n in weak}
            or any(type(score) is not int or not 0<=score<=100 for score in scores.values())
            or any(body.strip() for n,body in pages.items() if n not in weak)):
        raise ValueError("Invalid OCR page coverage")
    from .ocr_refine import preferred
    doc,scores=preferred(output.parent/"refined",job.digest,doc,scores)
    return doc,dict(read_pages(doc)),scores


def sources(root):
    for job in queue(root):
        result=snapshot(root,job)
        if result is None:
            continue
        yield "cbr",job.document,job.digest,result[0],job.url,"ocr"


def audit(root,inspector=inspect_pages):
    jobs=queue(root)
    stats=dict(documents=len(jobs),complete=0,pages=sum(j.weak for j in jobs),
               pending=0,blank=0,no_text=0,readable=0,review=0)
    documents={}
    for job in jobs:
        result=snapshot(root,job)
        if result is None:
            stats["pending"]+=job.weak
            continue
        _,pages,scores=result
        empty=sorted(int(n) for n in scores if not pages[int(n)].strip())
        total,uniform=inspector(job.pdf,empty)
        if len(pages)!=total or not uniform.issubset(empty):
            raise ValueError("Unexpected physical page map")
        status=dict(blank=sorted(uniform),no_text=sorted(set(empty)-uniform),readable=[],review=[])
        for key,score in scores.items():
            n=int(key)
            if pages[n].strip():
                reliable=score>=65 and quality(pages[n])=="text"
                status["readable" if reliable else "review"].append(n)
        stats["complete"]+=1
        for label,numbers in status.items():
            stats[label]+=len(numbers)
            numbers.sort()
        documents[job.digest]=status
    folder=root/"knowledge/recovery"
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    atomic(folder/"coverage.json",json.dumps(dict(counts=stats,documents=documents),sort_keys=True).encode())
    return stats


def publish(root):
    return regulatory_corpus.build(root/"knowledge/recovery",sources(root))


def worker(root,job):
    try:
        # A fresh recognition engine avoids state carried between unrelated publications.
        with closing(Tesseract(root/"minfin/models")) as engine:
            return execute(job,root,engine)
    except Exception as error:
        return {"error":type(error).__name__}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers",type=int,choices=range(1,9),default=3)
    parser.add_argument("--publish",action="store_true",help="Re-index completed documents without running OCR")
    parser.add_argument("--audit",action="store_true",help="Check page coverage, separating blanks and unreadable scans")
    args=parser.parse_args()
    root=Path("var")
    if args.audit:
        print(audit(root))
        return 0
    if args.publish:
        print(publish(root))
        return 0
    jobs=queue(root)
    print("Queue",len(jobs),sum(j.weak for j in jobs),flush=True)
    os.environ["OMP_THREAD_LIMIT"]="1"
    failed=pages=empty=review=0
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        futures={pool.submit(worker,root,job):job for job in jobs}
        for n,f in enumerate(as_completed(futures),1):
            result=f.result()
            if "error" in result:
                failed+=1
                print("Failed",futures[f].digest[:12],result["error"],flush=True)
            else:
                pages+=result["attempted"]
                empty+=result["empty"]
                review+=result["review"]
            if n%25==0 or n==len(jobs):
                print("Progress",n,pages,empty,review,failed,flush=True)
    if not failed:
        print(publish(root),flush=True)
    return int(bool(failed))


if __name__=="__main__":
    raise SystemExit(main())
