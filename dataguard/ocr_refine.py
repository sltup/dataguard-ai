"""Re-read low-confidence public scans locally. Only completed, verified layers are searchable."""
import argparse
from contextlib import closing
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3

from .public_ocr import Tesseract, atomic, blank, recover, sha
from .source_markdown import markdown, quality, read_pages


def rotation(info):
    if not isinstance(info,dict):
        return 0
    direction=info.get("orient_deg")
    score=info.get("orient_conf")
    if (type(direction) is int and direction in (90,180,270)
            and type(score) in (float,int) and math.isfinite(score) and score>=6):
        return (-direction)%360
    return 0


class Reader(Tesseract):
    def __init__(self, models):
        model=models/"osd.traineddata"
        if (not model.is_file() or model.is_symlink() or model.stat().st_size!=10562727
                or sha(model)!="9cf5d576fcc47564f11265841e5ca839001e7e6f38ff7f7aacf46d15a96b00ff"):
            raise ValueError("Unknown orientation model")
        super().__init__(models)
        import tesserocr as t
        self.osd=t.PyTessBaseAPI(path=str(models),lang="osd",psm=t.PSM.OSD_ONLY,oem=t.OEM.TESSERACT_ONLY)

    def close(self):
        self.osd.End()
        super().close()

    def __call__(self,pdf,number):
        import pypdfium2 as pdfium
        if pdf!=self.path:
            if self.document is not None:
                self.document.close()
            self.path=None
            self.document=pdfium.PdfDocument(pdf)
            self.path=pdf
        with closing(self.document[number-1]) as page:
            edge=max(page.get_size())
            if not 0<edge<=50000:
                raise ValueError("Invalid page size")
            with closing(page.render(scale=1760/edge,grayscale=True)) as bitmap:
                image=bitmap.to_pil()
                if blank(image):
                    return "",0,0
                self.osd.SetImage(image)
                turn=rotation(self.osd.DetectOrientationScript())
            with closing(page.render(scale=(1760 if turn else 2150)/edge,rotation=turn,grayscale=True)) as bitmap:
                self.api.SetImage(bitmap.to_pil())
                text=self.api.GetUTF8Text()
                return text,max(0,int(self.api.MeanTextConf())),turn


def weak(text,score):
    return score<65 or quality(text)!="text"


def improved(old,new,before,after,turn):
    return (type(after) is int and max(before+8,65)<=after<=100 and turn in (0,90,180,270)
            and quality(new)=="text" and sum(c.isalnum() for c in new)>=max(5,min(64,len(old)//8)))


def preferred(folder,digest,source,scores):
    """Prove the page map, unchanged text and confidence gains before using a second reading."""
    manifest=folder/(digest+".json")
    if not manifest.is_file():
        return source,scores
    meta=json.loads(manifest.read_text())
    path=folder/(digest+".md")
    if (meta["status"]!="review_only" or meta["digest"]!=digest or not path.is_file()
            or meta["base_hash"]!=hashlib.sha256(source.encode()).hexdigest() or meta["ocr_hash"]!=sha(path)):
        raise ValueError("Invalid second reading")
    text=path.read_text()
    old=dict(read_pages(source))
    new=dict(read_pages(text))
    valid={str(n) for n,body in old.items() if str(n) in scores and weak(body,scores[str(n)])}
    if (not text.startswith("# SHA-256 "+digest+"\n") or old.keys()!=new.keys()
            or meta["checked"]!=len(valid) or not meta["changes"].keys()<=valid):
        raise ValueError("Invalid second page map")
    updated=scores.copy()
    for n,body in old.items():
        key=str(n)
        if key in meta["changes"]:
            item=meta["changes"][key]
            if item["before"]!=scores[key] or not improved(body,new[n],scores[key],item["after"],item["rotation"]):
                raise ValueError("Invalid score change")
            updated[key]=item["after"]
        elif body!=new[n]:
            raise ValueError("Untracked text replacement")
    return text,updated


def refine(pdf,md,md_hash,base,folder,reader):
    digest=sha(pdf)
    manifest=folder/(digest+".json")
    if not (base/(digest+".json")).is_file():
        raise ValueError("Missing original recognition")
    def incomplete(*_):
        raise ValueError("Unfinished first pass")
    first=recover(pdf,md,md_hash,base,incomplete)
    source=(base/(digest+".md")).read_text()
    pages=dict(read_pages(source))
    scores=first["scores"]
    expected={str(n) for n,body in read_pages(md.read_text()) if quality(body)!="text"}
    if (first["status"]!="review_only" or first["remaining"] or first["attempted"]!=len(scores)
            or expected!=scores.keys() or any(type(v) is not int or not 0<=v<=100 for v in scores.values())
            or not source.startswith("# SHA-256 "+digest+"\n")
            or any(body.strip() for n,body in pages.items() if str(n) not in expected)):
        raise ValueError("Invalid primary reading")
    if manifest.exists():
        preferred(folder,digest,source,scores)
        return json.loads(manifest.read_text())
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    changes={}
    checked=0
    with closing(sqlite3.connect(folder/(digest+".sqlite3"))) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS progress(
            base TEXT, page INTEGER, body TEXT, confidence INTEGER, rotation INTEGER,
            PRIMARY KEY(base,page))""")
        for n,old in pages.items():
            key=str(n)
            if key not in scores or not weak(old,scores[key]):
                continue
            checked+=1
            params=(first["ocr_hash"],n)
            row=db.execute("SELECT body,confidence,rotation FROM progress WHERE base=? AND page=?",params).fetchone()
            text,score,turn=row or reader(pdf,n)
            if (not isinstance(text,str) or len(text)>131072 or type(score) is not int or not 0<=score<=100
                    or type(turn) is not int or turn not in (0,90,180,270)):
                raise ValueError("Invalid second recognition result")
            if not row:
                with db:
                    db.execute("INSERT INTO progress VALUES(?,?,?,?,?)",(*params,text,score,turn))
            if improved(old,text,scores[key],score,turn):
                pages[n]=text
                changes[key]=dict(rotation=turn,before=scores[key],after=score)
    output=markdown(digest,pages.values()).encode() if changes else source.encode()
    meta=dict(digest=digest,base_hash=first["ocr_hash"],checked=checked,status="review_only",
              ocr_hash=hashlib.sha256(output).hexdigest(),changes=changes)
    atomic(folder/(digest+".md"),output)
    atomic(manifest,json.dumps(meta,sort_keys=True).encode())
    preferred(folder,digest,source,scores)
    return meta


def jobs(root,source):
    if source=="cbr":
        from .cbr_recovery import queue
        base=root/"knowledge/recovery/markdown"
        for job in queue(root):
            if (base/(job.digest+".json")).is_file():
                yield job.pdf,job.original,job.md_hash,base,base.parent/"refined"
    else:
        folder=root/"minfin"
        for pdf in sorted((folder/"inbox").glob("*.pdf")):
            digest=sha(pdf)
            md=folder/"markdown"/(digest+".md")
            if (folder/"ocr"/(digest+".json")).is_file():
                yield pdf,md,sha(md),folder/"ocr",folder/"refined"


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source",choices=["minfin","cbr"],required=True)
    args=parser.parse_args()
    root=Path("var")
    os.environ["OMP_THREAD_LIMIT"]="1"
    checked=changed=0
    with closing(Reader(root/"minfin/models")) as reader:
        for i,job in enumerate(jobs(root,args.source),1):
            meta=refine(*job,reader)
            checked+=meta["checked"]
            changed+=len(meta["changes"])
            print("Progress",i,checked,changed,flush=True)


if __name__=="__main__":
    main()
