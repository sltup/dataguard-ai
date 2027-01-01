"""Reconcile every illustration in the local BIS snapshot with its numbered paragraph.

Offline build only. A matching count never excuses substituting a later web edition.
Source Markdown is checked before opening any PDF objects. SVG files are not executed.
"""

from collections import defaultdict
from contextlib import closing
from datetime import date
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import struct
import tempfile
import time

from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException
from lxml import html
from xml.etree.ElementTree import ParseError

from . import basel, source_markdown

ROOT = Path("var/knowledge/basel-math")
MARKDOWN = ROOT.parent/"markdown"
CHAPTERS = Path("var/regulations/2026-12-19/bis")
ASSETS = ROOT/"images"
DIMENSIONS = ROOT/"bis-dimensions.json"
SIZE_FILE = basel.SNAPSHOT.with_name("image-sizes.json")
MAP = basel.SNAPSHOT.with_name("formula-map.json")
MAP_PIN = "216490fa361f7189412d46d4439363187aeced0bac72d4b2a4da56cdcbce77f1"
SIZE_PIN = "7ce5413176f55b97497462376ba0bf49c0cee9cd8a6582c068b2c9fff1fcee80"
CHAPTER_PIN = "689c7064b51d380ca02b4a26d4c05d488c25c89c71da527b2296e0580a10ccaf"
HOME_PIN = "4a949912c470890dce6e5af485a13b179584a2de5f09eb20a9fad1a16b381359"
WEB_PREFIX = "/sites/default/files/committees/bcbs/basel-framework-images/"
# The same typeset expression may be reused across two versions of a chapter.
REUSED = {"CRE32":{"CRE22_20190101_7.svg"},
          "CRE44":{f"CRE43_20190101_{i}.svg" for i in range(1,11)}}
ASSET_NAME = re.compile(r"[A-Z]{3}[0-9]{2}_[0-9]{8}_[0-9]{1,3}[a-z]?\.(?:svg|png)")


def checked_map(raw):
    if sha256(raw).hexdigest()!=MAP_PIN:
        raise ValueError("Unrecognised BIS illustration index")
    data=json.loads(raw)
    if data["pdf"]!=basel.PINNED:
        raise ValueError("Mismatched PDF edition")
    return data


def shipped():
    return checked_map(MAP.read_bytes())


def headings(pages):
    sections = {}
    for number, body in pages:
        match = re.match(r"^([A-Z]{3}[0-9]{2})\s", body)
        stamp = re.search(r"Version effective as of\s+([0-9]{1,2})\s+([A-Za-z]+)\s+([0-9]{4})", body)
        if match and stamp:
            code = match[1]
            if code in sections:
                raise ValueError(f"Duplicate chapter {code}")
            day = date(int(stamp[3]),basel.MONTHS.index(stamp[2])+1,int(stamp[1]))
            sections[code] = (number, day.isoformat())
    return sections


def read_markdown(folder=MARKDOWN):
    path = folder / (basel.PINNED+".md")
    if not path.is_file() or path.stat().st_size > 16*1024**2:
        raise ValueError("Missing or oversized Markdown")
    return checked_markdown(path.read_text("utf-8"))


def checked_markdown(content):
    if (not content.startswith("# SHA-256 "+basel.PINNED+"\n") or
            sha256(content.encode()).hexdigest()!=shipped()["markdown"]):
        raise ValueError("No matching Markdown provenance")
    pages = list(source_markdown.read_pages(content))
    if len(pages)!=1430 or any(not text.strip() for _,text in pages):
        raise ValueError("Missing or blank Markdown page")
    return pages, sha256(content.encode()).hexdigest()


def chapter_docs(folder=CHAPTERS):
    home = (folder/"index.html").read_bytes()
    if sha256(home).hexdigest()!=HOME_PIN:
        raise ValueError("Unrecognised BIS contents edition")
    links = basel.chapter_links(home.decode("utf-8"))
    docs, stamps = {}, []
    for chapter in sorted(links):
        path = folder / (chapter+".html")
        if path.stat().st_size > 8*1024**2:
            raise ValueError("Oversized chapter")
        raw = path.read_bytes()
        stamps.append(chapter+":"+sha256(raw).hexdigest()+"\n")
        docs[chapter] = raw.decode("utf-8")
    if len(links)!=124 or sha256("".join(stamps).encode()).hexdigest()!=CHAPTER_PIN:
        raise ValueError("Unrecognised BIS chapter set")
    return links, docs


