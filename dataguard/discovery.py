"""Read-only, high recall search over public Markdown, outside executable rules.

An address in this index deliberately has no candidate ID. A mention, typo or
example may help find a source but can never be used to approve a check.
"""
from contextlib import ExitStack, closing
import heapq
import hashlib
import re
import sqlite3

from .act_search import accepted, rank_spans, replace_spans
from .property_search import TextIndex, words
from .source_markdown import EXAMPLE, quality, read_pages
from .regulatory_index import DOCUMENTS

ISSUES={
    doc.sha256:doc for doc in DOCUMENTS.values() if doc.sha256 and doc.url.startswith("https://www.cbr.ru/")}

SCHEMA="""
CREATE TABLE publications(
  ref INTEGER PRIMARY KEY,authority,document,digest,url,locator,act,md_hash,
  UNIQUE(authority,document,digest));
CREATE VIRTUAL TABLE passages USING fts5(body,ref UNINDEXED,page UNINDEXED,
  tags UNINDEXED,example UNINDEXED,quality UNINDEXED);
CREATE TABLE passage_meta(section INTEGER PRIMARY KEY,ref INTEGER,page INTEGER,example INTEGER,
  quality TEXT,tags TEXT,other INTEGER);
CREATE INDEX by_publication ON passage_meta(ref,page);
CREATE TABLE act_links(number,section,level INTEGER,pos INTEGER,
  PRIMARY KEY(number,section)) WITHOUT ROWID;
CREATE INDEX by_link ON act_links(number,level,section);
CREATE VIRTUAL TABLE terms USING fts5vocab(passages,'row');
CREATE VIRTUAL TABLE spelling USING fts5(word,tokenize='trigram');
CREATE TABLE rule_sources(number,fragment,PRIMARY KEY(number,fragment)) WITHOUT ROWID;
"""
# OCR substitutions are only proposed for inspection, never applied to a document or rule.
LOOKALIKES = str.maketrans("ОоOoЗзбIlІ","0000336111")
AMBIGUOUS = re.compile(r"(?<!\w)(?=[0-9ОоOoЗзбIlІ]{0,5}\d)([0-9ОоOoЗзбIlІ]{2,6})(\s{0,8}[-‐‑–—−]\s{0,8}(?:И|П|У|ФЗ|МР|ОР))",re.I)
LOST_DASH = re.compile(r"(?<!\w)([0-9](?:[ \u00a0\u202f]{0,2}[0-9]){1,3})[ \n\t\u00a0]{0,4}(ФЗ|МР|ОР|И|П|У)(?=\W|$|[а-яё]{2})")


def readings(text):
    """Always keep lower-ranked interpretations available in the review list."""
    for group in rank_spans(text):
        for i,hit in enumerate(group):
            confident=(i==0 and hit.score>=.8 and (len(group)==1 or hit.score-group[1].score>=.3))
            yield hit.number, hit.start, confident
    for hit in AMBIGUOUS.finditer(text):
        if (normal:=hit[1].translate(LOOKALIKES))!=hit[1]:
            for candidate in accepted(normal+hit[2]):
                yield candidate.number,hit.start(),False
    for hit in LOST_DASH.finditer(text):
        for candidate in accepted(hit[1]+"-"+hit[2]):
            yield candidate.number,hit.start(),False


def source_number(document):
    # A title "X · changes to Y" is owned by X. Y is only a cross-reference.
    head=document.split("·",1)[0].strip().removeprefix("№").strip()
    return next((h.number for h in accepted(head) if h.start==0 and h.end==len(head)),None)


def outside(digest,page):
    """Verified pages in a whole issue. Other acts remain searchable as issue context."""
    doc=ISSUES.get(digest)
    return bool(doc and not doc.first<=page<=doc.last)


def sections(body):
    # Overlap preserves a broken reference even across a window boundary.
    for start in range(0,len(body),1440):
        part=body[start:start+1600]
        if part.strip():
            yield part
        if start+1600>=len(body):
            break


