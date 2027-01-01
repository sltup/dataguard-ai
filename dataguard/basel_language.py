"""Resumable English to Russian drafting on a verified *public* Basel edition.

Raw inference is private scratch data. It has no authority to activate a rule, enter
the agent index or supersede an English source. The review step runs separately.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import time
import unicodedata

from . import basel_edition as edition, translation

ORDER = "RBC CAP LEV LEX NSF LCR OPE SCO MGN BCP CRE MAR SRP DIS".split()
CACHE = "drafts.sqlite3"
TABLES = ("english","alternates","context_v1")
RETRIES = "context_nbest_v1"
SPACE = re.compile(r"\s+")
SENTENCE = re.compile(r"(?<!\b[A-Z])(?<![.\s]\d)(?<!\b\d\d)(?<=[.?!])\s+(?=[A-Z(\d])")


def originals(folder=edition.ROOT):
    pages = edition.source_pages(folder)
    body = edition.passages(pages)
    # Before chapter SCO10 the PDF also has a cover, contents and a section title.
    start = body[0][1]
    if start!=8:
        raise ValueError("Unexpected introductory pages")
    for n,page in enumerate(pages[:start-1],1):
        content = " ".join(unicodedata.normalize("NFKC",page).split())
        yield f"front-{n}",n,n,edition.EDITION,content
    yield from body


def sentences(text):
    """Split only at clause/word boundaries, never in the middle of a BIS reference."""
    anchors = [m.span() for m in translation._LITERAL.finditer(text)]
    pos = 0
    while pos < len(text):
        end = min(len(text),pos+400)
        window = text[pos:end]
        cuts = [m.end() for m in SENTENCE.finditer(window)
                if not re.search(r"\b\d{1,3}\.\s+$",window[:m.end()])]
        if cuts:
            end = pos+next((i for i in cuts if i>=90),cuts[-1])
        elif end<len(text):
            cuts = [m.end() for m in re.finditer(r"[,;:]\s+",window) if m.end()>140]
            if not cuts:
                cuts = [m.end() for m in SPACE.finditer(window)]
            if cuts:
                end = pos+cuts[-1]
        for a,b in anchors:
            if a<end<b:
                end = b if a<=pos else a
                break
        chunk = text[pos:end]
        if not chunk:
            raise ValueError("Failed to split language span")
        main = chunk.strip()
        if not main:
            yield chunk,False
        else:
            prefix = len(chunk)-len(chunk.lstrip())
            if prefix:
                yield chunk[:prefix],False
            yield main,bool(re.search("[A-Za-z]{2}",translation._LITERAL.sub("",main)))
            if chunk[-1].isspace():
                yield chunk[prefix+len(main):],False
        pos = end


def contextual(parts):
    """Use a second decoding path for whole sentences, anchored to the same pinned model."""
    model = translation.runtime("en_ru")
    tokens = model.codec.encode(parts,out_type=str,num_threads=1)
    groups = {}
    batch = [""]*len(parts)
    for i,words in enumerate(tokens):
        if not words or len(words)>510:
            continue
        limit = next(k for k in (48,112,208,320,512) if k>=min(512,2*len(words)+14))
        groups.setdefault(limit,[]).append(i)
    for limit,ids in groups.items():
        answers = model.engine.translate_batch(
            [tokens[i] for i in ids], beam_size=3, max_batch_size=640, batch_type="tokens",
            max_input_length=0,max_decoding_length=limit,disable_unk=True,
        )
        for i,item in zip(ids,answers,strict=True):
            result = item.hypotheses[0]
            if len(result)<limit:
                batch[i] = model.codec.decode(result)
    return list(zip(parts,batch,strict=True))


def simple(parts):
    return list(zip(parts,translation.runtime("en_ru")(parts),strict=True))


def recommendation(text):
    """Only unambiguous English recommendations can use the soft-modal decoder."""
    return bool(re.search(r"\bshould\b",text,re.I) and not re.search(
        r"\b(?:shall|must|required|mandatory|obliged|obligation|need(?:s)? to)\b",text,re.I))


def alternatives(parts):
    """Return full hypotheses. Never splice in a missing date, sign, exception or threshold."""
    model = translation.runtime("en_ru")
    tokens = model.codec.encode(parts,out_type=str,num_threads=1)
    soft = model.codec.encode(["должны","должен","должна","должно","обязан","обязаны",
                               "обязана","обязано"],out_type=str,num_threads=1)
    groups = {}
    batch = [[] for _ in parts]
    for i,words in enumerate(tokens):
        if words and len(words)<=510:
            limit = next(k for k in (64,144,256,512) if k>=min(512,2*len(words)+14))
            groups.setdefault((limit,recommendation(parts[i])),[]).append(i)
    for (limit,maybe),ids in groups.items():
        answers = model.engine.translate_batch(
            [tokens[i] for i in ids], beam_size=5, num_hypotheses=5, max_batch_size=640,
            batch_type="tokens", max_input_length=0, max_decoding_length=limit,
            suppress_sequences=soft if maybe else None, disable_unk=True,
        )
        for i,item in zip(ids,answers,strict=True):
            batch[i] = list(dict.fromkeys(model.codec.decode(h) for h in item.hypotheses if len(h)<limit))
    return [(s,json.dumps(rows,ensure_ascii=False)) for s,rows in zip(parts,batch,strict=True)]


def enqueue(path, spans, *, table="context_v1", workers=2):
    if table not in (*TABLES,RETRIES) or not 1<=workers<=6 or path.is_symlink():
        raise ValueError("Invalid local inference configuration")
    with closing(sqlite3.connect(path,timeout=60)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE IF NOT EXISTS metadata (name TEXT PRIMARY KEY, digest TEXT)")
        signature = sha256((translation.VERSION+translation.PACKAGES["en_ru"][1]).encode()).hexdigest()
        with db:
            db.execute("INSERT OR IGNORE INTO metadata VALUES('model',?)",(signature,))
            if db.execute("SELECT digest FROM metadata WHERE name='model'").fetchone()!=(signature,):
                raise ValueError("Start a fresh local cache for this model")
            db.execute(f"CREATE TABLE IF NOT EXISTS {table} (source TEXT PRIMARY KEY, target TEXT NOT NULL)")
        done = {s for s, in db.execute(f"SELECT source FROM {table}")}
        todo = [s for s in dict.fromkeys(spans) if s not in done]
        start = time.monotonic()
        print(table, len(todo), "new spans", sum(map(len,todo)), "characters", flush=True)
        if not todo:
            return
        fn = {"context_v1":contextual,RETRIES:alternatives}.get(table,simple)
        with ProcessPoolExecutor(max_workers=workers) as pool:
            count = 0
            for batch in pool.map(fn,[todo[i:i+48] for i in range(0,len(todo),48)]):
                with db:
                    db.executemany(f"INSERT OR IGNORE INTO {table} VALUES (?,?)",batch)
                count += len(batch)
                if count==48 or count%480==0 or count==len(todo):
                    print(table, count, "/",len(todo), round(time.monotonic()-start),"s",flush=True)


def ordered(rows):
    return sorted(rows,key=lambda r: ORDER.index(r[0][:3]) if r[0][:3] in ORDER else len(ORDER))


def run(folder, path, workers):
    rows = ordered(originals(folder))
    enqueue(path, (s for *_,text in rows for s,needed in sentences(text) if needed),workers=workers)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers",type=int,default=2)
    parser.add_argument("--folder",type=Path,default=edition.ROOT)
    parser.add_argument("--cache",type=Path)
    args = parser.parse_args()
    run(args.folder,args.cache or args.folder/CACHE,args.workers)
