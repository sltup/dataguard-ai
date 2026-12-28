"""Read the main story of historical CBR issue attachments. No Office, field execution or extraction."""
import hashlib
from io import BytesIO
import json
from pathlib import Path
import re
import sqlite3
import struct
from urllib.parse import urlsplit

from . import cbr,public_office,regulatory_corpus
from .public_ocr import atomic,sha
from .source_markdown import write_doc

LIMIT=32*1024**2
NDO_ARCHIVE="fa76711f15aa42bf07028a40b950a9d7f9fcc54cd4b3ff996e3daceffeeb6f9d"


def decode_story(word,table):
    """Bounded MS-DOC FIB and PlcPcd reader for known Cyrillic issues, not a generic Word importer."""
    if not 512<=len(word)<=LIMIT:
        raise ValueError("Invalid Word length")
    magic,version,flags=struct.unpack_from("<HH6xH",word)
    first,last=struct.unpack_from("<II",word,24)
    expected={101:0xa5dc,104:0xa5dc,193:0xa5ec}
    if (magic!=expected.get(version) or flags & 0x8100
            or not 512<=first<last<=len(word)):
        raise ValueError("Unsupported or encrypted issue")
    if version in (101,104):
        count=struct.unpack_from("<I",word,52)[0]
        if first!=768 or not 0<count<=last-first or last-first-count>3:
            raise ValueError("Unexpected legacy story size")
        return word[first:first+count].decode("cp1251")
    count=struct.unpack_from("<I",word,76)[0]
    offset,size=struct.unpack_from("<II",word,0x1a2)
    if (not table or not 0<count<=4_000_000 or len(table)>LIMIT or not 21<=size<=1024**2
            or offset+size>len(table) or table[offset]!=2 or (size-9)%12
            or struct.unpack_from("<I",table,offset+1)[0]!=size-5):
        raise ValueError("Invalid Word piece table")
    n=(size-9)//12
    pos=struct.unpack_from(f"<{n+1}I",table,offset+5)
    if pos[0]!=0 or pos[-1]<count or any(b<=a for a,b in zip(pos,pos[1:])):
        raise ValueError("Incomplete or overlapping logical ranges")
    out=[]
    base=offset+5+4*(n+1)
    for i,cp in enumerate(pos[:-1]):
        if cp>=count:
            break
        fc=struct.unpack_from("<I",table,base+8*i+2)[0]
        compressed=bool(fc & 0x40000000)
        if fc & 0x80000000 or compressed and fc%2:
            raise ValueError("Invalid Word character offset")
        start=(fc & 0x3fffffff)//(2 if compressed else 1)
        end=start+(min(count,pos[i+1])-cp)*(1 if compressed else 2)
        if not first<=start<end<=last:
            raise ValueError("Piece outside document text")
        out.append(word[start:end].decode("cp1251" if compressed else "utf-16le"))
    return "".join(out)


def visible(text):
    """Drop field instructions and their addresses. A printed field result is still review-only."""
    out=[]
    hidden=0
    fields=[]
    for char in text:
        if char=="\x13":
            if len(fields)>=32:
                raise ValueError("Too many nested fields")
            fields.append(True)
            hidden+=1
        elif char=="\x14":
            if not fields or not fields[-1]:
                raise ValueError("Invalid field separator")
            fields[-1]=False
            hidden-=1
        elif char=="\x15":
            if not fields:
                raise ValueError("Missing field start")
            hidden-=fields.pop()
        elif not hidden:
            if char in "\r\n\x0b\x0c":
                out.append("\n")
            elif char=="\x07":
                out.append(" | ")
            elif char=="\x1e":
                out.append("-")
            else:
                out.append(char if char.isprintable() else " ")
    if fields:
        raise ValueError("Incomplete Word field")
    return "\n".join(" ".join(line.split()) for line in "".join(out).splitlines() if line.strip())


def word_text(raw):
    import olefile
    if len(raw)>LIMIT or not raw.startswith(bytes.fromhex("d0cf11e0a1b11ae1")):
        raise ValueError("Invalid compound file")
    with olefile.OleFileIO(BytesIO(raw),raise_defects=olefile.DEFECT_INCORRECT) as doc:
        if doc.get_size("WordDocument")>LIMIT:
            raise ValueError("Oversized Word stream")
        word=doc.openstream("WordDocument").read(LIMIT+1)
        if len(word)<512:
            raise ValueError("Missing Word header")
        version,flags=struct.unpack_from("<H6xH",word,2)
        table=None
        if version==193:
            name="1Table" if flags & 0x200 else "0Table"
            if doc.get_size(name)>LIMIT:
                raise ValueError("Oversized table")
            table=doc.openstream(name).read(LIMIT+1)
        return decode_story(word,table)


def unpack(raw):
    with public_office.archive(raw) as z:
        if len(z.infolist())!=1:
            raise ValueError("Unexpected member count")
        item,=z.infolist()
        if not public_office.member_name(item).lower().endswith(".doc"):
            raise ValueError("Unsupported historical issue format")
        data=z.read(item)
    text=visible(word_text(data))
    if not re.search("[А-Яа-яЁё]{4}",text):
        raise ValueError("No readable Russian text")
    # Prefer paragraphs and then word boundaries. Preserve every character and
    # force progress even for an unbroken run of auxiliary table characters.
    sections=[]
    start=0
    while start<len(text):
        end=start+10000
        if end<len(text):
            for sep in ("\n", ". ", " "):
                last=text.rfind(sep,end-1200,end)
                if last>=0:
                    end=last+len(sep)
                    break
        sections.append(text[start:end])
        start=end
    return hashlib.sha256(data).hexdigest(),sections


def inventory(folder):
    files={}
    with cbr.connection(folder) as db:
        db.row_factory=sqlite3.Row
        rows=db.execute("SELECT id,digest,url FROM acts WHERE status='attachment' ORDER BY id")
        for row in rows:
            address=urlsplit(row["url"])
            if (not re.fullmatch(r"(?:official)?\d+",row["id"]) or address.scheme!="https"
                    or address.netloc not in ("cbr.ru","www.cbr.ru")):
                raise ValueError("Unknown archive reference")
            path=cbr.local_path(row,folder)
            if path.is_symlink() or path.stat().st_size>LIMIT or sha(path)!=row["digest"]:
                raise ValueError("Changed attachment")
            group=files.setdefault(row["digest"],dict(path=path,cards=[],url=row["url"]))
            group["cards"].append(row["id"])
    return files


def build(root=Path("var")):
    folder=root/"knowledge/annex"
    manifest=[]
    archives=inventory(root/"cbr")
    def sources():
        for container,record in archives.items():
            raw=record["path"].read_bytes()
            if hashlib.sha256(raw).hexdigest()!=container:
                raise ValueError("Changed archive")
            if container==NDO_ARCHIVE:
                from .cash_schema import descriptions
                entries=descriptions(raw,folder)
            else:
                digest,sections=unpack(raw)
                entries=[("Вестник Банка России · выпуск целиком · "+digest[:10],digest,sections)]
            for title,digest,sections in entries:
                doc=write_doc(digest,sections,folder/"markdown")
                manifest.append(dict(container=container,cards=record["cards"],digest=digest,
                                     markdown=hashlib.sha256(doc.encode()).hexdigest(),sections=len(sections)))
                yield "cbr",title,digest,doc,record["url"],"annex"
    result=regulatory_corpus.build(folder,sources())
    atomic(folder/"manifest.json",json.dumps(manifest,sort_keys=True).encode())
    return dict(result,archives=len(archives),cards=sum(len(r["cards"]) for r in archives.values()))


if __name__=="__main__":
    print(build())