def add(db, key, md, url, locator, tags, stats):
    authority,document,digest=key
    number=source_number(document)
    ref=db.execute("INSERT INTO publications(authority,document,digest,url,locator,act,md_hash) VALUES(?,?,?,?,?,?,?)",
                   (*key,url,locator,number,hashlib.sha256(md.encode()).hexdigest())).lastrowid
    for page,body in read_pages(md):
        if not body.strip():
            continue
        stats["searchable_pages"]+=1
        rating="review" if locator in ("ocr","annex") else quality(body,authority=="basel")
        for text in sections(body):
            labels="|"+"|".join(name for name,pattern in tags.items() if pattern.search(text))+"|"
            example=int(bool(EXAMPLE.search(text)))
            section=db.execute("INSERT INTO passages VALUES(?,?,?,?,?,?)",
                               (text,ref,page,labels,example,rating)).lastrowid
            other=outside(digest,page)
            db.execute("INSERT INTO passage_meta VALUES(?,?,?,?,?,?,?)",
                       (section,ref,page,example,rating,labels,int(other)))
            links={number:(0,0)} if number and not other else {}
            for code,pos,strong in readings(text):
                value=(1 if strong else 2,pos)
                if code not in links or value<links[code]:
                    links[code]=value
            db.executemany("INSERT INTO act_links VALUES(?,?,?,?)",[(n,section,*v) for n,v in links.items()])
            stats["passages"]+=1
    return number


def finish(db):
    db.execute("""INSERT INTO spelling(word) SELECT term FROM terms WHERE length(term) BETWEEN 4 AND 48
                  AND term NOT GLOB '*[^а-яёa-z]*'""")
    db.execute("INSERT INTO passages(passages) VALUES('optimize')")
    db.execute("INSERT INTO spelling(spelling) VALUES('optimize')")


def expand(db,tokens):
    words_out=set()
    for token in tokens[:9]:
        words_out.add('"'+token+'"')
        if not token.isalpha() or len(token)<5:
            continue
        words_out.add('"'+token[:max(3,len(token)-3)]+'"*')
        if db.execute("SELECT 1 FROM terms WHERE term=?",(token,)).fetchone():
            continue
        trigrams=sorted({token[i:i+3] for i in range(len(token)-2)})
        choices=[item[0] for item in db.execute(
            "SELECT word FROM spelling WHERE spelling MATCH ? ORDER BY rank LIMIT 32",
            (" OR ".join('"'+s+'"' for s in trigrams),))]
        if choices:
            near=zip(TextIndex(choices).score(token),choices)
            words_out.update('"'+w+'"' for value,w in heapq.nlargest(6,near) if value>=.25)
    return " OR ".join(sorted(words_out))


CATEGORIES=('source','mention','alternative','text','example')


def _targets(query,authority,product):
    """Use known properties for recall, without selecting a legal basis or date."""
    from .property_search import search
    from .rule_graph import catalog
    numbers={n for n,_,certain in readings(query) if certain}
    clauses=set(re.findall(r"(?<![\w.])\d{1,2}(?:[.]\d+){1,2}(?![.\d])",query))
    ranked=search(query,authority=authority,product=product)
    focus=set()
    aliases=set()
    suggested=next((r["cases"] for r in ranked["items"] if r["id"]==ranked["suggestion"]),())
    for key,s in catalog().items():
        if numbers and s["document"].split()[0] not in numbers:
            continue
        if key in suggested or numbers and s.get("clause") in clauses:
            page=s["url"].rsplit("#page=",1)[-1]
            focus.add((s["document"],int(page) if page.isdigit() else 0))
            if s["kind"]=="threshold":
                aliases.add(s["code"].lower())
    return sorted(focus),sorted(aliases)


