"""Private bilingual review index of the verified BIS text, kept outside the rule engine."""
import argparse
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import tempfile

from . import basel, basel_alignment as alignment, basel_edition as edition, basel_language as language
from . import parallel_text as memory, translation

OUTPUT = "parallel.sqlite3"
RELEASE = "basel-en-ru-3"
SCHEMA = """
CREATE TABLE pairs(ref TEXT PRIMARY KEY, digest TEXT NOT NULL, english TEXT NOT NULL, russian TEXT NOT NULL,
                   method TEXT NOT NULL, status TEXT NOT NULL, issues TEXT NOT NULL, proof TEXT NOT NULL);
CREATE VIRTUAL TABLE approved USING fts5(ref UNINDEXED, body);
"""
VALIDATED = "machine_checked"
REVIEW = "needs_review"
ORIGINAL = "nonverbal"
METHODS = {"model","context","hybrid","lexicon","edited","original"}


def digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def proof(ref,source,copy,method,status,issues):
    payload=[edition.PDF,RELEASE,translation.VERSION,ref,source,copy,method,status,issues]
    return digest(json.dumps(payload,ensure_ascii=False,separators=(",",":")))


def read_cache(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("Invalid local cache")
    with closing(memory.readonly(path)) as db:
        signature=digest(translation.VERSION+translation.PACKAGES["en_ru"][1])
        if db.execute("SELECT digest FROM metadata WHERE name='model'").fetchone()[0]!=signature:
            raise ValueError("Mismatched language model")
        base,guided,context = [dict(db.execute(f"SELECT source,target FROM {name}")) for name in language.TABLES]
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(language.RETRIES,)).fetchone():
            for source,encoded in db.execute(f"SELECT source,target FROM {language.RETRIES}"):
                if source not in context or not alignment.candidate(source,context[source],"context").issues:
                    continue
                if not isinstance(encoded,str) or len(encoded)>64*1024:
                    raise ValueError("Invalid cached set of hypotheses")
                options = json.loads(encoded)
                if not isinstance(options,list) or len(options)>5 or not all(isinstance(t,str) for t in options):
                    raise ValueError("Invalid cached hypotheses")
                for target in options:
                    if not alignment.candidate(source,target,"context").issues:
                        context[source]=target
                        break
        return base,guided,context


def verify_edited(edited,ref,text):
    if not isinstance(edited,dict) or set(edited)!={"sha256","ru"} or edited["sha256"]!=digest(text):
        raise ValueError("Outdated edited translation "+ref)
    ru=edited["ru"]
    if not isinstance(ru,str) or not ru.strip() or len(ru)>4*len(text)+40 or "\0" in ru:
        raise ValueError("Invalid local translation")
    problem=alignment.reason(text,ru)
    return alignment.Span(text,ru,"edited",(problem,) if problem else ())


def pair(ref,text,aligner,edits):
    # Cover pages consisting only of a printed pagination label have no prose.
    if not re.search("[a-zA-Z]",text):
        candidate=alignment.Span(text,text,"original",())
        status=ORIGINAL
    else:
        candidate=verify_edited(edits[ref],ref,text) if ref in edits else aligner.assemble(text)
        if candidate.method=="lexicon" and not candidate.issues:
            # Fragments joined around a technical term may agree numerically but lack syntax.
            candidate=alignment.Span(text,candidate.target,candidate.method,("fragmented",))
        status=REVIEW if candidate.issues else VALIDATED
    issues=list(candidate.issues)
    signed=proof(ref,text,candidate.target,candidate.method,status,issues)
    return dict(ref=ref,english=text,russian=candidate.target,digest=digest(text),method=candidate.method,
                status=status,issues=issues,proof=signed)


def insert(db,record):
    values=tuple(record[k] for k in ("ref","digest","english","russian","method","status"))
    db.execute("INSERT INTO pairs VALUES(?,?,?,?,?,?,?,?)",(*values,json.dumps(record["issues"]),record["proof"]))
    if record["status"]==VALIDATED:
        db.execute("INSERT INTO approved VALUES(?,?)",(record["ref"],record["russian"]))


