"""Local translation memory for public Markdown passages. Never accepts caller-supplied text."""
import argparse
from contextlib import closing, ExitStack
import hashlib
import json
from pathlib import Path
import re
import sqlite3

from . import translation, office_translation as office

LAYERS={"core":".","minfin":"minfin","updates":"updates","recovery":"recovery"}
TOKEN=r"(core|minfin|updates|recovery)\.([1-9]\d{0,11})\.([a-f0-9]{64})"
SELECT="""SELECT s.rowid AS sid,p.authority,p.document,p.digest,p.md_hash,p.url,p.locator,s.page,s.quality,
                 s.body AS text FROM passages s JOIN publications p ON p.ref=s.ref"""
SCHEMA="""
CREATE TABLE IF NOT EXISTS copies(
    id INTEGER PRIMARY KEY, ref TEXT UNIQUE, layer TEXT, sid INTEGER, version TEXT, payload TEXT, proof TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5(body);
CREATE INDEX IF NOT EXISTS locations ON copies(layer,sid);
CREATE TABLE IF NOT EXISTS equivalents(fingerprint TEXT PRIMARY KEY, ref TEXT NOT NULL);
"""


def db_path(root,layer):
    return root/LAYERS[layer]/"index.sqlite3"


def layer_for(root,path):
    return next((k for k in LAYERS if db_path(root,k).resolve().as_uri()+"?mode=ro"==path),None)


def readonly(path):
    db=sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=1)
    db.row_factory=sqlite3.Row
    return db


def _hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _eligible(layer,row):
    return (layer in LAYERS and row["quality"]=="text" and row["locator"] not in ("ocr","annex")
            and row["authority"] in ("minfin","cbr","basel","fns")
            and re.fullmatch("[0-9a-f]{64}",row["digest"]) and 1<=len(row["text"])<=1600)


def reference(layer,row):
    if not _eligible(layer,row):
        return None
    content=[row[k] for k in ("authority","document","digest","md_hash","url","locator","page","text")]
    if office.structured(row):
        content.append("office-anchors-1")
    if _delimited(row):
        content.append("markdown-cells-1")
    return layer+"."+str(row["sid"])+"."+_hash(json.dumps(content,ensure_ascii=False))


def split(text):
    """Preserve whitespace and delimiters so joining the originals recovers the source exactly."""
    result=[]
    while len(text)>400:
        sentences=[m.end() for m in re.finditer(r"[.?!;]\s+|\n[ \t]*\n+",text[:400])]
        lines=[m.end() for m in re.finditer(r"(?<![-\u00ad \t])\n",text[:400])]
        end=next((items[-1] for items in (sentences,lines) if items and items[-1]>=120),
                 text.rfind(" ",0,400)+1)
        if end<1:
            end=400
        result.append(text[:end])
        text=text[end:]
    if text:
        result.append(text)
    return result


WRAP=re.compile(r"(?<!\w)([А-ЯЁа-яё][а-яё]{1,39})-[ \t]*\r?\n[ \t]*([а-яё]{2,40})(?!\w)")
DISCRETIONARY=re.compile(r"(?<=[а-яёА-ЯЁa-zA-Z])\u00ad(?:[ \t]*\r?\n[ \t]*)?(?=[а-яёa-z])")
PROTECTED={"не","ни","до","без","от","нет","более","менее","выше","ниже","кроме"}
NUMERIC=re.compile(r"[\s\d.,:;/|+()<>≤≥%№*\-−–—₽$€]+")


def _vocabulary(db,batch):
    """Only join ordinary hyphens if the public index independently contains the word."""
    candidates=sorted({(m[1]+m[2]).casefold() for _,row in batch if not office.structured(row)
                       for m in WRAP.finditer(row["text"])})
    known=set()
    for i in range(0,len(candidates),256):
        names=candidates[i:i+256]
        placeholders=",".join("?"*len(names))
        known.update(r[0] for r in db.execute(
            f"SELECT term FROM terms WHERE doc>=2 AND term IN ({placeholders})",names))
    return known


def prose(text,known):
    """A model input only. Never change the text in a citation, Markdown or original index."""
    def replace(m):
        joined=m[1]+m[2]
        if m[1].casefold() not in PROTECTED and joined.casefold() in known:
            return joined
        return m[1]+"-"+m[2]
    return WRAP.sub(replace,DISCRETIONARY.sub("",text))


