"""Read-only, bilingual retrieval for the pinned Basel calculations and teaching examples."""
from collections import Counter, defaultdict
from copy import deepcopy
from functools import lru_cache
from hashlib import sha256
import re
import threading

from . import basel, basel_book, basel_evidence, basel_math, basel_text_math
from .basel_cases import cases
from .property_search import TextIndex

EDITION="2026-12-19"
GROUPS={"calculation":{"formula","condition","fragment"},"notation":{"definition","symbol"},
        "example":{"illustration"},"diagram":{"diagram"}}
# Never infer a dependency from matching letters across unrelated formulas.
EDGES=(
    ("RBC20-B00010","RBC90-B00001","RBC90-B00010"),
    ("RBC20-B00011","RBC20-B00019","RBC20-B00045","OPE25-B00006"),
    ("RBC20-B00019","RBC20-B00041"),
    ("OPE25-B00006","OPE25-001","OPE25-B00013","OPE25-006"),
    ("OPE25-B00020","OPE25-006","OPE25-B00021","OPE25-B00022","OPE25-B00024.2"),
    ("OPE25-002","OPE25-B00013"),("OPE25-005","OPE25-B00011"),
    ("OPE25-003","DIS60-B00074"),("OPE25-004","DIS60-B00080"),
    ("OPE25-005","DIS60-B00085"),("OPE25-002","DIS60-B00088"),
    ("DIS60-B00089","DIS60-B00095"),("MAR33-007","DIS50-B00107"),
    ("MAR33-006","DIS50-B00103"),("CRE41-003","CRE41-B00015","CRE41-B00016","CRE41-B00017"),
    ("CRE22-001","CRE22-B00022","CRE22-B00023"),
)
CONFLICTS=(("DIS20-B00205","DIS50-B00109"),("DIS21-B00070","DIS50-B00113"))
REVIEW={k for pair in CONFLICTS for k in pair}
EXPLICIT=re.compile(r"\b(?:формул\w*|выражени\w*|уравнени\w*|математик\w*|formula\w*|equation\w*)\b",re.I)
FAMILY=r"(?:SCO|CAP|RBC|CRE|MAR|OPE|LEV|LCR|NSF|LEX|MGN|SRP|DIS|BCP)"
REFERENCE=re.compile(r"\b("+FAMILY+r")\s*(\d{2})(?:\s*[.]\s*((?:TABLE\s*[.]\s*|H)?\d+(?:\(\d+\))?))?(?![\w])",re.I)
KEY=re.compile(r"\b[A-Z]{3}\d{2}-(?:B\d{5}(?:\.\d+)?|\d{3})\b",re.I)
CELL=re.compile(r"\b([A-Z]{2,5}\d)\s*[: ]\s*(\d+[a-z]?)(?:\s*/\s*([a-z]))?\b",re.I)
IGNORED=re.compile(r"\b(?:basel|bcbs|bis|базел\w*|расч[её]т\w*|пункт\w*|форм\w*|please|the|of|в|для|по|как|и|на)\b",re.I)
BOOT=threading.Lock()


def _group(kind):
    return next(group for group,kinds in GROUPS.items() if kind in kinds)


def _words(text):
    return set(re.findall(r"[a-zа-яё][a-zа-яё0-9]*",text.lower()))


def _evidence(row):
    variables=" ".join(" ".join(term["outputs"]+term["inputs"]) for term in row["expressions"])
    cells=re.findall(r"\b([A-Za-z]+\d)\[(\d+)", " ".join(x["text"] for x in row["expressions"]))
    return " ".join((basel_book.search_fragment(row),variables," ".join(k+"_r"+n for k,n in cells)))


def _short(row):
    return {k:row[k] for k in ("id","reference","page","last","chapter","kind","group","ru","en",
                               "effective","origin","review","automatic")}


@lru_cache(maxsize=1)
def _load():
    chapters=basel_evidence.shipped()["chapters"]
    raw=basel_math.graphics()+basel_text_math.shipped()
    entries={}
    related=defaultdict(set)
    paragraphs=defaultdict(list)
    for r in raw:
        c=r["reference"][:5]
        anchor=r.get("anchor",r["reference"][3:])
        if anchor.startswith("85.TABLE."):
            anchor=anchor[3:]
        r.update(page=r["page"],last=r.get("last",r["page"]),chapter=c,group=_group(r["kind"]),
                 origin="image" if "image_sha256" in r else "text",review=r["id"] in REVIEW,
                 effective=chapters[c]["effective"],url=chapters[c]["url"]+"#"+anchor)
        entries[r["id"]]=r
        paragraphs[r["reference"]].append(r["id"])
    if len(entries)!=len(raw):
        raise ValueError("Duplicate record")
    demos=cases()
    for keys in (*CONFLICTS,*EDGES,*(d["sources"] for d in demos)):
        if not set(keys)<=entries.keys():
            raise ValueError("Missing linked evidence")
        for key in keys:
            related[key].update(k for k in keys if k!=key)
    for key,r in entries.items():
        others=sorted(related[key],key=lambda k:(k not in REVIEW,k))
        for k in paragraphs[r["reference"]]:
            if k!=key and k not in related[key] and ".TABLE." not in r["reference"]:
                others.append(k)
        r["related"]=[_short(entries[k]) for k in others[:14]]
        r["cases"]=[d for d in demos if key in d["sources"]]
    docs=[_evidence(r) for r in raw]
    return entries,TextIndex([t.replace("_"," ") for t in docs]),[
        (_words(t.replace("_"," ")),t.lower()) for t in docs],demos


