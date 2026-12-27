"""Read bounded text excerpts. No Office automation, URLs, OCR or embedded objects."""

import io
import os
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import zipfile
from threading import BoundedSemaphore

from defusedxml.ElementTree import fromstring

MAX_FILE = 1024 * 1024
MAX_TEXT = 16000
SLOTS = BoundedSemaphore(2)
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def word(data):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        parts = archive.infolist()
        if (len(parts) > 128 or sum(p.file_size for p in parts) > 4_000_000
                or len({p.filename for p in parts}) != len(parts)
                or any(p.flag_bits & 1 or p.compress_type not in (0, 8)
                       or p.filename.lower().endswith((".bin", ".exe")) for p in parts)
                or archive.getinfo("word/document.xml").file_size > 512_000):
            raise ValueError
        root = fromstring(archive.read("word/document.xml"), forbid_dtd=True)
    body = root.find(W + "body")
    if body is None or any(e.tag not in (W + "p", W + "sectPr") for e in body):
        raise ValueError
    lines = []
    for p in body.findall(W + "p"):
        chunks = []
        for e in p.iter():
            if e.tag in {W + name for name in ("del", "ins", "moveFrom", "moveTo", "vanish", "drawing",
                                               "object", "pict", "instrText", "fldSimple", "fldChar", "sym", "noBreakHyphen",
                                               "softHyphen", "footnoteReference", "endnoteReference")}:
                raise ValueError
            if e.tag == W + "t":
                chunks.append(e.text or "")
            elif e.tag in (W + "tab", W + "br", W + "cr"):
                chunks.append(" ")
        lines.append("".join(chunks))
    return "\n".join(lines)


# Set limits in a fresh interpreter, avoiding preexec_fn in the threaded ASGI server.
PDF_CHILD = """
import os, resource, sys
resource.setrlimit(resource.RLIMIT_CPU, (4, 4))
resource.setrlimit(resource.RLIMIT_FSIZE, (131072, 131072))
if sys.platform.startswith("linux"):
    resource.setrlimit(resource.RLIMIT_AS, (512*1024**2, 512*1024**2))
os.execv(sys.argv[1], sys.argv[1:])
"""


def pdf(data):
    if not data.startswith(b"%PDF-"):
        raise ValueError
    binary = shutil.which("pdftotext")
    if not binary or os.name != "posix":
        raise RuntimeError("Для PDF нужен Poppler на Linux или macOS. Вставь текст документа.")
    with tempfile.TemporaryFile() as output:
        subprocess.run([sys.executable, "-I", "-S", "-c", PDF_CHILD, binary, "-q", "-l", "6",
                        "-enc", "UTF-8", "-", "-"], input=data, timeout=6, check=True, stdout=output,
                       stderr=subprocess.DEVNULL, env={"PATH": os.defpath})
        output.seek(0)
        pages = output.read(131072).decode().rstrip("\n").removesuffix("\f").split("\f")
    from .source_markdown import from_pdf_text
    pages = from_pdf_text(data, pages)
    if len(pages) > 5 or any(not page.strip() for page in pages):
        raise ValueError
    return "\n".join(pages)


def clean(text):
    if any(c not in "\r\n\t" and unicodedata.category(c).startswith("C") for c in text):
        raise ValueError("Удали скрытые символы и проверь формулировку.")
    return text.strip()


def extract(fmt, data):
    if not 0 < len(data) <= MAX_FILE or fmt not in ("txt", "docx", "pdf"):
        raise ValueError("Нужен TXT, DOCX или PDF до 1 МБ.")
    if not SLOTS.acquire(blocking=False):
        raise RuntimeError("Уже разбираются два документа. Повтори позже.")
    try:
        text = clean({"txt": lambda b: b.decode("utf-8-sig"), "docx": word, "pdf": pdf}[fmt](data))
        if not 0 < len(text) <= MAX_TEXT:
            raise ValueError
        return text
    except RuntimeError as error:
        if fmt == "pdf":
            raise
        raise ValueError("Сохрани требование как обычный текст.") from error
    except Exception as error:
        raise ValueError("Не удалось прочитать документ целиком. Вставь текст одного условия вручную.") from error
    finally:
        SLOTS.release()