def _delimited(row):
    return row["authority"]=="fns" and row["locator"]=="text" and "|" in row["text"]


def _cell_plan(text,known):
    """Keep row and column boundaries out of neural inference, including clipped edge rows."""
    plan=[]
    for line in text.splitlines(keepends=True):
        parts=[]
        for token in re.split(r"(\||\r\n|\r|\n)",line):
            if not token:
                continue
            if not re.search("[а-яё]{2}",token,re.I):
                parts.append(token)
                continue
            for chunk in split(token):
                body=chunk.strip()
                if body and not NUMERIC.fullmatch(body):
                    start=len(chunk)-len(chunk.lstrip())
                    parts.extend((chunk[:start],office.Text(prose(body,known)),chunk[start+len(body):]))
                else:
                    parts.append(chunk)
        plan.append((line,parts))
    return plan


def _plan(row,known):
    if office.structured(row):
        return office.plan(row,split)
    if _delimited(row):
        return _cell_plan(row["text"],known)
    return [(part,[part] if NUMERIC.fullmatch(part) else [office.Text(prose(part.strip(),known))])
            for part in split(row["text"])]


def _verify(db,ref):
    match=re.fullmatch(TOKEN,ref)
    row=db.execute(SELECT+" WHERE s.rowid=?",(int(match[2]),)).fetchone() if match else None
    if row is None or reference(match[1],row)!=ref:
        raise ValueError("Stale public source")
    return row


def _memory(root):
    folder=root/"parallel"
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    file=folder/"index.sqlite3"
    if file.is_symlink() or folder.is_symlink():
        raise ValueError("Invalid archive location")
    connection=sqlite3.connect(file,timeout=3)
    try:
        connection.row_factory=sqlite3.Row
        connection.executescript(SCHEMA)
        return connection
    except Exception:
        connection.close()
        raise


def _location(record):
    match=re.fullmatch(TOKEN,record["ref"]) if type(record["ref"]) is str else None
    if not match or match[1]!=record["layer"] or int(match[2])!=record["sid"]:
        raise ValueError("Damaged translation location")


class ReferenceMismatch(ValueError):
    """A previously cached pair that no longer meets the citation policy."""


def _validated(record,ref,row):
    _location(record)
    if (record["ref"]!=ref or record["version"]!=translation.VERSION
            or type(record["payload"]) is not str or len(record["payload"])>65536
            or record["proof"]!=_hash(ref+translation.VERSION+record["payload"])):
        raise ValueError("Damaged translation memory")
    try:
        value=json.loads(record["payload"])
        segments=value["segments"]
        originals=[s["original"] for s in segments]
        translations=[s["translation"] for s in segments]
        if ("".join(originals)==row["text"] and all(translations)
                and " ".join(translations)==record["body"]
                and value==_result(row,[(s,None) for s in originals],translations)):
            if not _valid_anchors(row,originals,translations):
                raise ReferenceMismatch("Translation reference mismatch")
            return value
    except ReferenceMismatch:
        raise
    except (TypeError,KeyError,ValueError,RecursionError):
        pass
    raise ValueError("Damaged translation pair")


JOINED="SELECT c.*, w.body FROM copies c LEFT JOIN words w ON w.rowid=c.id"


def _cached(memory,ref,row,*,strict_anchors=False):
    record=memory.execute(JOINED+" WHERE c.ref=? AND c.version=?",(ref,translation.VERSION)).fetchone()
    try:
        return _validated(record,ref,row) if record is not None else None
    except ReferenceMismatch:
        if strict_anchors:
            raise
        return None


def _direction(row):
    return "en_ru" if row["authority"]=="basel" else "ru_en"


def _result(row,plan,values):
    segments=[dict(original=orig,translation=t) for (orig,_),t in zip(plan,values,strict=True)]
    source,target=_direction(row).split("_")
    verified=all(values)
    return dict(status="translated" if verified else "unverified",review_only=True,source=source,target=target,
                digest=row["digest"],page=row["page"],segments=segments,model=translation.VERSION)