def validated_copy(db,ref,text):
    """The original must be supplied by the independently validated source, not a search hit."""
    match=db.execute("SELECT digest,english,russian,method,status,issues,proof FROM pairs WHERE ref=?",(ref,)).fetchone()
    if not match:
        return None
    original,en,ru,method,status,issues,signed=match
    if (status!=VALIDATED or method not in {"edited","model","context","hybrid"} or issues!="[]" or
            original!=digest(text) or en!=text or not isinstance(ru,str) or len(ru)>4*len(text)+40 or
            signed!=proof(ref,en,ru,method,status,[]) or alignment.reason(text,ru)):
        return None
    return ru


def translation_for(folder,ref,text):
    file=Path(folder)/OUTPUT
    if file.is_symlink() or not file.is_file():
        return None
    try:
        with closing(memory.readonly(file)) as db:
            return validated_copy(db,ref,text)
    except (OSError,ValueError,TypeError,sqlite3.Error):
        return None


def lookup_refs(folder,question):
    """Bounded literal Russian search. The caller also checks each original and each pair."""
    words=re.findall(r"[а-яё]{3,48}",question.lower())
    ignored={"перевод","переведи","перевести","текста","текст","базель","базеля","пункт","покажи","найди",
             "год","года","году","редакция","редакции","русский","язык","русском","пожалуйста","про","для"}
    words=list(dict.fromkeys(w for w in words if w not in ignored))[:6]
    file=Path(folder)/OUTPUT
    if not words or not file.is_file() or file.is_symlink():
        return [],[]
    query=" AND ".join('"'+w+'"' for w in words)
    try:
        with closing(memory.readonly(file)) as db:
            rows=db.execute("SELECT ref FROM approved WHERE approved MATCH ? ORDER BY rank LIMIT 12",(query,))
            return [r[0] for r in rows if type(r[0]) is str and basel.REFERENCE.fullmatch(r[0])],words
    except (OSError,ValueError,sqlite3.Error):
        return [],[]


def build(folder,cache,*,edits=None,require_complete=True):
    """Rebuild in private storage, checking every source key before switching the index."""
    folder=Path(folder)
    rows=list(language.originals(folder))
    base,terms,context=read_cache(cache)
    missing={s for *_,text in rows for s,need in alignment.break_text(text) if need and s not in base}
    contextual={s for *_,text in rows for s,need in language.sentences(text) if need and s not in context}
    if missing or (require_complete and contextual):
        raise ValueError(f"Unfinished language passes: {len(missing)} / {len(contextual)}")
    if edits is not None and (edits.is_symlink() or edits.stat().st_size>16*1024**2):
        raise ValueError("Unsafe language supplement")
    corrected=json.loads(edits.read_text("utf-8")) if edits else {}
    if not set(corrected)<={row[0] for row in rows}:
        raise ValueError("Unknown translation reference")
    engine=alignment.Aligner(base,terms,context)
    statuses,problems,methods,body=Counter(),Counter(),Counter(),Counter()
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        dest=Path(temp)
        with closing(sqlite3.connect(dest/OUTPUT)) as db,db, (dest/"bilingual.jsonl").open("w",encoding="utf-8") as out:
            db.executescript(SCHEMA)
            for i,(ref,start,last,stamp,text) in enumerate(rows,1):
                rec=pair(ref,text,engine,corrected)
                insert(db,rec)
                if rec["status"]==VALIDATED and not validated_copy(db,ref,text):
                    raise ValueError("Translation verification failed "+ref)
                url=edition.locator(ref) if not ref.startswith("front-") else basel.PDF+f"#page={start}"
                rec.update(page=start,last=last,effective=stamp,url=url,source_sha256=edition.PDF,
                           edition=edition.EDITION,review_only=True,release=RELEASE,model=translation.VERSION)
                out.write(json.dumps(rec,ensure_ascii=False,separators=(",",":"))+"\n")
                statuses[rec["status"]]+=1
                problems.update(rec["issues"])
                methods[rec["method"]]+=1
                if "." in ref:
                    body[rec["status"]]+=1
                if i%500==0:
                    print("paragraphs",i,dict(body),flush=True)
            db.execute("INSERT INTO approved(approved) VALUES('integrity-check')")
            if db.execute("SELECT count(*) FROM approved").fetchone()[0]!=statuses[VALIDATED]:
                raise ValueError("Mismatched translation index")
        report=dict(edition=edition.EDITION,pdf=edition.PDF,release=RELEASE,total=len(rows),paragraphs=body,
                    methods=methods,statuses=statuses,issues=problems,context_remaining=len(contextual))
        (dest/"translation-coverage.json").write_text(json.dumps(report,indent=2,sort_keys=True),"utf-8")
        for name in ("bilingual.jsonl",OUTPUT,"translation-coverage.json"):
            (dest/name).replace(folder/name)
    return report


