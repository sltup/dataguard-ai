"""Local Markdown boundary. Source text stays in indented code blocks, never instructions."""
import gzip
import hashlib
import json
import os
import re
from contextlib import closing
from io import BytesIO
import tempfile
from pathlib import Path


def pdf_markdown(data):
    """Use only the PDF converter, with one physical page per stream (including blanks)."""
    from markitdown import StreamInfo
    from markitdown.converters import PdfConverter
    import pypdfium2 as pdfium
    if not data.startswith(b"%PDF-") or len(data)>32*1024**2:
        raise ValueError("Invalid PDF")
    converter = PdfConverter()
    info = StreamInfo(extension=".pdf",mimetype="application/pdf")
    pages = []
    size = 0
    with closing(pdfium.PdfDocument(data)) as original:
        if not 0 < len(original) <= 2000:
            raise ValueError("Page limit")
        for index in range(len(original)):
            stream = BytesIO()
            with closing(pdfium.PdfDocument.new()) as single:
                single.import_pages(original, pages=[index])
                single.save(stream)
            stream.seek(0)
            text = converter.convert(stream, info).markdown
            size += len(text)
            if size > 16*1024**2:
                raise ValueError("Text limit")
            pages.append(text)
    return markdown(hashlib.sha256(data).hexdigest(), pages)


def markdown(digest, pages):
    from markitdown import StreamInfo
    from markitdown.converters import PlainTextConverter
    converter = PlainTextConverter()
    info = StreamInfo(mimetype="text/plain", charset="utf-8")
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Invalid source version")
    parts = ["# SHA-256 " + digest]
    for n, body in enumerate(pages, 1):
        body = converter.convert(BytesIO(body.encode()), info).markdown
        block = "\n".join("    " + line for line in body.split("\n"))
        parts.append(f"## Страница {n}\n\n" + block)
    return "\n\n".join(parts) + "\n"


def read_pages(doc):
    for n, section in enumerate(doc.removesuffix("\n").split("\n\n## Страница ")[1:], 1):
        number, raw = section.split("\n\n", 1)
        if str(n) != number or not all(line.startswith("    ") for line in raw.split("\n")):
            raise ValueError("Invalid Markdown page")
        yield n, "\n".join(line[4:] for line in raw.split("\n"))


def from_pdf_text(data, pages):
    # For private uploads the intermediate Markdown never touches persistent storage.
    doc = markdown(hashlib.sha256(data).hexdigest(), pages)
    return [body for _, body in read_pages(doc)]


def write_doc(digest, pages, folder):
    doc = markdown(digest, pages)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as out:
        out.write(doc.encode())
    os.replace(out.name, folder / (digest + ".md"))
    return doc


def convert(path, digest, folder, cache=None):
    if path.stat().st_size > 256 * 1024**2:
        raise ValueError("Oversized source")
    data = path.read_bytes()
    if not data.startswith(b"%PDF-") or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Unexpected source")
    if cache and cache.is_file():
        with gzip.open(cache, "rb") as stream:
            raw = stream.read(32 * 1024**2 + 1)
        if len(raw) > 32 * 1024**2:
            raise ValueError("Oversized text")
        pages = json.loads(raw)
    else:
        pages = [body for _,body in read_pages(pdf_markdown(data))]
    if not isinstance(pages, list) or not pages or not all(isinstance(p,str) for p in pages):
        raise ValueError("Invalid page cache")
    return write_doc(digest, pages, folder)


TRIGGER = re.compile(r"\b(?:не (?:менее|более|ниже|выше|допускается|может превышать)|"
                     r"долж(?:ен|на|но|ны)|обязан\w*|запрещ\w*|минимальн\w*|максимальн\w*|"
                     r"не позднее|не вправе|подлеж\w*|shall|must|required|at least|may not|"
                     r"cannot exceed|no more than|minimum|maximum)\b|[≥≤]", re.I)
EXAMPLE = re.compile(r"\b(?:пример\w*|например|образец|иллюстрац\w*|examples?|illustrative|for instance)\b", re.I)


def quality(body, english=False):
    if not body.strip():
        return "empty"
    if not english:
        letters = sum(ch.isalpha() for ch in body)
        if letters and len(re.findall("[а-яё]", body, re.I)) < .75 * letters:
            return "review"
    return "text"


def candidates(doc, english=False):
    for page, body in read_pages(doc):
        if quality(body, english) != "text" or EXAMPLE.match(body.lstrip()):
            continue
        for line in re.split(r"(?<=[.!?])\s+(?=[А-ЯA-Z0-9])|\n\s*\n",body):
            text = " ".join(line.split())
            if not text or EXAMPLE.search(text):
                continue
            match = TRIGGER.search(text)
            if match:
                start = max(0, match.start()-150)
                yield dict(page=page, text=text[start:start+560], status="candidate")