def _catalogue():
    with BOOT:
        return _load()


def catalogue_records():
    return deepcopy(list(_catalogue()[0].values()))


def detail(key):
    if not isinstance(key,str) or len(key)>32 or not KEY.fullmatch(key):
        raise ValueError("Unknown record")
    row=_catalogue()[0].get(key)
    if row is None:
        raise ValueError("Unknown record")
    return dict(deepcopy(row),local_pdf=basel.SNAPSHOT.is_file())


def _rank(query,index,records,docs):
    names={x.upper() for x in KEY.findall(query)}
    rest=KEY.sub(" ",query)
    refs=[(a.upper()+n,re.sub(r"\s","",tail.upper())) for a,n,tail in REFERENCE.findall(rest)]
    cells=[(name+"_r"+n+("_"+col if col else "")).lower() for name,n,col in CELL.findall(rest)]
    bare=IGNORED.sub(" ",EXPLICIT.sub(" ",REFERENCE.sub(" ",rest)))
    tokens=_words(bare)
    has_exact=bool(names or refs or cells)
    scores=index.score(bare) if tokens else (0 for _ in records)
    for r,score,(words,full) in zip(records,scores,docs,strict=True):
        if names and r["id"].upper() not in names:
            continue
        if refs and not any(r["chapter"]==ch and (not tail or r["reference"]==ch+"."+tail)
                            for ch,tail in refs):
            continue
        if cells and not any(re.search(r"\b"+re.escape(k)+r"(?![a-z0-9])",full) for k in cells):
            continue
        overlap=len(tokens & words)/max(1,len(tokens))
        if query.strip() and not has_exact and overlap<0.4 and score<0.21:
            continue
        relevance=score+0.38*overlap
        if query.strip():
            relevance+=dict(calculation=0.075,notation=0,example=-0.04,diagram=-0.025)[r["group"]]
            relevance+=0.1 if r["review"] and cells else 0
            relevance+=0.05 if r["kind"]=="formula" else 0
        yield relevance,r


def search(query="",*,group=None,section=None,offset=0,limit=20):
    if (not isinstance(query,str) or len(query)>240 or any(ord(x)<32 for x in query)
            or group is not None and group not in GROUPS
            or section is not None and (not isinstance(section,str) or not re.fullmatch(r"[A-Z]{3}\d{2}",section))
            or type(offset) is not int or not 0<=offset<=100000 or type(limit) is not int or not 1<=limit<=30):
        raise ValueError("Invalid catalogue filters")
    entries,index,docs,demos=_catalogue()
    sections=Counter(r["chapter"] for r in entries.values())
    if section and section not in sections:
        raise ValueError("Unrecognised section")
    candidates=[(score,r) for score,r in _rank(query,index,entries.values(),docs)
                if not section or r["chapter"]==section]
    distribution=Counter(r["group"] for _,r in candidates)
    hits=[(score,r) for score,r in candidates if not group or group==r["group"]]
    hits.sort(key=lambda hit:(-hit[0],hit[1]["page"],hit[1]["id"]))
    return dict(snapshot=EDITION,pdf=basel.PINNED,pages=1430,sections=dict(sorted(sections.items())),
                signs=sum(r.get("signs",0) for r in entries.values()),
                graphics=sum(r["origin"]=="image" for r in entries.values()),
                records=len(entries),expressions=sum(len(r["expressions"]) for r in entries.values()),
                groups={k:distribution[k] for k in GROUPS},offset=offset,total=len(hits),
                items=[_short(r) for _,r in hits[offset:offset+limit]],
                cases=[dict(id=d["id"],title=d["title"],key=d["sources"][0]) for d in demos])


def requested(question):
    return bool(EXPLICIT.search(question) and (REFERENCE.search(question) or KEY.search(question)
                or re.search(r"\b(?:BIS|BCBS|Basel|Базел\w*)\b",question,re.I)))


def lookup(question,examples=None):
    """Only public reviewed labels are searched. A worked example cannot become an answer."""
    if len(question)>240:
        return []
    try:
        hits=search(question,limit=12)["items"]
    except (ValueError,OSError):
        return []
    facts=[]
    seen=set()
    for header in hits:
        if header["kind"]=="diagram":
            continue
        r=detail(header["id"])
        prefix="Требуется сверка двух источников. " if r["review"] else ""
        math=" · ".join(t["text"] for t in r["expressions"])
        summary=prefix+r["ru"]+" · "+math
        base=dict(project="Формулы Basel",title="Basel · "+r["reference"],reference=r["reference"],
                  clause=f'{r["reference"]} · с. {r["page"]}',source="basel_math",effective=r["effective"],
                  url=r["url"],sha256=basel.PINNED,page=r["page"],end_page=r["last"],local_pdf=r["local_pdf"],
                  retrieval_format="markdown",card_sha256=sha256(basel_book.card(r).encode()).hexdigest(),
                  framework="basel",automatic=False,formula_id=r["id"])
        if r["kind"]=="illustration":
            if examples is not None and len(examples)<3:
                examples.append(dict(base,kind="illustration",summary=summary))
            continue
        if len(facts)<5:
            facts.append(dict(base,kind="publication",summary=summary))
        if examples is not None:
            for demo in r["cases"]:
                if demo["id"] not in seen and len(examples)<3:
                    examples.append(dict(base,kind="illustration",summary=demo["title"]+". "+demo["conclusion"]))
                    seen.add(demo["id"])
    return facts