def _plan(db,query,authority,product,only_mentions,targets,aliases,ministry=None,extra_terms=(),
          *,layer=None,translated=()):
    from .minfin_subjects import ranked_refs
    from .language_search import field_names
    numbers={}
    for number,_,confident in readings(query):
        numbers[number]=confident or numbers.get(number,False)
    strong={code for code,ok in numbers.items() if ok}
    tokens=list(dict.fromkeys(words(replace_spans(query,remove=True))))
    fields=[] if numbers else field_names(query)
    if not numbers:
        tokens=list(dict.fromkeys([*fields,*aliases,*tokens[:5],*extra_terms,*tokens[5:]]))
    boost=ranked_refs(db,ministry) if not numbers else {}
    if only_mentions and not strong or not numbers and not tokens and not boost:
        return None
    args=[]
    where=[]
    extra=""
    if authority:
        where.append("p.authority=?")
        args.append(authority)
    if product:
        if not re.fullmatch(r"[a-z_]{1,32}",product):
            return None
        where.append("instr(s.tags,?)>0")
        args.append("|"+product+"|")
    current=db.execute("SELECT 1 FROM sqlite_master WHERE name='passage_meta'").fetchone()
    table="passage_meta" if current else "passages"
    key="s.section" if current else "s.rowid"
    if numbers:
        # Keep the best explanation per passage even for multi-act questions.
        picks=list(strong if only_mentions else numbers)
        marks=",".join("?" for _ in picks)
        high=",".join("?" for _ in strong) or "NULL"
        extra=f""" JOIN (SELECT section, MIN(CASE WHEN number IN ({high}) THEN level ELSE 2 END) AS tier,
                           MIN(pos) AS pos FROM act_links WHERE number IN ({marks}) GROUP BY section) a
                           ON {key}=a.section"""
        args=sorted(strong)+picks+args
        if only_mentions:
            where.append("tier=1 AND s.example=0")
        tier="tier"
        order="s.page,p.document,p.digest,"+key
        pos="pos"
    elif boost and current:
        # Keep all text matches even when the standard's number only occurs on its cover.
        # References here are SQLite INTEGER PRIMARY KEY values, never query text.
        keys=",".join(str(int(k)) for k in boost)
        exact=",".join(str(int(k)) for k,v in boost.items() if v==100) or "NULL"
        points=re.findall(r"\b(?:пункт[аеу]?|п\.)\s*([0-9]{1,3}(?:\.[0-9]{1,3}){0,3})\b",query,re.I)
        if points:
            tokens=list(dict.fromkeys([*points,*tokens]))
        expression=expand(db,tokens)
        parts=f"SELECT section AS sid,0.0 AS relevance FROM passage_meta WHERE ref IN ({keys})"
        if expression:
            # A matching passage deep in the act must be ranked before the first page window.
            score="rank"
            prefix=[]
            if len(points)==1:
                score+=" - CASE WHEN body LIKE ? OR body LIKE ? OR body LIKE ? THEN 1000 ELSE 0 END"
                prefix=[points[0]+". %","% · "+points[0]+". %","%\n"+points[0]+". %"]
            parts=f"""WITH matching AS MATERIALIZED
                        (SELECT rowid AS sid,{score} AS relevance FROM passages WHERE passages MATCH ?)
                      SELECT * FROM matching UNION ALL {parts} AND section NOT IN (SELECT sid FROM matching)"""
            args[:0]=[*prefix,expression]
        if translated:
            ids=",".join(str(int(k)) for k in sorted(translated))
            parts=f"SELECT sid,min(relevance) AS relevance FROM (SELECT * FROM ({parts}) UNION ALL SELECT section,-8.0 FROM passage_meta WHERE section IN ({ids})) GROUP BY sid"
        extra=f" JOIN ({parts}) hits ON hits.sid=s.section"
        tier,pos=f"CASE WHEN p.ref IN ({exact}) THEN 0 ELSE 3 END","0"
        order="hits.relevance,s.page,"+key
    else:
        expression=expand(db,tokens)
        if not expression:
            return None
        args.append(expression)
        tier,pos="3","0"
        if current and translated:
            ids=",".join(str(int(k)) for k in sorted(translated))
            extra=f""" JOIN (SELECT sid,min(relevance) AS relevance FROM (
                SELECT rowid AS sid,rank AS relevance FROM passages WHERE passages MATCH ?
                UNION ALL SELECT section,-8.0 FROM passage_meta WHERE section IN ({ids})
                ) GROUP BY sid) hits ON hits.sid=s.section"""
            args.insert(0,args.pop())
            order="hits.relevance,"+key
        else:
            where.append("passages MATCH ?")
            if current:
                extra=" JOIN passages ON passages.rowid=s.section"
            order="rank,"+key
    base=f" FROM {table} s JOIN publications p ON p.ref=s.ref {extra} WHERE "+(" AND ".join(where) or "1")
    category=f"CASE WHEN s.example=1 THEN 4 ELSE {tier} END"
    counts=dict(db.execute("SELECT "+category+" AS category,count(*)"+base+" GROUP BY category",args))
    if not counts:
        return None
    clauses=[]
    binds=[]
    for name,page in targets:
        clauses.append("(p.document=? AND s.page=?)" if page else "p.document=?")
        binds.append(name)
        if page:
            binds.append(page)
    anchor=(" OR ".join(clauses)) or "0"
    if fields:
        # Match the original XSD field before preferring a more readable but unrelated
        # passage. This is only a rank bonus within the same result category.
        anchor=f"({anchor}) + 4*({key} IN (SELECT rowid FROM passages WHERE passages MATCH ?))"
        binds.append(" OR ".join('"'+field+'"' for field in fields))
    if boost and current:
        weights=" ".join(f"WHEN {int(k)} THEN {int(v)}" for k,v in boost.items())
        anchor=f"({anchor})+CASE p.ref {weights} ELSE 0 END"
        if len(points)==1:
            anchor+=" + CASE WHEN hits.relevance < -999 THEN 32 ELSE 0 END"
    if numbers:
        marks=",".join("?" for _ in numbers)
        # Inside a collected edition, only the verified span belongs to the act.
        proper=" AND s.other=0" if current else ""
        anchor=f"2*({anchor})+CASE WHEN p.act IN ({marks}){proper} THEN 1 ELSE 0 END"
        binds.extend(numbers)
    point=points[0] if boost and current and len(points)==1 else ""
    return dict(db=db,counts=counts,base=base,args=args,category=category,pos=pos,order=order,tokens=tokens,point=point,
                key=key,anchor=anchor,binds=binds,layer=layer,translated=translated,fields=fields)