def _fingerprint(ref,row):
    # A content key may save inference, never the issuing authority or the citation.
    return _hash(json.dumps([translation.VERSION,ref.split(".")[0],row["authority"],
                             row["locator"],office.structured(row),row["text"]],ensure_ascii=False))


def _reuse(memory,db,ref,row,plan,known):
    match=memory.execute("SELECT ref FROM equivalents WHERE fingerprint=?",
                         (_fingerprint(ref,row),)).fetchone()
    if not match or match[0]==ref or type(match[0]) is not str:
        return None
    try:
        prior=_verify(db,match[0])
        if (match[0].split(".")[0]!=ref.split(".")[0] or prior["authority"]!=row["authority"]
                or prior["text"]!=row["text"] or row["locator"]!=prior["locator"]
                or _plan(prior,known)!=plan):
            return None
        result=_cached(memory,match[0],prior)
        if result and [s["original"] for s in result["segments"]]==[original for original,_ in plan]:
            return [s["translation"] for s in result["segments"]]
    except ValueError:
        # A stale or broken cache entry cannot become the source of a new pair.
        return None


def _valid_anchors(row,originals,translations):
    if not translation.same_anchors(row["text"]," ".join(translations)):
        return False
    if _delimited(row):
        for source,target in zip(originals,translations,strict=True):
            if re.findall(r"[|\r\n]",source)!=re.findall(r"[|\r\n]",target):
                return False
            for a,b in zip(source.split("|"),target.split("|"),strict=True):
                if not re.search("[а-яё]{2}",a,re.I) and a!=b:
                    return False
    return True


def _publish(memory,ref,row,plan,values):
    if all(values) and not _valid_anchors(row,[s for s,_ in plan],values):
        values=[None]*len(plan)
    if all(values) and not office.structured(row):
        # A statement can cross a segment boundary. Check the whole reconstructed passage too.
        original=" ".join(x if isinstance(x,str) else x.value for _,parts in plan for x in parts)
        if not translation.consistent(original," ".join(values),_direction(row)):
            values=[None]*len(plan)
    result=_result(row,plan,values)
    if result["status"]!="translated":
        # No partial result is promoted or stitched into a new sentence.
        for pair in result["segments"]:
            pair["translation"]=None
        return result
    payload=json.dumps(result,ensure_ascii=False,sort_keys=True)
    if len(payload)>65536:
        raise ValueError("Oversized copy")
    with memory:
        previous=memory.execute("SELECT id FROM copies WHERE ref=?",(ref,)).fetchone()
        if previous:
            memory.execute("DELETE FROM words WHERE rowid=?",(previous[0],))
            memory.execute("DELETE FROM copies WHERE id=?",(previous[0],))
        key=memory.execute("""INSERT INTO copies(ref,layer,sid,version,payload,proof) VALUES(?,?,?,?,?,?)""",
                           (ref,ref.split(".")[0],row["sid"],translation.VERSION,payload,
                            _hash(ref+translation.VERSION+payload))).lastrowid
        memory.execute("INSERT INTO words(rowid,body) VALUES(?,?)",(key," ".join(values)))
        memory.execute("INSERT OR REPLACE INTO equivalents VALUES(?,?)",(_fingerprint(ref,row),ref))
    return result


def _batch(memory,db,batch,memo=None):
    cache={} if memo is None else memo
    known=_vocabulary(db,batch)
    prepared=[(ref,row,_plan(row,known)) for ref,row in batch]
    reused={ref:values for ref,row,plan in prepared if (values:=_reuse(memory,db,ref,row,plan,known))}
    translations={}
    for direction in ("ru_en","en_ru"):
        texts=list(dict.fromkeys(t.value for ref,row,plan in prepared if ref not in reused and _direction(row)==direction
                                 for _,parts in plan for t in parts if isinstance(t,office.Text) and t.value))
        missing=[s for s in texts if (direction,s) not in cache]
        for text in texts:
            translations[direction,text]=cache.get((direction,text))
        for begin in range(0,len(missing),256):
            group=missing[begin:begin+256]
            answers=translation.translate_many(group,direction)
            for text,answer in zip(group,answers,strict=True):
                if translation.consistent(text,answer,direction):
                    translations[direction,text]=answer
                    if len(cache)<10000 and len(text)<=350:
                        cache[direction,text]=answer
    for ref,row,plan in prepared:
        values=reused.get(ref) or [office.render(parts,_direction(row),translations) for _,parts in plan]
        yield _publish(memory,ref,row,plan,values),ref in reused


