"""Read bounded public attachments without executing Office or unpacking paths."""
from contextlib import contextmanager, closing
from io import BytesIO
from pathlib import PurePosixPath
import re
import stat
import struct
import subprocess
import zlib
from unicodedata import normalize
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException

from . import cbr

MIB=1024**2
MAX_EXPANDED=64*MIB
MAX_TEXT=16*MIB
EXTENSIONS={".doc",".docx",".pdf",".xlsx"}
WORD="{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def member_name(info):
    """Some Windows ZIPs carry both DOS Cyrillic names and a Unicode path extra field."""
    raw=info.orig_filename
    encoded=raw.encode("utf-8" if info.flag_bits&0x800 else "cp437")
    title=raw if info.flag_bits&0x800 else encoded.decode("cp866")
    if info.filename not in (raw,title):
        raise ValueError("Inconsistent member names")
    extra=info.extra
    while extra:
        if len(extra)<4:
            raise ValueError("Truncated ZIP field")
        kind,size=struct.unpack_from("<HH",extra)
        if len(extra)<size+4:
            raise ValueError("Truncated ZIP field")
        if kind==0x7075 and extra[4:4+size]!=b"\x01"+struct.pack("<I",zlib.crc32(encoded))+title.encode():
            raise ValueError("Conflicting Unicode name")
        extra=extra[4+size:]
    return title


@contextmanager
def archive(raw,*,office=False):
    """No disk extraction. Check metadata before reading even one compressed member."""
    try:
        if len(raw)>32*MIB or not raw.startswith(b"PK\x03\x04"):
            raise ValueError("Invalid archive")
        with ZipFile(BytesIO(raw)) as z:
            seen=set()
            members=z.infolist()
            if not 1<=len(members)<=(1024 if office else 64):
                raise ValueError("Invalid member count")
            total=0
            for item in members:
                name=normalize("NFC",member_name(item)).casefold()
                path=PurePosixPath(name)
                total+=item.file_size
                if (name in seen or name.startswith("/") or len(name)>350
                        or re.search(r"[\x00-\x1f:\\\x7f\u202a-\u202e\u2066-\u2069]",name)
                        or any(p in (".","..") for p in name.split("/"))
                        or stat.S_IFMT(item.external_attr >> 16) not in (0,stat.S_IFREG,stat.S_IFDIR)
                        or item.compress_type not in (0,8) or item.flag_bits&1 or item.file_size>32*MIB
                        or total>MAX_EXPANDED or item.file_size>max(MIB,item.compress_size*500)):
                    raise ValueError("Unsafe member")
                if office and any(x in name for x in ("vbaproject","/activex/","/embeddings/","macrosheets/")):
                    raise ValueError("Unsupported active package")
                if not office and (len(path.parts)!=1 or path.suffix not in EXTENSIONS or item.is_dir()):
                    raise ValueError("Unsupported attachment")
                seen.add(name)
            yield z
    except (BadZipFile,KeyError,NotImplementedError,RuntimeError,ParseError,DefusedXmlException,
            UnicodeError,IndexError,AttributeError,OverflowError) as err:
        raise ValueError("Cannot parse public attachment") from err


def members(name,raw):
    suffix=PurePosixPath(name).suffix.lower()
    if suffix in EXTENSIONS:
        yield "",suffix,raw
    elif suffix==".zip":
        with archive(raw) as z:
            for info in z.infolist():
                member=member_name(info)
                yield member,PurePosixPath(member).suffix.lower(),z.read(info)
    else:
        raise ValueError("Unsupported document")


def visible(node):
    """Ignore fields, relationship targets, deleted and hidden Word content."""
    if node.tag in (WORD+"del",WORD+"moveFrom",WORD+"instrText",WORD+"object",WORD+"drawing"):
        return
    if node.tag==WORD+"r" and any(node.find(WORD+"rPr/"+WORD+k) is not None
                                  for k in ("vanish","webHidden","specVanish")):
        return
    if node.tag==WORD+"t":
        yield node.text or ""
    if node.tag in {WORD+"tab",WORD+"br",WORD+"cr"}:
        yield " "
    for child in node:
        yield from visible(child)
    if node.tag==WORD+"p":
        yield " "


def cell(node):
    return " ".join("".join(visible(node)).split())


def number_style(value,kind):
    if kind=="decimal":
        return str(value)
    if kind!="upperRoman" or not 1<=value<=3999:
        return ""
    result=""
    for step,letter in ((1000,"M"),(900,"CM"),(500,"D"),(400,"CD"),(100,"C"),(90,"XC"),
                        (50,"L"),(40,"XL"),(10,"X"),(9,"IX"),(5,"V"),(4,"IV"),(1,"I")):
        amount,value=divmod(value,step)
        result+=amount*letter
    return result


