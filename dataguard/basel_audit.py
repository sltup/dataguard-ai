"""Rebind reviewed Basel notation to the January PDF and corresponding BIS HTML.

Comparison is offline. A different image, another table row, or an unexplained text
edit is a failed audit. A shift in the physical page does not change the calculation.
"""
from collections import Counter
import json
from pathlib import Path
import tempfile

from . import basel_edition as edition, basel_evidence as evidence, basel_text_math as prose
from . import source_markdown

MOVED = {"DIS75-B00057":"DIS75-B00060","DIS75-B00058":"DIS75-B00061"}
REVISIONS = {
    "DIS51-B00039":"2ae8a5e1ecd8b3afea89de3e41a88be8e9ea5b9d0af485ded300ef38b96007e8",
    "DIS51-B00057":"4980f4f9e01ba0feb546911218732c4ee1e95823eb6a8adfeddbe8d8b6bb11f1",
    "OPE25-B00022":"a07ce6311026845442bfcf61ad400ab065ca14dac09ca7f9c8dfe9aab3f5c9b6",
}


def figures(folder, chapters):
    placed=evidence._placements(edition.verified_pdf(folder/"basel-framework.pdf"),
                                {k:(v["page"],v["effective"]) for k,v in chapters.items()})
    current={}
    sizes=evidence.verified_dimensions(evidence.SIZE_FILE.read_bytes())
    for key in chapters:
        html=(folder/(key+".html")).read_text("utf-8")
        for r in evidence.align(key,evidence.assets(key,html),placed.get(key,[]),sizes):
            current[r["id"]]=r
    shipped=evidence.shipped()["assets"]
    if len(current)!=len(shipped):
        raise ValueError("Incomplete illustration audit")
    for previous in shipped:
        row=current[previous["id"]]
        if any(previous[f]!=row.get(f) for f in previous if f!="page"):
            raise ValueError("Changed illustration "+row["id"])
        yield dict(id=row["id"],ref=row["reference"],page=row["page"],last=row["page"],
                   digest=row["image_sha256"],status="same_image" if previous["page"]==row["page"] else "page_moved")


def current_blocks(folder, pages, body):
    spans={ref:(start,last) for ref,start,last,_,_ in body}
    ordered=sorted((m["page"],key) for key,m in edition.chapters().items())
    for i,(start,key) in enumerate(ordered):
        after=ordered[i+1][0] if i+1<len(ordered) else len(pages)+1
        chapter=prose.blocks(key,(folder/(key+".html")).read_text("utf-8"))
        prose.align(chapter,pages[start-1:after-1],spans)
        yield from chapter


def text_matches(records,blocks):
    matched=set()
    for previous in records:
        name=previous["id"].partition(".")[0]
        row=blocks[MOVED.get(name,name)]
        expected=REVISIONS.get(name,previous["source_sha256"])
        if (row["digest"]!=expected or row["reference"]!=previous["reference"]
                or row["anchor"]!=previous["anchor"] or row["match"] in ("chapter","paragraph")):
            raise ValueError("Unrecognised January definition "+name)
        matched.add(row["key"])
        status="changed" if name in REVISIONS else "row_moved" if name in MOVED else "same_text"
        yield dict(id=previous["id"],ref=row["reference"],page=row["page"],last=row["last"],
                   digest=row["digest"],key=row["key"],status=status)
    if {r["key"] for r in blocks.values() if r["equals"]}-matched:
        raise ValueError("Unreviewed equality in January edition")


def verify(folder=edition.ROOT):
    folder=Path(folder)
    edition.verify_web(folder)
    raw=edition.source_pages(folder)
    body=edition.passages(raw)
    pages=list(source_markdown.read_pages(source_markdown.markdown(edition.PDF,raw)))
    blocks={r["key"]:r for r in current_blocks(folder,pages,body)}
    evidence_rows=list(figures(folder,edition.chapters()))+list(text_matches(prose.shipped(),blocks))
    signs=sum(len(r["equals"]) for r in blocks.values())
    if len(blocks)!=13450 or signs!=315 or len({r["id"] for r in evidence_rows})!=866:
        raise ValueError("Incomplete equation audit")
    return dict(edition=edition.EDITION,digest=edition.PDF,blocks=len(blocks),equality_signs=signs,
                results=dict(Counter(r["status"] for r in evidence_rows)),evidence=evidence_rows)


def build(folder=edition.ROOT):
    data=verify(folder)
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        output=Path(temp)/"equation-audit.json"
        output.write_text(json.dumps(data,sort_keys=True,indent=2),encoding="utf-8")
        output.replace(Path(folder)/output.name)
    return {k:v for k,v in data.items() if k!="evidence"}


if __name__=="__main__":
    print(json.dumps(build(),sort_keys=True))
