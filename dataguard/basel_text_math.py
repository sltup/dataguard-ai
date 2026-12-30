"""Offline search for calculations outside illustrations in a pinned BIS snapshot.

Keep high-recall candidates local. An equality, a template label, a heading and
a calculation in a worked example require different interpretations.
"""
from collections import defaultdict
from hashlib import sha256
import json
import re
import unicodedata

from lxml import html

from . import basel_evidence as evidence

MAP = evidence.MAP.with_name("text-map.json")
NOTES = MAP.with_name("text-expressions.tsv")
PIN = "1cdb5a05522dba7908bc8f2801d41858e1db346509081280341254bf915a08e2"

TAGS = {
    "equation": r"=",
    "operator": r"[×÷∑Σ±√≠−]|\s[+*/-]\s|(?<=\d)[+*/](?=[\d(])|\^\{",
    "link": r"\[[^\]]{1,110}[: ][^\]]{1,80}\].{0,180}\[|linkages across templates",
    "bound": (r"[≤≥<>]|\b(?:at least|at most|no (?:more|less)|less than|(?:high|great|low|larg|small|short|long)er "
              r"than|exceeds?|not exceeding|up to|capped|floored|cap of|floor of|must not exceed|more than)\b"),
    "calculation": (r"\b(?:equal(?:s| to)?|aggregat(?:ed|ing) by|multipl(?:y|ied|ying)|times|divi(?:ded|ding|de)|"
                    r"ratio of|(?:maximum|minimum|higher|lower|lesser|greater|smaller|larger|product|sum|average|mean|"
                    r"difference|excess|square root|absolute value|proportion|fraction|multiple|net|weighted average) "
                    r"of|difference between|subtract(?:ed|ing)?|adding|plus|minus|percentile|reduced by|increased by|"
                    r"rounded (?:to|up|down)|calculated (?:by|as|using)|netting of)\b"),
    "parameter": r"%|\b(?:basis points?|bps?|per cent|percent|weights?|coefficients?|scalars?)\b",
    "example": r"\b(?:examples?|illustrati\w+|hypothetical|assum(?:ing|e)|eg)\b",
}
PATTERNS = {name:re.compile(rx,re.I) for name,rx in TAGS.items()}
BOUNDARY = {"div","p","ul","ol","li","table","tbody","thead","tfoot","tr",
            "blockquote","dl","dt","dd","h1","h2","h3","h4","h5","h6"}
SKIP = {"script","style","noscript","svg","template","img","iframe","object","button"}


def _clean(value):
    return " ".join(value.replace("\u00ad","").replace("\u200b","").split())


def _inline(n):
    if not isinstance(n.tag,str) or n.tag in SKIP:
        return ""
    if n.tag=="br":
        return " "
    parts=[n.text or ""]
    for child in n:
        word=_inline(child)
        if child.tag in BOUNDARY:
            word=" "+word+" "
        parts.extend((word,child.tail or ""))
    value="".join(parts)
    if n.tag in ("sup","sub") and value.strip():
        if n.tag=="sup" and n.xpath(".//a"):
            return " "
        value=("_{" if n.tag=="sub" else "^{")+value.strip()+"}"
    return value


def _lines(root):
    """Emit prose blocks and labelled rows. Keep independent notes in a spanning cell apart."""
    tables={t:i for i,t in enumerate(root.iter("table"),1)}
    counters=defaultdict(int)
    def walk(n,table=None,row=None):
        if not isinstance(n.tag,str) or n.tag in SKIP:
            return
        if n.tag=="table":
            table=tables[n]
        if n.tag=="tr":
            counters[table]+=1
            row=counters[table]
            cells=[x for x in n if x.tag in ("th","td")]
            if len(cells)==1:
                yield from walk(cells[0],table,row)
            elif any(x.xpath(".//table") for x in cells):
                for cell in cells:
                    yield from walk(cell,table,row)
            else:
                yield table,row," | ".join(_clean(_inline(c)) for c in cells).strip(" |")
            return
        text=n.text or ""
        for child in n:
            if child.tag in BOUNDARY:
                if text.strip():
                    yield table,row,_clean(text)
                yield from walk(child,table,row)
                text=""
            else:
                text+=_inline(child)
            text+=child.tail or ""
        if text.strip():
            yield table,row,_clean(text)
    yield from walk(root)