def read(root,ref):
    match=re.fullmatch(TOKEN,ref) if isinstance(ref,str) else None
    if not match:
        raise ValueError("Invalid source key")
    path=db_path(root,match[1])
    if not path.is_file():
        raise ValueError("Missing original")
    with closing(readonly(path)) as db,closing(_memory(root)) as memory:
        row=_verify(db,ref)
        result=_cached(memory,ref,row)
        if result is None:
            result,_=next(_batch(memory,db,[(ref,row)]))
    # A bulk rebuild swaps the SQLite file atomically. Check its current version after inference.
    with closing(readonly(path)) as db:
        _verify(db,ref)
    return result


def hits(root,layer,db,query):
    """Verify every candidate against the live public index. Bad copies cannot surface as quotes."""
    from .property_search import words
    file=root/"parallel/index.sqlite3"
    if layer not in LAYERS or not file.is_file() or file.is_symlink():
        return set()
    tokens=list(dict.fromkeys(w for w in words(query) if w.isalpha()))[:7]
    if not tokens:
        return set()
    pattern=" AND ".join('"'+w+'"' for w in tokens)
    found=set()
    try:
        with closing(readonly(file)) as memory:
            matches=memory.execute("""SELECT c.*, w.body FROM words w JOIN copies c ON w.rowid=c.id
                WHERE words MATCH ? AND c.layer=? AND c.version=? ORDER BY rank LIMIT 1000""",
                (pattern,layer,translation.VERSION))
            for record in matches:
                try:
                    row=_verify(db,record["ref"])
                    _validated(record,record["ref"],row)
                    found.add(row["sid"])
                except (KeyError,ValueError,TypeError):
                    continue
    except sqlite3.Error:
        return set()
    return found


def audit(root):
    """Count live passages and validate saved copies. No model loads or user workspaces."""
    data=dict(model=translation.VERSION,authorities={},stale=0,damaged=0,rejected=0)
    def counts(name):
        return data["authorities"].setdefault(name,dict(total=0,eligible=0,translated=0,pending=0,review=0))
    with ExitStack() as stack:
        sources={}
        for layer,subdir in {**LAYERS,"annex":"annex"}.items():
            path=root/subdir/"index.sqlite3"
            if not path.is_file():
                continue
            if path.is_symlink() or path.parent.is_symlink():
                raise ValueError("Invalid archive location")
            db=sources[layer]=stack.enter_context(closing(readonly(path)))
            if layer in ("annex","recovery"):
                for authority,total in db.execute("""SELECT p.authority,count(*) FROM passage_meta s
                                    JOIN publications p ON p.ref=s.ref GROUP BY p.authority"""):
                    stat=counts(authority)
                    stat["total"]+=total
                    stat["review"]+=total
                continue
            for row in db.execute(SELECT):
                stat=counts(row["authority"])
                stat["total"]+=1
                stat["eligible" if _eligible(layer,row) else "review"]+=1
        path=root/"parallel/index.sqlite3"
        if path.is_file():
            if path.is_symlink() or path.parent.is_symlink():
                raise ValueError("Invalid archive location")
            memory=stack.enter_context(closing(readonly(path)))
            # Do not keep a shared read lock on the writer's database during a full scan.
            stop=memory.execute("SELECT coalesce(max(id),0) FROM copies").fetchone()[0]
            cursor=0
            while cursor<stop:
                batch=memory.execute(JOINED+" WHERE c.id>? AND c.id<=? ORDER BY c.id LIMIT 128",
                                     (cursor,stop)).fetchall()
                if not batch:
                    break
                for record in batch:
                    cursor=record["id"]
                    try:
                        _location(record)
                    except ValueError:
                        data["damaged"]+=1
                        continue
                    db=sources.get(record["layer"])
                    try:
                        if db is None or record["version"]!=translation.VERSION:
                            raise ValueError
                        row=_verify(db,record["ref"])
                    except ValueError:
                        data["stale"]+=1
                        continue
                    try:
                        _validated(record,record["ref"],row)
                    except ReferenceMismatch:
                        data["rejected"]+=1
                        continue
                    except ValueError:
                        data["damaged"]+=1
                        continue
                    counts(row["authority"])["translated"]+=1
    for stats in data["authorities"].values():
        stats["pending"]=stats["eligible"]-stats["translated"]
    return data


