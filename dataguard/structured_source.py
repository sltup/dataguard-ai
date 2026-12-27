"""One unambiguous collection of objects becomes a typed, isolated DuckDB mart."""

import json
import os
import re
from contextlib import closing
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree.ElementTree import ParseError

from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException

from .excel_source import (MAX_CELLS, MAX_COLUMNS, MAX_ROWS, MAX_UPLOAD_BYTES,
                           clean_label, insert_sheet, open_sandbox)

TYPES = {"json":"application/json", "jsonl":"application/jsonl",
         "ndjson":"application/x-ndjson", "xml":"application/xml"}
MAX_DEPTH = 16


def require(condition):
    if not condition:
        raise ValueError("Нужен один набор записей без повторных имён, смешанного XML и вложенных списков.")


def obj(items):
    result = {}
    for key, value in items:
        require(key not in result)
        result[key] = value
    return result


def numeric(raw):
    require(len(raw) <= 80)
    value = Decimal(raw)
    require(value.is_finite() and -38 <= value.as_tuple().exponent <= 38 and value.adjusted() < 38)
    return int(value) if re.fullmatch(r"-?[0-9]{1,18}", raw) else value


def xml_object(element, depth=0):
    require(depth <= MAX_DEPTH and not (element.tail or "").strip())
    if not len(element) and not element.attrib:
        return (element.text or "").strip() or None
    require(not (element.text or "").strip())
    return obj([*element.attrib.items(), *((child.tag, xml_object(child, depth + 1)) for child in element)])


def records(kind, text):
    def decode(line):
        return json.loads(line, object_pairs_hook=obj, parse_int=numeric, parse_float=numeric,
                          parse_constant=numeric)
    if kind == "xml":
        root = fromstring(text, forbid_dtd=True, forbid_entities=True, forbid_external=True)
        if (len(root) and all(c.tag == root[0].tag for c in root)
                and (len(root[0]) or root[0].attrib)):
            require(not root.attrib and not (root.text or "").strip())
            for child in root:
                yield xml_object(child)
        else:
            yield xml_object(root)
    elif kind == "json":
        value = decode(text)
        if isinstance(value, dict) and len(value) == 1 and isinstance(next(iter(value.values())),list):
            value = next(iter(value.values()))
        yield from value if isinstance(value, list) else [value]
    else:
        for line in text.split("\n"):
            if line.strip():
                yield decode(line)


def flatten(value, prefix=(), *, paths=None):
    require(isinstance(value, dict) and value and len(prefix) < MAX_DEPTH)
    if paths is None:
        paths={}
    for name, child in value.items():
        require(name and clean_label(name) == name and "{" not in name and "}" not in name)
        if "." in name:
            require(not isinstance(child,dict) and re.fullmatch(r"[НHN](?:1|20)\.[0124]",name,re.I))
        path = (*prefix, name)
        if isinstance(child, dict):
            yield from flatten(child, path,paths=paths)
        else:
            require(not isinstance(child, list))
            label=".".join(path).casefold()
            require(paths.setdefault(label,path)==path)
            if isinstance(child, str):
                require("\0" not in child)
                child.encode("utf-8")
            yield path, child


def import_records(kind, payload, destination, title):
    require(kind in TYPES and 0 < len(payload) <= MAX_UPLOAD_BYTES)
    paths, leaves, rows, labels = {}, {}, [], {}
    try:
        for record in records(kind, payload.decode("utf-8-sig")):
            require(len(rows) < MAX_ROWS)
            values = {}
            for path, value in flatten(record,paths=labels):
                if path not in paths:
                    if len(paths)>=MAX_COLUMNS:
                        raise ValueError(f"В одной витрине допускается до {MAX_COLUMNS} столбцов.")
                    paths[path] = len(paths)
                    leaf = path[-1].casefold()
                    require(leaf not in leaves or leaves[leaf] == path[-1])
                    leaves[leaf] = path[-1]
                values[paths[path]] = value
            require((len(rows)+1)*len(paths) <= MAX_CELLS)
            rows.append(values)
        require(rows)
        columns = []
        for path in paths:
            column = path[-1] if sum(p[-1] == path[-1] for p in paths) == 1 else ".".join(path)
            require(len(column) <= 120 and column.casefold() not in {x.casefold() for x in columns})
            column.encode("utf-8")
            columns.append(column)
        rows = [[row.get(i) for i in range(len(columns))] for row in rows]
        for index in range(len(columns)):
            values = [row[index] for row in rows if row[index] is not None]
            if values and all(isinstance(v,str) and re.fullmatch(r"-?(?:0|[1-9][0-9]*)(?:[.][0-9]+)?", v)
                              and len(v) <= 38 for v in values) and not columns[index].lower().endswith(("id","code","номер")):
                for row in rows:
                    if row[index] is not None:
                        row[index] = numeric(row[index])
    except (UnicodeError, RecursionError, InvalidOperation, ParseError, DefusedXmlException, json.JSONDecodeError):
        raise ValueError("Проверь структуру файла, числа и кодировку UTF-8. DTD и сущности запрещены.") from None
    table = clean_label(title) or "records"
    destination = Path(destination)
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="records-",dir=destination.parent) as stage:
        path = Path(stage)/"data.duckdb"
        with closing(open_sandbox(path, read_only=False)) as db:
            insert_sheet(db, table, columns, rows)
        path.chmod(0o600)
        os.replace(path, destination)
    return [{"sheet":table, "table":table, "rows":len(rows), "columns":len(columns),
             "headers":columns, "paths":dict(zip(columns,map(list,paths)))}]