def blocks(chapter,source):
    doc=html.fromstring(source,parser=html.HTMLParser(no_network=True))
    roots=[n for n in doc.iter() if "chapters-content" in n.get("class","").split()]
    if len(roots)!=1 or not re.fullmatch(r"[A-Z]{3}\d{2}",chapter):
        raise ValueError("Invalid chapter")
    nodes=[n for n in roots[0].iter() if "framework-paragraph" in n.get("class","").split()]
    items=[]
    previous=""
    upcoming={}
    next_ref=""
    number=re.compile(chapter[3:]+r"\.\d+")
    for n in reversed(nodes):
        key=n.get("id","")
        if number.fullmatch(key) or re.fullmatch(r"TABLE\.\d+",key):
            next_ref=key
        upcoming[n]=next_ref
    for ordinal,n in enumerate(nodes,1):
        key=n.get("id","")
        anchor=key
        if number.fullmatch(key):
            location="paragraph"
            reference=chapter[:3]+key
            previous=key
        elif re.fullmatch(r"TABLE\.\d+",key):
            location="disclosure"
            reference=chapter+"."+key
            previous=key
        elif key=="(3)" and number.fullmatch(previous):
            location="subpoint"
            reference=chapter[:3]+previous+key
            anchor=previous
        elif not key or re.fullmatch("bf-header-[0-9]+",key):
            location="heading"
            reference=f"{chapter}.H{ordinal:03}"
            anchor=key or upcoming[n] or previous
        else:
            raise ValueError("Unrecognised BIS section in "+chapter)
        sources=[v for v in n if "paragraph-body" in v.get("class","").split()] or [n]
        for table,row,text in (line for element in sources for line in _lines(element)):
            if not text:
                continue
            tags=[tag for tag,pattern in PATTERNS.items() if pattern.search(text)]
            items.append(dict(key=f"{chapter}-B{len(items)+1:05}",chapter=chapter,reference=reference,
                              anchor=anchor,location=location,table=table,row=row,text=text,tags=tags,
                              digest=sha256(text.encode()).hexdigest(),automatic=False))
    return items


def _compact(text):
    return "".join(c for c in unicodedata.normalize("NFKC",text).casefold() if c.isalnum() or c=="=")


def _windows(key,text):
    return [(key,text[max(0,i-18):i],text[i+1:i+19]) for i,c in enumerate(text) if c=="="]


def _consistent(left,right):
    for side in (1,2):
        a,b=left[side],right[side]
        size=min(8,len(a),len(b))
        if size and (a[-size:]==b[-size:] if side==1 else a[:size]==b[:size]):
            return True
    return False


# Page 132 interleaves cells on separate physical lines. Confirm the whole
# two-cell reading after inspecting the original, including the reversed header.
_CAPITAL_CELLS = {
    ("CAP99.5",3): ("=70of10030=1070","=70of100=1070"),
    ("CAP99.5",4): ("=85of10065=10585","=85of100=10585"),
    ("CAP99.5",5): ("=105of100125=1058105","=105of100=1058105"),
    ("CAP99.6",2): ("d=cba","e=bbdd=cba"),
}


def _interleaved(row,text,page):
    pair=_CAPITAL_CELLS.get((row["reference"],row["row"]))
    if pair is None or row["table"]!=1:
        return False
    if row["reference"]=="CAP99.6" and not text.endswith("e=bd"):
        return False
    return pair[0] in text and pair[1] in page


def _literal_row(text):
    """Keep mathematical punctuation. Never conflate 5.0% with 50% or < with >."""
    return re.sub(r"[\s|]", "", unicodedata.normalize("NFKC", text)).replace("−","-").casefold()


def align(rows,pages,spans=None):
    """Match physical sign locations and find unique literal snippets, chapter by chapter."""
    pdf={n:_compact(text) for n,text in pages}
    literals={n:_literal_row(text) for n,text in pages}
    scopes=[(spans or {}).get(row["reference"].split("(")[0]) for row in rows]
    normalized=[_compact(item["text"]) for item in rows]
    source=[pair for i,t in enumerate(normalized) for pair in _windows(i,t)]
    target=[pair for n,t in pdf.items() for pair in _windows(n,t)]
    if not pages or len(source)!=len(target):
        raise ValueError("Equality sign count differs between Markdown and BIS chapter")
    marks=defaultdict(list)
    for left,right in zip(source,target,strict=True):
        i,n=left[0],right[0]
        if n==132 and rows[i]["reference"] in ("CAP99.5","CAP99.6"):
            ok=_interleaved(rows[i],normalized[i],pdf[n])
        else:
            ok=_consistent(left,right)
        if not ok:
            raise ValueError("Check sign context at "+rows[left[0]]["key"]+" on page "+str(right[0]))
        marks[left[0]].append(right[0])
    for i,(row,text) in enumerate(zip(rows,normalized,strict=True)):
        row["equals"]=marks[i]
        hits=set(marks[i])
        scope=scopes[i]
        start,end=scope or (pages[0][0],pages[-1][0])
        if (start not in pdf or end not in pdf or start>end
                or any(not start<=n<=end for n in hits)):
            raise ValueError("Check paragraph and page in "+row["key"])
        literal=_literal_row(row["text"])
        numeric=not re.search("[a-z]",literal) and any(ch in literal for ch in "%<>≤≥±+")
        # A short row of percentages is meaningful only with its mathematical punctuation.
        if not hits and len(text)>=8 and not numeric:
            tokens={text[:36],text[-36:]}
            if len(text)>=72:
                middle=len(text)//2
                tokens.add(text[middle-18:middle+18])
            for token in tokens:
                if len(token)<8:
                    continue
                here=[n for n,t in pdf.items() if start<=n<=end and token in t]
                if len(here)==1:
                    hits.add(here[0])
        row["match"]="sign" if marks[i] else "snippet" if hits else "paragraph" if scope else "chapter"
        if not hits and scope and len(literal)>=6:
            found=[n for n,t in literals.items() if start<=n<=end and literal in t]
            if len(found)==1:
                row["match"]="literal"
                hits.add(found[0])
        row["page"]=min(hits) if hits else start
        row["last"]=max(hits) if hits else end
    # Identical tranche rows may occur several pages apart. Require a literal
    # match inside independently located neighbours. Never substitute proximity.
    for i in range(1,len(rows)-1):
        if rows[i]["match"] not in ("chapter","paragraph") or len(normalized[i])<4:
            continue
        before,after=rows[i-1],rows[i+1]
        page=before["last"]
        if (before["match"] in ("sign","snippet") and after["match"] in ("sign","snippet")
                and page==after["page"] and rows[i]["page"]<=page<=rows[i]["last"]
                and _literal_row(rows[i]["text"]) in literals[page]):
            rows[i].update(page=before["last"],last=before["last"],match="context")