def numbering(archive):
    if "word/numbering.xml" not in archive.namelist():
        return {}
    def value(node,key):
        elem=node.find(WORD+key)
        return elem.get(WORD+"val") if elem is not None else None
    rules=fromstring(archive.read("word/numbering.xml"),forbid_dtd=True)
    styles={}
    for definition in rules.findall(WORD+"abstractNum"):
        level=definition.find(WORD+'lvl[@'+WORD+'ilvl="0"]')
        if level is not None:
            styles[definition.get(WORD+"abstractNumId")]=(value(level,"numFmt"),value(level,"lvlText"),value(level,"start"))
    counters={}
    for item in rules.findall(WORD+"num"):
        base=styles.get(value(item,"abstractNumId"))
        if not base:
            continue
        kind,pattern,start=base
        override=item.find(WORD+'lvlOverride[@'+WORD+'ilvl="0"]')
        if override is not None:
            if override.find(WORD+"lvl") is not None:
                continue
            start=value(override,"startOverride") or start
        if (kind in ("decimal","upperRoman") and pattern in ("%1.","%1)","%1")
                and re.fullmatch("[0-9]{1,6}",start or "")):
            counters[item.get(WORD+"numId")]=[kind,pattern,int(start)]
    return counters


def prefix(paragraph,counters):
    props=paragraph.find(WORD+"pPr/"+WORD+"numPr")
    if props is None:
        return ""
    level,key=props.find(WORD+"ilvl"),props.find(WORD+"numId")
    if level is None or level.get(WORD+"val")!="0" or key is None:
        return ""
    counter=counters.get(key.get(WORD+"val"))
    if counter is None:
        return ""
    value=number_style(counter[2],counter[0])
    counter[2]+=1
    return counter[1].replace("%1",value)+" " if value else ""


def word_rows(raw):
    """Read tables in document order. Empty cells stay empty, including merged cells."""
    with archive(raw,office=True) as z:
        tree=fromstring(z.read("word/document.xml"),forbid_dtd=True)
        body=tree.find(WORD+"body")
        if body is None:
            raise ValueError("Missing office body")
        counters=numbering(z)
        paragraph=table=0
        for child in body:
            if child.tag==WORD+"p":
                paragraph+=1
                marker=prefix(child,counters)
                text=cell(child)
                if text:
                    yield f"Абзац {paragraph}",[marker+text]
            elif child.tag==WORD+"tbl":
                table+=1
                for index,tr in enumerate(child.findall(WORD+"tr"),1):
                    yield f"Таблица {table}, строка {index}",[cell(c) for c in tr.findall(WORD+"tc")]
        for kind in ("footnotes","endnotes"):
            name=f"word/{kind}.xml"
            if name in z.namelist():
                root=fromstring(z.read(name),forbid_dtd=True)
                for note in root:
                    ident=note.attrib.get(WORD+"id","")
                    if ident.isdigit() and (text:=cell(note)):
                        yield "Примечание "+ident,[text]


def worksheet_rows(raw):
    import openpyxl
    from openpyxl.utils import get_column_letter
    with archive(raw,office=True):
        if not openpyxl.DEFUSEDXML:
            raise ValueError("Safe XML reader required")
        with closing(openpyxl.load_workbook(BytesIO(raw),read_only=True,data_only=False,keep_links=False)) as book:
            if not 1<=len(book.worksheets)<=64:
                raise ValueError("Too many worksheets")
            cells=0
            for sheet in book.worksheets:
                if sheet.sheet_state!="visible":
                    continue
                if (not sheet.max_row or not sheet.max_column or sheet.max_row>100000 or
                        sheet.max_column>256 or cells+sheet.max_row*sheet.max_column>1000000):
                    raise ValueError("Worksheet outside limits")
                cells+=sheet.max_row*sheet.max_column
                for n,row in enumerate(sheet.iter_rows(),1):
                    fields=[]
                    for i,c in enumerate(row,1):
                        if c.data_type in ("f","e"):
                            raise ValueError("Unverified formula or error in source")
                        if c.value is not None:
                            fields.append(f"{get_column_letter(i)}{n} = {c.value}")
                    if fields:
                        yield f"Лист «{sheet.title}», строка {n}",fields


def sections(raw,kind):
    if kind==".docx":
        rows=word_rows(raw)
    elif kind==".xlsx":
        rows=worksheet_rows(raw)
    elif kind==".doc":
        try:
            lines=cbr.legacy_text(raw)
        except (OSError,subprocess.SubprocessError) as err:
            raise ValueError("Public Word reader unavailable") from err
        rows=((f"Строка текста {n}",[body]) for n,body in enumerate(lines,1))
    else:
        raise ValueError("Unsupported office file")
    pages=[]
    chunk=[]
    size=width=0
    for anchor,parts in rows:
        line=anchor+" · "+" | ".join(parts)
        size+=len(line)
        if len(line)>131072 or size>MAX_TEXT:
            raise ValueError("Extracted text outside limits")
        if chunk and width+len(line)>1400:
            pages.append("\n".join(chunk))
            chunk=[]
            width=0
        chunk.append(line)
        width+=len(line)+1
    if chunk:
        pages.append("\n".join(chunk))
    if not pages:
        raise ValueError("No readable sections")
    return pages