def _find(plan,level,offset,limit):
    """Sort metadata in SQL. Only read bodies for the bounded result window."""
    db=plan["db"]
    selector=f"""SELECT {plan['key']} AS sid,{plan['pos']} AS focus,({plan['anchor']}) AS anchor,
                 s.quality='text' AS readable""" + plan["base"] + (
                 f" AND {plan['category']}=? ORDER BY anchor DESC, readable DESC,{plan['order']} LIMIT ? OFFSET ?")
    args=[*plan["binds"],*plan["args"],level,limit,offset]
    selected=list(db.execute(selector,args))
    if not selected:
        return []
    marks=",".join("?" for _ in selected)
    raw=db.execute(f"""SELECT s.rowid AS sid,p.authority,p.document,p.digest,p.md_hash,p.url,p.locator,s.page,s.quality,
                       s.body AS text FROM passages s JOIN publications p ON p.ref=s.ref
                       WHERE s.rowid IN ({marks})""",[r["sid"] for r in selected])
    found={row["sid"]:dict(row) for row in raw}
    items=[]
    from .parallel_text import reference
    tokens=plan["tokens"]
    for row in selected:
        entry=found[row["sid"]]
        ref=reference(plan["layer"],entry)
        if ref:
            entry["parallel_key"]=ref
        if entry["sid"] in plan["translated"]:
            entry["via_translation"]=True
        del entry["sid"],entry["md_hash"]
        if outside(entry["digest"],entry["page"]):
            entry["document"]="Вестник Банка России · выпуск целиком · "+entry["digest"][:10]
        text=entry["text"]
        pivot=row["focus"]
        if tokens:
            positions=[text.lower().find(w[:max(3,len(w)-3)]) for w in tokens]
            pivot=next((x for x in positions if x>=0),pivot)
        if plan["fields"]:
            match=re.search(r"(?<![a-zA-Z0-9])(?:"+"|".join(plan["fields"])+r")(?![a-zA-Z0-9])",text,re.I)
            if match:
                pivot=match.start()
        if plan["point"]:
            line=re.search(r"(?:^| · |\n)"+re.escape(plan["point"])+r"\. ",text)
            if line:
                pivot=line.start()
        left=max(0,pivot-140)
        entry.update(text=text[left:left+520],match=CATEGORIES[level],status="review")
        items.append((row["anchor"],row["readable"],entry))
    return items