def populate(root,*,authority=None,limit=20,article=None,act=None,report=None,offset=0,anchors_only=False):
    """Translate a bounded number of uncached passages. Commit a complete source unit at a time."""
    if (type(limit) is not int or limit<=0 or type(offset) is not int or offset<0
            or authority not in (None,"minfin","cbr","fns","basel")
            or article is not None and (authority not in (None,"minfin") or not re.fullmatch("[0-9]{1,10}",str(article)))
            or act is not None and (authority!="cbr" or not isinstance(act,str)
                                    or not re.fullmatch("[0-9]{1,6}-(?:И|П|У|ОР|МР|ФЗ)",act))):
        raise ValueError("Invalid archive scope")
    stats=dict(attempted=0,published=0,unverified=0,cached=0,skipped=0,reused=0)
    with closing(_memory(root)) as memory:
        batch=[]
        memo={}
        def flush(db):
            for result,reused in _batch(memory,db,batch,memo):
                stats["attempted"]+=1
                stats["reused"]+=int(reused)
                stats["published" if result["status"]=="translated" else "unverified"]+=1
            if report:
                report(stats.copy())
            batch.clear()
        for layer in ("minfin","updates","core"):
            path=db_path(root,layer)
            if not path.is_file():
                continue
            with closing(readonly(path)) as db:
                if act:
                    rows=db.execute(SELECT+""" WHERE s.rowid IN (SELECT m.section FROM passage_meta m
                        JOIN publications a ON a.ref=m.ref WHERE a.authority='cbr' AND a.act=? AND m.other=0)
                        ORDER BY s.rowid""",(act,))
                else:
                    rows=db.execute(SELECT+""" WHERE (? IS NULL OR p.authority=?)
                        AND (? IS NULL OR (p.authority='minfin' AND p.document LIKE ?))
                        ORDER BY s.rowid""",(authority,authority,article,"Минфин № "+str(article)+" · %"))
                for row in rows:
                    ref=reference(layer,row)
                    if not ref:
                        stats["skipped"]+=1
                        continue
                    if offset:
                        offset-=1
                        continue
                    try:
                        if _cached(memory,ref,row,strict_anchors=True):
                            stats["cached"]+=1
                            continue
                        if anchors_only:
                            stats["skipped"]+=1
                            continue
                    except ReferenceMismatch:
                        pass
                    batch.append((ref,row))
                    if len(batch)==12 or len(batch)+stats["attempted"]>=limit:
                        flush(db)
                    if stats["attempted"]>=limit:
                        return stats
                if batch:
                    flush(db)
    return stats


if __name__=="__main__":
    from .regulatory_corpus import ROOT
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit",action="store_true",help="Verify all current public translation pairs offline")
    parser.add_argument("--anchors-only",action="store_true",help="Retry only previously indexed pairs with changed citations")
    parser.add_argument("--authority",choices=("minfin","cbr","fns","basel"))
    parser.add_argument("--article",help="Ministry article number")
    parser.add_argument("--act",help="Only directly attributed sections of the specified CBR act, e.g. 220-И")
    parser.add_argument("--limit",type=int,default=20,help="New passages to translate")
    parser.add_argument("--offset",type=int,default=0,help="Skip this many eligible passages before looking in the cache")
    args=parser.parse_args()
    if vars(args).pop("audit"):
        print(json.dumps(audit(ROOT),ensure_ascii=False,sort_keys=True,indent=2))
        raise SystemExit
    if not translation.enabled():
        parser.error("Local translation is disabled")
    for key in ("en_ru","ru_en"):
        if (args.authority=="basel" and key=="ru_en" or
                args.authority in ("cbr","minfin","fns") and key=="en_ru"):
            continue
        translation.runtime(key)
    print("Final",populate(ROOT,**vars(args),report=lambda counts:print("Progress",counts,flush=True)),flush=True)
