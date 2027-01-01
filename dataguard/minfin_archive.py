"""Import only named public Ministry attachments. Standalone operator command.

The offline inbox is local to the public corpus, never a customer's project.
A complete run replaces the search index. No attachment can become a rule.
"""
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from urllib.parse import urljoin

from . import public_office, regulatory_corpus
from .public_ocr import atomic, sha
from .publications import MINFIN, convert_public, get, public_file
from .minfin_subjects import LABELS
from .source_markdown import markdown, quality, read_pages

SITE="https://minfin.gov.ru"
CARD=SITE+"/ru/document?id_4="


class Files(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls={}

    def handle_starttag(self,tag,attrs):
        if tag!="a":
            return
        path=dict(attrs).get("href") or ""
        if (".." in path or "\\" in path or path.startswith("//") or
                any(ord(c)<33 for c in path) or not path.startswith(("/",SITE+"/"))):
            return
        url=urljoin(SITE,path)
        if public_file(url):
            self.urls[url]=None
        elif url.startswith(SITE+"/common/") and re.search(r"\.(?:7z|rar|xls|xlsm|docm|rtf|ods|odt)$",url,re.I):
            raise ValueError("A published attachment requires manual conversion")
        if len(self.urls)>64:
            raise ValueError("Too many attachments")


def attachments(html):
    parser=Files()
    parser.feed(html)
    parser.close()
    return list(parser.urls)


def expand(key):
    if key.startswith("legacy/"):
        url=SITE+"/common/img/uploaded/library/"+key[7:]
    elif key.count("/")==2:
        month,filename=key.rsplit("/",1)
        url=SITE+"/common/upload/library/"+month+"/main/"+filename
    else:
        raise ValueError("Unknown source")
    if not public_file(url):
        raise ValueError("Untrusted attachment")
    return url


def storage_key(url):
    """Keep distinct publications when the ministry reuses a filename across months."""
    if not public_file(url):
        raise ValueError("Untrusted attachment")
    location=url.removeprefix(SITE+"/common/")
    if location.startswith("upload/library/"):
        key=location.removeprefix("upload/library/").replace("/main/","/")
    else:
        key="legacy/"+location.removeprefix("img/uploaded/library/")
    if expand(key)!=url:
        raise ValueError("Noncanonical attachment")
    return key


def stored_path(folder,url):
    """A URL-specific directory for new files, with no change to the original inbox."""
    storage_key(url)
    objects=folder/"objects"
    parent=objects/hashlib.sha256(url.encode()).hexdigest()
    path=parent/url.rsplit("/",1)[1]
    if objects.is_symlink() or parent.is_symlink() or path.is_symlink():
        raise ValueError("Unsafe object location")
    return path


def inventory(folder):
    inbox=folder/"inbox"
    listing=folder/"links.txt"
    if (inbox.is_symlink() or listing.is_symlink() or not listing.is_file()
            or listing.stat().st_size>8*1024**2):
        raise ValueError("Missing or unsafe inventory")
    names={}
    for line in listing.read_text(encoding="utf-8").splitlines():
        bits=line.split()
        if not bits:
            continue
        if len(bits)<2 or not re.fullmatch("[0-9]{1,12}",bits[0]):
            raise ValueError("Invalid card identifier")
        for key in bits[1:]:
            url=expand(key)
            name=url.rsplit("/",1)[1]
            path=stored_path(folder,url)
            if not path.exists():
                path=inbox/name
                if names.setdefault(name.casefold(),url)!=url:
                    raise ValueError("Missing, ambiguous or unsafe attachment")
            if (path.is_symlink() or not path.is_file() or not 1<=path.stat().st_size<=32*1024**2):
                raise ValueError("Missing, ambiguous or unsafe attachment")
            yield CARD+bits[0],url,path


def digest_of(raw):
    return hashlib.sha256(raw).hexdigest()


def prepare(raw,suffix,digest,folder,expected=None):
    """The first pass always produces a checksum-bound, page-addressable Markdown source."""
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    file=folder/(digest+".md")
    if file.is_symlink():
        raise ValueError("Unsafe Markdown symlink")
    if file.is_file():
        if file.stat().st_size>64*1024**2 or (expected and sha(file)!=expected):
            raise ValueError("Public Markdown has changed")
        doc=file.read_text(encoding="utf-8")
    elif suffix==".pdf":
        if not raw.startswith(b"%PDF-"):
            raise ValueError("Invalid document")
        doc=convert_public(raw)
    else:
        doc=markdown(digest,public_office.sections(raw,suffix))
    if not doc.startswith("# SHA-256 "+digest+"\n"):
        raise ValueError("Wrong document version")
    pages=dict(read_pages(doc))
    if not pages or (expected and digest_of(doc.encode())!=expected):
        raise ValueError("Wrong public snapshot")
    if not file.exists():
        atomic(file,doc.encode())
    return doc,pages


def ocr(folder,digest,source,pages):
    output=folder/"ocr"
    meta=output/(digest+".json")
    if not meta.is_file():
        return None
    data=json.loads(meta.read_text())
    path=output/(digest+".md")
    if (data["source"]!=source or data["digest"]!=digest or data["ocr_hash"]!=sha(path)
            or data["status"]!="review_only" or data["remaining"] or data["pages"]!=len(pages)):
        raise ValueError("Wrong public OCR snapshot")
    weak={n for n,body in pages.items() if quality(body)!="text"}
    text=path.read_text()
    actual=dict(read_pages(text))
    if (set(data["scores"])!={str(k) for k in weak} or not text.startswith("# SHA-256 "+digest+"\n")
            or actual.keys()!=pages.keys() or any(body.strip() for k,body in actual.items() if k not in weak)):
        raise ValueError("Wrong OCR page map")
    from .ocr_refine import preferred
    text,_=preferred(folder/"refined",digest,text,data["scores"])
    return text if any(body.strip() for _,body in read_pages(text)) else None


def article_sources(folder,article,url,raw,record,known):
    parent=digest_of(raw)
    name=url.rsplit("/",1)[1]
    if not public_file(url) or not re.fullmatch(MINFIN,article):
        raise ValueError("Unknown ministry publication")
    for member,suffix,content in public_office.members(name,raw):
        digest=digest_of(content)
        store="numbered" if suffix==".docx" and b"word/numbering.xml" in content else "markdown"
        doc,pages=prepare(content,suffix,digest,folder/store,known.get((store,digest)))
        md=digest_of(doc.encode())
        locator="worksheet" if suffix==".xlsx" else "supplement"
        ref=article.split("=")[-1]
        title=" · ".join(filter(None,["Минфин № "+ref,LABELS.get(ref),member or name]))
        row=dict(article=article,url=url,member=member,parent=parent,digest=digest,markdown=md,
                 title=title,locator=locator,store=store,sections=len(pages),empty=sum(not b.strip() for b in pages.values()))
        record.append(row)
        yield "minfin",title,digest,doc,url,locator
        if suffix==".pdf":
            scanned=ocr(folder,digest,md,pages)
            if scanned:
                row["ocr"]=digest_of(scanned.encode())
                yield "minfin",title+" · OCR",digest,scanned,url,"ocr"


def stage_card(folder,article,html,transport):
    """Stage an entire publication, bounded independently of the size of each response."""
    links=attachments(html.decode("utf-8-sig"))
    if not links or len(links)>16:
        raise ValueError("Incomplete publication")
    records=[]
    size=0
    for link in links:
        raw=get(link,transport)
        size+=len(raw)
        if size>32*1024**2:
            raise ValueError("Oversized publication")
        for _source in article_sources(folder,article,link,raw,records,{}):
            if len(records)>128:
                raise ValueError("Too many parts")
    if not records:
        raise ValueError("Empty publication")
    raw=json.dumps(records,ensure_ascii=False,sort_keys=True).encode()
    digest=digest_of(raw)
    dest=folder/"cards"
    dest.mkdir(mode=0o700,parents=True,exist_ok=True)
    atomic(dest/(digest+".json"),raw)
    return digest


def saved_card(folder,article,digest):
    if not re.fullmatch("[a-f0-9]{64}",digest):
        raise ValueError("Invalid snapshot key")
    source=(folder/"cards"/(digest+".json")).read_bytes()
    if digest_of(source)!=digest:
        raise ValueError("Changed source manifest")
    for item in json.loads(source):
        if (item["article"]!=article or not public_file(item["url"])
                or not re.fullmatch("[a-f0-9]{64}",item["digest"])):
            raise ValueError("Unexpected source")
        store=item.get("store","markdown")
        if store not in ("numbered","markdown"):
            raise ValueError("Invalid archive store")
        path=folder/store/(item["digest"]+".md")
        if sha(path)!=item["markdown"]:
            raise ValueError("Changed Markdown")
        yield "minfin",item["title"],item["digest"],path.read_text(),item["url"],item["locator"]


def build(root=Path("var")):
    folder=root/"minfin"
    file=folder/"manifest.json"
    known={(r.get("store","markdown"),r["digest"]):r["markdown"]
           for r in json.loads(file.read_text())} if file.is_file() else {}
    records=[]
    sources=list(inventory(folder))
    def documents():
        for article,url,path in sources:
            yield from article_sources(folder,article,url,path.read_bytes(),records,known)
    stats=regulatory_corpus.build(root/"knowledge/minfin",documents())
    atomic(file,json.dumps(records,ensure_ascii=False,indent=2).encode())
    return dict(stats,articles=len({a for a,_,_ in sources}),files=len(sources),parts=len(records))


if __name__=="__main__":
    print(json.dumps(build(),sort_keys=True))
