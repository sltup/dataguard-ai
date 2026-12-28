"""Translation plans for *public* Office anchors produced by public_office.sections.

An immutable string is copied as-is. The engine is only asked about Text nodes.
The original stays attached to each line, including empty cells and separators.
"""
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Text:
    value:str


SHEET=re.compile(r"Лист («[^«»\r\n]{1,31}»), строка ([1-9]\d{0,6}) · (.*)",re.S)
TABLE=re.compile(r"Таблица ([1-9]\d{0,5}), строка ([1-9]\d{0,6}) · (.*)")
LABEL=re.compile(r"(Абзац|Строка текста|Примечание) (\d{1,8}) · (.*)")
LABELS={"Абзац":"Paragraph","Строка текста":"Text line","Примечание":"Note"}
COORD=re.compile(r"([A-Z]{1,3})([1-9]\d{0,6}) = (.*)",re.S)
CLAUSE=re.compile(r"((?:\d{1,4}(?:\.\d{1,4}){0,6}[.)]?|[а-яё]\))\s+)(.+)",re.I)
ORDER=re.compile(r"от (\d{2}\.\d{2}\.\d{4}) № (\d+[а-яё]?)",re.I)
PERIOD=re.compile(r"(на|за)([ \t_]+20__)[ \t]*г\.(\d*)",re.I)
LABEL_TRANSLATIONS={
    "организация":"Organization", "идентификационный номер налогоплательщика":"Taxpayer identification number",
    "форма собственности":"Form of ownership","организационно-правовая форма":"Legal form",
    "адрес в пределах места нахождения":"Address at the registered location",
    "указывается отчетный период.":"Specify the reporting period.",
    "наименование органа, утверждающего бухгалтерскую отчетность":"Name of the body approving the financial statements",
    "наименование показателя":"Indicator name", "инн":"INN", "единица измерения:":"Unit of measure:",
    "вид экономической деятельности":"Economic activity",
}


def structured(row):
    return (row["authority"]=="minfin" and
            (row["locator"]=="worksheet" or (row["locator"]=="supplement" and
             any(test.fullmatch(row["text"].split("\n",1)[0]) for test in (TABLE,LABEL)))))


def value(text):
    if not re.search("[а-яё]{2}",text,re.I):
        return [text]
    left=text[:len(text)-len(text.lstrip())]
    right=text[len(text.rstrip()):]
    if order:=ORDER.fullmatch(text.strip()):
        return [left,f"dated {order[1]} No. {order[2]}",right]
    if period:=PERIOD.fullmatch(text.strip()):
        phrase="For" if period[1].lower()=="за" else "As of"
        return [left,phrase,period[2]," (year).",period[3],right]
    result=[]
    for piece in re.split(r"(_{2,})",text):
        if not re.search("[а-яё]{2}",piece,re.I):
            result.append(piece)
            continue
        start=len(piece)-len(piece.lstrip())
        end=len(piece.rstrip())
        label=" ".join(piece[start:end].split())
        body=LABEL_TRANSLATIONS.get(label.lower().replace("ё","е")) or Text(label)
        result.extend((piece[:start],body,piece[end:]))
    return result


def cells(payload,row=None):
    seen=set()
    parts=[]
    for i,cell in enumerate(payload.split(" | ")):
        if i:
            parts.append(" | ")
        if row:
            pos=COORD.fullmatch(cell)
            if not pos or pos[2]!=row or pos[1] in seen:
                raise ValueError("Inconsistent cell anchor")
            seen.add(pos[1])
            parts.append(pos[1]+pos[2]+" = ")
            cell=pos[3]
        parts.extend(value(cell))
    return parts


def line_plan(line,worksheet):
    if worksheet:
        cell=SHEET.fullmatch(line)
        if not cell:
            raise ValueError("Incomplete spreadsheet line")
        return [f"Sheet {cell[1]}, row {cell[2]} · ",*cells(cell[3],cell[2])]
    table=TABLE.fullmatch(line)
    if table:
        return [f"Table {table[1]}, row {table[2]} · ",*cells(table[3])]
    label=LABEL.fullmatch(line)
    if not label:
        raise ValueError("Incomplete document line")
    prefix=f"{LABELS[label[1]]} {label[2]} · "
    clause=CLAUSE.fullmatch(label[3])
    return ([prefix,clause[1],*value(clause[2])] if clause else [prefix,*value(label[3])])


def plan(row,split):
    text=row["text"]
    if not structured(row):
        return [(fragment,[Text(fragment.strip())]) for fragment in split(text)]
    result=[]
    try:
        worksheet=row["locator"]=="worksheet"
        lines=(re.split(r"(?<=\n)(?=Лист «)",text) if worksheet else text.splitlines(keepends=True))
        for raw in lines:
            line=raw.rstrip("\n\r")
            parts=line_plan(line,worksheet)
            result.append((raw,[*parts,raw[len(line):]]))
    except ValueError:
        return [(text,[])]
    return result


def render(pieces,direction,translations):
    output=[]
    for piece in pieces:
        if isinstance(piece,str):
            output.append(piece)
            continue
        target=translations.get((direction,piece.value))
        if not target or re.search(r"[\n\r|]",target):
            return None
        output.append(target)
    return "".join(output) or None
