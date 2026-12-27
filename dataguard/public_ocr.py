"""Local, secondary text layer for unreliable pages in public Markdown snapshots.

An OCR output is searchable but is never evidence for activating a rule.
Original documents and the first-pass conversion are immutable.
"""
from contextlib import closing
from pathlib import Path
import hashlib
import json
import os
import tempfile

from .source_markdown import markdown, quality, read_pages


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def atomic(path, content):
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as out:
        out.write(content)
    os.replace(out.name,path)


def recover(pdf, source, md_hash, folder, reader, *, limit=None):
    if (limit is not None and (type(limit) is not int or limit<=0)
            or source.stat().st_size>64*1024**2 or pdf.stat().st_size>256*1024**2):
        raise ValueError("Invalid input bounds")
    raw=source.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=md_hash:
        raise ValueError("Markdown changed")
    digest=sha(pdf)
    if not raw.startswith(("# SHA-256 "+digest+"\n").encode()):
        raise ValueError("Different original")
    pages=list(read_pages(raw.decode()))
    if not pages or len(pages)>5000:
        raise ValueError("Missing or unsupported page map")
    weak=[n for n,body in pages if quality(body)!="text"]
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    file=folder/(digest+".md")
    stats=folder/(digest+".json")
    done={}
    text=[""] * len(pages)
    if stats.is_file() or file.is_file():
        if not stats.is_file() or not file.is_file():
            raise ValueError("Incomplete OCR snapshot")
        meta=json.loads(stats.read_text())
        if (meta["source"]!=md_hash or meta["digest"]!=digest or meta["pages"]!=len(pages)
                or meta["ocr_hash"]!=sha(file)):
            raise ValueError("Invalid OCR snapshot")
        done = {int(k):v for k,v in meta["scores"].items()}
        text = [body for _,body in read_pages(file.read_text())]
        if len(text)!=len(pages) or not set(done).issubset(weak):
            raise ValueError("OCR page map changed")
    batch=[n for n in weak if n not in done][:limit]
    for n in batch:
        body,score=reader(pdf,n)
        if not isinstance(body,str) or len(body)>131072 or not 0<=score<=100:
            raise ValueError("Invalid recognition result")
        text[n-1]=body
        done[n]=score
    if batch or not stats.exists():
        output=markdown(digest,text).encode()
        clean=sum(score>=65 and quality(text[n-1])=="text" for n,score in done.items())
        empty=sum(not text[n-1].strip() for n in done)
        meta=dict(digest=digest,source=md_hash,ocr_hash=hashlib.sha256(output).hexdigest(),
                  pages=len(pages),attempted=len(done),remaining=len(weak)-len(done),
                  readable=clean,review=len(done)-clean-empty,empty=empty,scores=done,
                  status="review_only")
        atomic(file,output)
        atomic(stats,json.dumps(meta,sort_keys=True).encode())
    return meta


def blank(image):
    """Only uniform white pages, never a page which merely lacks embedded text."""
    low, high = image.getextrema()
    return low >= 249 and high-low <= 2


def inspect_pages(pdf, empty):
    """Re-render only pages with no recognized text, preserving physical page numbers."""
    import pypdfium2 as pdfium
    uniform=set()
    with closing(pdfium.PdfDocument(pdf)) as document:
        for n in empty:
            with closing(document[n-1]) as page:
                edge=max(page.get_size())
                if not 0<edge<=50000:
                    raise ValueError("Invalid page size")
                with closing(page.render(scale=1760/edge,grayscale=True)) as bitmap:
                    if blank(bitmap.to_pil()):
                        uniform.add(n)
        return len(document),uniform


class Tesseract:
    """One local PDF at a time. Never use an embedded URL, external font or model service."""

    def __init__(self, models):
        model=models/"rus.traineddata"
        if (not model.is_file() or model.is_symlink() or model.stat().st_size!=3861738
                or sha(model)!="e16e5e036cce1d9ec2b00063cf8b54472625b9e14d893a169e2b0dedeb4df225"):
            raise ValueError("Unknown recognition model")
        import tesserocr
        self.api=tesserocr.PyTessBaseAPI(path=str(models),lang="rus")
        self.path=None
        self.document=None

    def close(self):
        if self.document is not None:
            self.document.close()
            self.document=None
        self.api.End()

    def __call__(self, pdf, number):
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
                    return "",0
                self.api.SetImage(image)
                text=self.api.GetUTF8Text()
                return text,max(0,int(self.api.MeanTextConf()))


def minfin(folder=Path("var/minfin")):
    with closing(Tesseract(folder/"models")) as reader:
        for pdf in sorted((folder/"inbox").glob("*.pdf")):
            digest=sha(pdf)
            orig=folder/"markdown"/(digest+".md")
            item=recover(pdf,orig,sha(orig),folder/"ocr",reader)
            print(digest[:10],item["attempted"],item["readable"],item["review"],item["empty"],flush=True)


if __name__=="__main__":
    minfin()