def inventory():
    from .basel_markdown import passages
    pages,digest=evidence.read_markdown()
    spans={ref:(s,t) for ref,s,t,_,_ in passages(pages)}
    data=evidence.shipped()
    _,docs=evidence.chapter_docs()
    chapters=evidence.headings(pages)
    if (digest!=data["markdown"] or set(chapters)!=set(docs) or any(
            (v["start_page"],v["effective"])!=chapters[name] for name,v in data["chapters"].items())):
        raise ValueError("Mismatched Basel sources")
    result=[]
    ordered=sorted((page,c) for c,(page,_) in chapters.items())
    for i,(start,c) in enumerate(ordered):
        after=ordered[i+1][0] if i+1<len(ordered) else len(pages)+1
        chapter=blocks(c,docs[c])
        align(chapter,pages[start-1:after-1],spans)
        result.extend(chapter)
    return result


def reviewed(items,notes):
    """Bind analyst-authored notation to one block, without reprinting its original prose."""
    from .basel_math import annotated
    by_key={item["key"]:item for item in items}
    coverage={key for key,v in by_key.items() if v["equals"]}
    counts=defaultdict(int)
    assets=[]
    for line in notes.splitlines():
        if line.startswith("#") or not line:
            continue
        name=line.partition("\t")[0]
        block=name.partition(".")[0]
        counts[block]+=1
        i=counts[block]
        if block not in by_key or name!=(block if i==1 else f"{block}.{i}"):
            raise ValueError("Check text locator "+name[:32])
        r=by_key[block]
        coverage.discard(block)
        fields={k:r[k] for k in ("chapter","reference","anchor","page","last","match","location","table","row")}
        assets.append(dict(fields,id=name,source_sha256=r["digest"],signs=len(r["equals"]) if i==1 else 0))
    if coverage:
        raise ValueError("Unreviewed source equations in "+str(len(coverage))+" blocks")
    return annotated(dict(assets=assets),notes)


def manifest(items,notes):
    """Public provenance only. Local evidence and examples are never embedded in this mapping."""
    data=notes.decode("utf8")
    keys={r["id"].partition(".")[0] for r in reviewed(items,data)}
    fields=("key","chapter","reference","anchor","page","last","match","location",
            "table","row","digest","equals")
    records=[{k:r[k] for k in fields} for r in items if r["key"] in keys]
    if (sum(len(r["equals"]) for r in records)!=315 or len(items)!=13446
            or any(r["match"] in ("chapter","paragraph") for r in records)):
        raise ValueError("Check text coverage and every ambiguous physical page")
    meta=dict(pdf=evidence.basel.PINNED,markdown=evidence.shipped()["markdown"],
              chapters=evidence.CHAPTER_PIN,notes=sha256(notes).hexdigest(),blocks=len(items))
    enc=lambda item:json.dumps(item,separators=(",",":"),sort_keys=True)
    return (enc(meta)[:-1]+',\n"records":[\n'+",\n".join(map(enc,records))+"\n]}\n").encode()


def checked(raw,notes):
    if sha256(raw).hexdigest()!=PIN:
        raise ValueError("Invalid text inventory")
    index=json.loads(raw)
    if (index["notes"]!=sha256(notes).hexdigest() or index["pdf"]!=evidence.basel.PINNED
            or index["markdown"]!=evidence.shipped()["markdown"] or index["chapters"]!=evidence.CHAPTER_PIN):
        raise ValueError("Unrecognised BIS text annotations")
    return reviewed(index["records"],notes.decode("utf8"))


def shipped():
    return checked(MAP.read_bytes(),NOTES.read_bytes())