def prepare(folder,cache,workers):
    rows=language.ordered(language.originals(folder))
    language.enqueue(cache,(s for *_,text in rows for s,n in alignment.break_text(text) if n),
                     table="english",workers=workers)
    with closing(memory.readonly(cache)) as db:
        base=dict(db.execute("SELECT source, target FROM english"))
    language.enqueue(cache,alignment.pending(base,{}),table="alternates",workers=workers)
    language.enqueue(cache,(s for *_,text in rows for s,n in language.sentences(text) if n),workers=workers)


def retry(folder,cache,workers):
    """Optional independent pass. Keep the primary decoding and audit failed alternatives."""
    rows=language.ordered(language.originals(folder))
    with closing(memory.readonly(cache)) as db:
        context=dict(db.execute("SELECT source, target FROM context_v1"))
    spans=dict.fromkeys(s for *_,text in rows for s,n in language.sentences(text) if n)
    failures=(s for s in spans if s in context and alignment.candidate(s,context[s],"context").issues)
    language.enqueue(cache,failures,table=language.RETRIES,workers=workers)


def legacy(root,cache,export,*,publish=False):
    """Offline migration. Only previously eligible, unmodified public articles may enter memory."""
    engine=alignment.Aligner(*read_cache(cache))
    counts=Counter()
    dest=memory._memory(root) if publish else memory.readonly(root/"parallel"/"index.sqlite3")
    with closing(dest),export.open("w",encoding="utf-8") as output:
        for layer in ("core","updates"):
            path=memory.db_path(root,layer)
            if path.is_symlink() or not path.is_file():
                raise ValueError("Missing or unsafe public archive")
            with closing(memory.readonly(path)) as db:
                for row in db.execute(memory.SELECT+" WHERE p.authority='basel' ORDER BY s.rowid"):
                    ref=memory.reference(layer,row)
                    if not ref:
                        counts["ineligible"]+=1
                        continue
                    if layer=="core" and row["document"]=="Basel Framework" and row["digest"]!=basel.PINNED:
                        raise ValueError("Unexpected legacy PDF")
                    original=memory._verify(db,ref)
                    text=original["text"]
                    existing=memory._cached(dest,ref,original)
                    if existing:
                        target=" ".join(s["translation"] for s in existing["segments"])
                        status="retained"
                        errors=[]
                    else:
                        entry=pair(ref,text,engine,{})
                        target=entry["russian"]
                        status=entry["status"]
                        errors=entry["issues"]
                        if status==VALIDATED and publish:
                            result=memory._publish(dest,ref,original,[(text,[text])],[target])
                            status=result["status"]
                            if status=="translated" and not memory._cached(dest,ref,original,strict_anchors=True):
                                raise ValueError("Publication integrity failed")
                    counts[status]+=1
                    record=dict(ref=ref,document=original["document"],page=original["page"],source=original["url"],
                                digest=original["digest"],english=text,russian=target,status=status,issues=errors,
                                review_only=True)
                    output.write(json.dumps(record,ensure_ascii=False,separators=(",",":"))+"\n")
    return dict(counts)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder",type=Path,default=edition.ROOT)
    parser.add_argument("--cache",type=Path)
    parser.add_argument("--edits",type=Path)
    parser.add_argument("--prepare",action="store_true")
    parser.add_argument("--retry",action="store_true")
    parser.add_argument("--workers",type=int,default=2)
    args=parser.parse_args()
    file=args.cache or args.folder/language.CACHE
    if args.prepare:
        prepare(args.folder,file,args.workers)
    if args.retry:
        retry(args.folder,file,args.workers)
    print(json.dumps(build(args.folder,file,edits=args.edits),sort_keys=True))