def assets(chapter, text):
    document = html.fromstring(text,parser=html.HTMLParser(no_network=True))
    result = []
    for img in document.iter("img"):
        src = img.get("src","")
        if "basel-framework-images" not in src and "bcbsformula" not in img.get("class",""):
            continue
        name = src.removeprefix(WEB_PREFIX)
        if (not src.startswith(WEB_PREFIX) or not ASSET_NAME.fullmatch(name)
                or name[:5]!=chapter and name not in REUSED.get(chapter,())):
            raise ValueError(f"Unexpected BIS illustration name in {chapter}")
        parents = list(img.iterancestors())
        refs = [node.get("id","") for node in parents if "framework-paragraph" in node.get("class","").split()]
        disclosure = chapter=="DIS85" and refs==["TABLE.2"]
        if not disclosure and (len(refs)!=1 or not re.fullmatch(chapter[3:]+r"\.[0-9]+",refs[0])):
            raise ValueError(f"Unattributed BIS illustration in {chapter}")
        def size(key):
            value = img.get(key,"")
            if not value:
                return None
            if not re.fullmatch("[0-9]{1,5}",value) or not int(value):
                raise ValueError(f"Unknown dimensions at {name}")
            return int(value)
        result.append(dict(file=name, reference="DIS85.TABLE.2" if disclosure else chapter[:3]+refs[0],
                           table=disclosure or any(p.tag=="table" for p in parents),
                           tagged="bcbsformula" in img.get("class",""), width=size("width"),height=size("height")))
    return result


def _metadata(item, number, ordinal):
    width, height = item.get_px_size()
    if not (0 < width*height <= 20_000_000):
        raise ValueError(f"Invalid image dimensions at {number}")
    return dict(page=number, image=ordinal, width=width, height=height,
                bounds=[round(c,2) for c in item.get_bounds()],
                image_sha256=sha256(bytes(item.get_data())).hexdigest())


def source_size(client, name):
    """Read only intrinsic dimensions and a checksum. No URLs, scripts or includes from the SVG."""
    if not ASSET_NAME.fullmatch(name):
        raise ValueError("Invalid asset")
    client.cookies.clear()
    url = "https://www.bis.org"+WEB_PREFIX+name
    with client.stream("GET",url,follow_redirects=False,headers={"Accept-Encoding":"identity"}) as response:
        mime = "image/png" if name.endswith(".png") else "image/svg+xml"
        if response.status_code!=200 or response.headers.get("content-type","").split(";")[0]!=mime:
            raise ValueError("Unexpected response from BIS")
        payload = bytearray()
        for chunk in response.iter_bytes(chunk_size=65536):
            payload.extend(chunk)
            if len(payload)>2*1024**2:
                raise ValueError("Oversized image")
    if mime=="image/svg+xml":
        try:
            root = fromstring(bytes(payload),forbid_dtd=True)
            if root.tag!="{http://www.w3.org/2000/svg}svg":
                raise ValueError
            x,y,width,height = (float(k) for k in root.get("viewBox","").replace(","," ").split())
        except (ParseError,ValueError,DefusedXmlException):
            raise ValueError("Unknown format") from None
    else:
        if len(payload)<24 or payload[:16]!=b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR":
            raise ValueError("Unknown PNG")
        width,height = struct.unpack(">II",payload[16:24])
    if not (0 < width < 10000 and 0 < height < 10000):
        raise ValueError("Impossible dimensions")
    return [width,height,sha256(payload).hexdigest()]


def verify_dimensions():
    """Explicit one-off online cross-check of the pinned public BIS asset list. Never runs at startup."""
    import httpx
    pages,_ = read_markdown()
    _,docs = chapter_docs()
    images = pdf_images(headings(pages))
    cache = json.loads(DIMENSIONS.read_text()) if DIMENSIONS.exists() else {}
    pending = set()
    for code,text in docs.items():
        for web,placed in zip(assets(code,text),images[code],strict=True):
            if not comparable(web,placed):
                pending.add(web["file"])
    DIMENSIONS.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    with httpx.Client(timeout=18,verify=True,trust_env=False,follow_redirects=False) as client:
        for name in sorted(pending-set(cache)):
            cache[name]=source_size(client,name)
            with tempfile.NamedTemporaryFile(dir=DIMENSIONS.parent,delete=False) as tmp:
                tmp.write(json.dumps(cache,sort_keys=True,indent=2).encode())
            os.replace(tmp.name,DIMENSIONS)
            if len(cache)%10==0:
                print("Verified",len(cache),flush=True)
            time.sleep(.65)
    print("BIS intrinsic dimensions",len(cache))


def comparable(a,b):
    if not a["width"] or not a["height"]:
        return False
    ratio = b["width"]*a["height"]/(b["height"]*a["width"])
    return .8 <= ratio <= 1.25