def _window(plans,level,offset,limit):
    # Fuse the leaders from all indexes before showing any tail. Remaining
    # rows keep a deterministic order so changing page size loses no passage.
    size=48
    head_length=sum(min(p["counts"].get(level,0),size) for p in plans)
    result=[]
    if offset<head_length:
        leaders=[item for plan in plans if plan["counts"].get(level,0)
                 for item in _find(plan,level,0,size)]
        tokens=plans[0]["tokens"]
        scores=(TextIndex([item[2]["text"] for item in leaders]).score(" ".join(tokens))
                if tokens else [0]*len(leaders))
        ordered=sorted(zip(leaders,scores),key=lambda pair:(
            -pair[0][0],-pair[0][1],-pair[1]))
        result=[entry for (_,_,entry),_ in ordered[offset:offset+limit]]
    skip=max(offset-head_length,0)
    for plan in plans:
        tail=max(0,plan["counts"].get(level,0)-size)
        if tail>skip and len(result)<limit:
            result.extend(entry for _,_,entry in _find(plan,level,size+skip,limit-len(result)))
        skip=max(0,skip-tail)
    return result


def discover(root,query,authority=None,product=None,*,limit=20,offset=0,only_mentions=False,category=None):
    """All matches are pageable, including items scored below the approval threshold."""
    from .regulatory_corpus import indexes
    if not 1<=limit<=50 or offset<0 or not 1<=len(query)<=700:
        raise ValueError("Invalid search limits")
    if category is not None and category not in CATEGORIES:
        raise ValueError("Invalid category")
    from .language_search import canonical,expansion
    from .parallel_text import hits,layer_for
    query=canonical(query)
    items=[]
    total=0
    missing=False
    counts={key:0 for key in CATEGORIES}
    paths=list(indexes(root))
    from .minfin_subjects import selection
    lexical=paths and not only_mentions and not any(readings(query))
    extra=expansion(query,authority) if lexical else []
    ministry=selection(query) if paths and authority in (None,"minfin") else {}
    if extra and paths and not ministry and authority in (None,"minfin"):
        ministry=selection(" ".join(extra))
    targets,aliases=_targets(query,authority,product) if paths else ([],[])
    with ExitStack() as stack:
        plans=[]
        for path in paths:
            db=stack.enter_context(closing(sqlite3.connect(path,uri=True)))
            db.row_factory=sqlite3.Row
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='passages'").fetchone():
                missing=True
                continue
            layer=layer_for(root,path)
            translated=hits(root,layer,db,query) if lexical else ()
            plan=_plan(db,query,authority,product,only_mentions,targets,aliases,ministry,extra,
                       layer=layer,translated=translated)
            if plan:
                plans.append(plan)
        for level,name in enumerate(CATEGORIES):
            count=counts[name]=sum(p["counts"].get(level,0) for p in plans)
            if category and category!=name:
                continue
            skip=max(0,offset-total)
            if skip<count and len(items)<limit:
                items.extend(_window(plans,level,skip,limit-len(items)))
            total+=count
    return dict(items=items,total=total,offset=offset,partial=missing or not paths,counts=counts)
