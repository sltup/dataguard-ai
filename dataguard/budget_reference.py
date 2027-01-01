"""Reproduce the reviewed Ministry code crosswalks. No runtime network or Office dependency."""

from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re

from defusedxml.ElementTree import fromstring

from .public_office import WORD, archive, cell

INBOX = Path("var/minfin/inbox")
INDEX = Path(__file__).with_name("budget_codes.json")
INDEX_DIGEST = "5deee1367965b9ec0475849aa25a0b3dbd5eee9c0629fd018e7390340d7834fd"
REGIONAL_NOTE = "* в части заключения срочных трудовых договоров для проведения работ по благоустройству"
KOSGU_NOTE = "* По соответствующим кодам статей и подстатей КОСГУ"


@dataclass(frozen=True)
class Source:
    name: str
    article: int
    sha: str
    count: int

    @property
    def url(self):
        return f"https://minfin.gov.ru/ru/document?id_4={self.article}"


SOURCES = {
    "region-2026": Source("Tab_20261223_2026.xlsx", 313119,
        "8411151a56282015c695fcc32390b72e13a7d5612dfffa49940e7180818f81b3", 3071),
    "region-2027": Source("Tab_20261210_2027.xlsx", 316947,
        "9221d0f66c19eba16ffe4cc035b0f4e3d0252e218d40db32565e10ff5c291564", 3111),
    "operations-2026": Source("TABLITSA_20261105_2026.docx", 313791,
        "6eedf33065351276ced3e3182160cc1eb9493d71257a251c9f858b5750d5268f", 457),
    "operations-2027": Source("GosRas_20261105_2027.docx", 317953,
        "86a991f634f2670ded81a299a62496fc45ae668d9ecb7a2f1260fc44d40bfe32", 461),
}


def _sheet(raw):
    import openpyxl
    with archive(raw, office=True) as files:
        if not openpyxl.DEFUSEDXML or files.getinfo("xl/worksheets/sheet1.xml").file_size > 8_000_000:
            raise ValueError("Unsupported budget sheet")
        root = fromstring(files.read("xl/worksheets/sheet1.xml"), forbid_dtd=True)
        for tag in ("row", "col"):
            if any(row.get("hidden", "0") not in ("0", "false") for row in root.iterfind(".//{*}"+tag)):
                raise ValueError("Hidden reference entries")
        with closing(openpyxl.load_workbook(BytesIO(raw), read_only=True, keep_links=False, data_only=False)) as book:
            sheet, = book.worksheets
            if (sheet.sheet_state != "visible" or not 4 <= (sheet.max_row or 0) <= 5000
                    or not 3 <= (sheet.max_column or 0) <= 10):
                raise ValueError("Unexpected budget reference layout")
            rows = []
            for number,row in enumerate(sheet.iter_rows(), 1):
                if any(c.data_type in ("f", "e") or type(c.value) not in (str, int, type(None)) for c in row):
                    raise ValueError("Unverified reference value")
                if any(c.value is not None and (number,i,c.value) != (2,4,"Примечание / комментарий")
                       for i,c in enumerate(row[3:],4)):
                    raise ValueError("Unreviewed reference column")
                rows.append(tuple("" if c.value is None else str(c.value).strip() for c in row[:3]))
            return rows


def regional(raw, year):
    """Regional section/subsection and KVR. Never pad a numeric cell which lost a leading zero."""
    rows = _sheet(raw)
    title = " ".join(rows[0][0].split())
    expected = (f"бюджетов субъектов Российской Федерации, начиная с бюджетов на {year} год "
                f"и на плановый период {year+1} и {year+2} годов")
    if (not title.endswith(expected) or rows[2][1:] != ("Раздела / Подраздела", "Вида расходов")
            or rows[-1] != (REGIONAL_NOTE, "", "")):
        raise ValueError("Unknown budget cycle, titles or note")
    pairs = {}
    for number, (label, section, expense) in enumerate(rows[3:-1], 4):
        if not any((label, section, expense)):
            continue
        if not label or not re.fullmatch("[0-9]{4}", section):
            raise ValueError(f"Unknown regional line {number}")
        if not expense:  # section or subsection heading
            continue
        if not re.fullmatch(r"[0-9]{3}\*?", expense):
            raise ValueError(f"Invalid expense code at {number}")
        key = expense.removesuffix("*")
        note = key != expense
        if note and (section != "0503" or key not in {"121", "122", "129"}):
            raise ValueError("Unreviewed regional footnote")
        group = pairs.setdefault(section, {})
        if key in group:
            raise ValueError("Repeated regional code pair")
        group[key] = [[number], [len(rows)] if note else []]
    if not pairs:
        raise ValueError("Missing code pairs")
    return dict(pairs=pairs, unbound={})