def verified_dimensions(raw):
    if sha256(raw).hexdigest()!=SIZE_PIN:
        raise ValueError("The BIS image dimensions need review")
    return json.loads(raw)


def pdf_images(titles, export=None):
    return _placements(basel.snapshot_bytes(), titles, export)


def _placements(verified_pdf, titles, export=None):
    """Traverse placed objects, including images reused within a page. Shared resources are not placements."""
    import pypdfium2 as p
    start = {page:chapter for chapter,(page,_) in titles.items()}
    mapping = defaultdict(list)
    current = None
    with closing(p.PdfDocument(verified_pdf)) as pdf:
        if len(pdf)!=1430:
            raise ValueError("Unexpected physical page count")
        for number in range(1,len(pdf)+1):
            current = start.get(number,current)
            with closing(pdf[number-1]) as page:
                for ordinal,item in enumerate(page.get_objects(filter=[p.raw.FPDF_PAGEOBJ_IMAGE]),1):
                    if current is None:
                        raise ValueError("Unattributed illustration before first chapter")
                    meta = _metadata(item,number,ordinal)
                    mapping[current].append(meta)
                    if export:
                        export(item,meta,current,len(mapping[current]))
    return mapping


def align(chapter, web, pdf, sizes=None):
    if len(web)!=len(pdf):
        raise ValueError(f"Illustration count mismatch in {chapter}")
    items = []
    for n,(a,b) in enumerate(zip(web,pdf,strict=True),1):
        if a["reference"][:5]!=chapter:
            raise ValueError("Inconsistent chapter")
        row=dict(a,**b,id=f"{chapter}-{n:03}")
        if not comparable(a,b):
            original = (sizes or {}).get(a["file"])
            if not original or not comparable(dict(width=original[0],height=original[1]),b):
                raise ValueError(f"Unverified shape at {chapter}/{n}")
            row["source_sha256"] = original[2]
        items.append(row)
    return items


def inventory(markdown=MARKDOWN, folder=CHAPTERS):
    pages, digest = read_markdown(markdown)
    titles = headings(pages)
    links, docs = chapter_docs(folder)
    if titles.keys()!=links.keys() or any(day!=links[c][1] for c,(_,day) in titles.items()):
        raise ValueError("Different chapter or effective date in the two editions")
    placed = pdf_images(titles)
    sizes = verified_dimensions(SIZE_FILE.read_bytes())
    sources, rows = {}, []
    count = 0
    for code,(start,day) in titles.items():
        paragraphs = basel.web_passages(code,docs[code])
        refs = {r for r,_ in paragraphs}
        sources[code] = dict(start_page=start, effective=day, url=links[code][0], paragraphs=len(refs),
                             html_sha256=sha256(docs[code].encode()).hexdigest())
        count += len(refs)
        for row in align(code,assets(code,docs[code]),placed.get(code,[]),sizes):
            if row["reference"] not in refs and row["reference"]!="DIS85.TABLE.2":
                raise ValueError("Unknown illustration reference")
            rows.append(row)
    if count!=3460 or len(rows)!=495:
        raise ValueError("Incomplete source inventory")
    return dict(pdf=basel.PINNED,markdown=digest,pages=len(pages),chapters=sources,assets=rows)


def extract_images(data):
    """Write local copies of the original embedded bitmaps for visual review only."""
    pages, digest = read_markdown()
    if digest!=data["markdown"] or data["pdf"]!=basel.PINNED or len(data["assets"])!=495:
        raise ValueError("Different evidence version")
    ASSETS.mkdir(parents=True,exist_ok=True,mode=0o700)
    by_id = {a["id"]:a for a in data["assets"]}
    def save(item, meta, chapter, ordinal):
        key = f"{chapter}-{ordinal:03}"
        row = by_id.get(key,{})
        if any(row.get(k)!=v for k,v in meta.items()):
            raise ValueError("Unverified bitmap")
        bitmap = item.get_bitmap()
        with bitmap.to_pil() as image:
            image.save(ASSETS/(key+".png"))
    pdf_images(headings(pages),save)


if __name__=="__main__":
    import sys
    if sys.argv[1:]==["--verify-image-sizes"]:
        verify_dimensions()
        raise SystemExit
    data = inventory()
    if data!=shipped():
        raise ValueError("Local illustration map differs from the reviewed snapshot")
    extract_images(data)
    (ROOT/"evidence.json").write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n","utf-8")
    print("Physical pages",data["pages"],"chapters",len(data["chapters"]),"illustrations",len(data["assets"]))