def _word(raw, year):
    with archive(raw, office=True) as files:
        body = fromstring(files.read("word/document.xml"), forbid_dtd=True).find(WORD+"body")
        table, = body.findall(WORD+"tbl")
        text = [cell(p) for p in body.findall(WORD+"p") if cell(p)]
        if (len(text) < 2 or not text[-2].endswith(f"ПРИМЕНЯЕМАЯ В {year} ГОДУ")
                or text[-1] != KOSGU_NOTE or any("*" in t for t in text[:-1])):
            raise ValueError("Unexpected KOSGU year or footnote")
        rows = [row.findall(WORD+"tc") for row in table.findall(WORD+"tr")]
        if (not 3 <= len(rows) <= 1500 or [cell(c) for c in rows[0]] != ["Вид расходов", "КОСГУ", "Примечания"]
                or [cell(c) for c in rows[1]] != ["Код", "Наименование", "Код", "Наименование", ""]):
            raise ValueError("Unexpected KOSGU layout")
        return rows


def _merged(row, number, previous):
    """Only explicit vMerge runs carry text downwards. Blank ordinary cells end the run."""
    resolved, current = [], {}
    for col, node in enumerate(row):
        text = cell(node)
        marker = node.find(WORD+"tcPr/"+WORD+"vMerge")
        merge = marker.get(WORD+"val", "continue") if marker is not None else None
        value = text, number
        if merge == "continue":
            if text or col not in previous:
                raise ValueError(f"Unmatched vertical continuation at {number}")
            value = previous[col]
        elif merge not in ("restart", None):
            raise ValueError(f"Unknown vertical marker at {number}")
        if merge:
            current[col] = value
        resolved.append(value)
    return resolved, current


def operations(raw, year):
    """KVR and KOSGU for exactly one year. Keep unassigned and conditional references separate."""
    pairs, unbound, previous = {}, {}, {}
    group_note = None
    for number, row in enumerate(_word(raw, year)[2:], 3):
        if len(row) in (1, 2):
            previous = {}
            if not re.match(r"[0-9]{3} ", cell(row[0])) or (len(row) == 2 and not cell(row[1])):
                raise ValueError(f"Unknown section at {number}")
            group_note = number if len(row) == 2 else None
            continue
        if len(row) != 5:
            raise ValueError(f"Unexpected data row at {number}")
        resolved, previous = _merged(row, number, previous)
        expense, start = resolved[0]
        code, first = resolved[2]
        note, note_line = resolved[4]
        if not re.fullmatch(r"(?:[0-9]{3}\*?|24[AВ])", code):
            raise ValueError(f"Unreviewed operation code at {number}")
        if not expense:
            unbound.setdefault(code, []).append(number)
            continue
        if not re.fullmatch("[0-9]{3}", expense):
            raise ValueError(f"Invalid expense code at {number}")
        group = pairs.setdefault(expense, {})
        if first == number:
            if code in group:
                raise ValueError(f"Repeated code pair at {number}")
            group[code] = [[], []]
        elif start > first or code not in group or group[code][0][0] != first:
            raise ValueError(f"Merge crosses expense code at {number}")
        lines, notes = group[code]
        lines.append(number)
        for ref in (group_note, note_line if note else None):
            if ref and ref not in notes:
                notes.append(ref)
    if not pairs:
        raise ValueError("Missing KOSGU entries")
    return dict(pairs=pairs, unbound=unbound)


def build(root):
    """Validate the entire input set before parsing any documents. Only numeric references are exported."""
    originals = {}
    for key, source in SOURCES.items():
        path = root/source.name
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024**2:
            raise ValueError(f"Missing approved source for {key}")
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != source.sha:
            raise ValueError(f"Changed source for {key}")
        originals[key] = raw
    sections = []
    def encode(v):
        return json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    for key, source in SOURCES.items():
        kind, year = key.split("-")
        extract = regional if kind == "region" else operations
        data = extract(originals[key], int(year))
        if sum(map(len, data["pairs"].values())) != source.count:
            raise ValueError(f"Unexpected number of pairs for {key}")
        rows = ",\n".join(f'    "{k}":{encode(v)}' for k,v in sorted(data["pairs"].items()))
        sections.append(f'  "{key}":{{"article":{source.article},"sha":"{source.sha}",'
                        f'"unbound":{encode(data["unbound"])},"pairs":{{\n'+rows+"\n  }}")
    return ("{\n"+",\n".join(sections)+"\n}\n").encode()


def validate(raw):
    if sha256(raw).hexdigest() != INDEX_DIGEST:
        raise ValueError("Budget reference index requires review")
    return json.loads(raw)


@lru_cache(maxsize=1)
def catalog():
    return validate(INDEX.read_bytes())


if __name__ == "__main__":
    snapshot = build(INBOX)
    validate(snapshot)
    if snapshot != INDEX.read_bytes():
        raise SystemExit("Crosswalk does not match the reviewed files")
    print("OK", sum(s.count for s in SOURCES.values()), INDEX_DIGEST)
