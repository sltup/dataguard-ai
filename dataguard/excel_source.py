"""Import bounded XLSX workbooks as isolated, typed DuckDB tables."""

import csv
import math
import os
import re
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from .accounting import MONEY_ROLES, accounting_role
from .budget import budget_fields


EXCEL_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
EXCEL_IMPORT_VERSION = "xlsx-v1"
CSV_MIME = "text/csv"
MAX_UPLOAD_BYTES = 8 * 1024 * 1024
MAX_XML_BYTES = 64 * 1024 * 1024
MAX_SHEETS = 12
MAX_ROWS = 50_000
MAX_CELLS = 500_000
# Report footnotes and calculation inputs can exceed a printed form's width.
# The total cell budget, remote SQL sampling and connector limits remain independent.
MAX_COLUMNS = 2048
_WIDE_WRITE = BoundedSemaphore(1)
DATE_COLUMNS = {"date", "valid_from", "valid_to"}
UTC_COLUMNS = {"recorded_at", "superseded_at"}


def open_sandbox(path, *, read_only):
    import duckdb

    config = {
        "enable_external_access": "false", "threads": "1", "memory_limit": "128MB", "temp_directory": "",
    }
    if not read_only and not Path(path).exists():
        # Smaller storage blocks allow projecting thousands of short columns in the read budget.
        config["default_block_size"]=16384
    return duckdb.connect(str(path), read_only=read_only, config=config)


def check_archive(payload):
    if not 1 <= len(payload) <= MAX_UPLOAD_BYTES:
        raise ValueError("Размер файла .xlsx должен быть не больше 8 МБ.")
    try:
        with ZipFile(BytesIO(payload)) as archive:
            members = archive.infolist()
            names = {member.filename for member in members}
            if "[Content_Types].xml" not in names or "xl/workbook.xml" not in names:
                raise ValueError("Файл не является книгой Excel .xlsx.")
            if len(members) > 1024 or sum(member.file_size for member in members) > MAX_XML_BYTES:
                raise ValueError("Книга .xlsx превышает лимит распакованного размера.")
            if len(names) != len(members) or any(
                member.flag_bits & 1 or member.filename.casefold().endswith("vbaproject.bin") for member in members
            ):
                raise ValueError("Загрузи обычную книгу .xlsx без шифрования и макросов.")
    except BadZipFile as error:
        raise ValueError("Не удалось прочитать книгу Excel .xlsx.") from error


def unique_name(label, seen):
    name = label
    suffix = 2
    while name.casefold() in seen:
        name = f"{label}_{suffix}"
        suffix += 1
    seen.add(name.casefold())
    return name


def clean_label(raw):
    return " ".join(str(raw).replace("\0", " ").split())[:120] if raw is not None else ""


def sheet_rows(sheet, remaining_rows, remaining_cells):
    header = ()
    rows = []
    width = 0
    sheet.reset_dimensions()
    tolerance_index = None
    for physical_row, source in enumerate(sheet.iter_rows(), start=1):
        if physical_row > MAX_ROWS + 1:
            raise ValueError("Лист выходит за пределы 50 001 строки с учётом заголовка.")
        values = [cell.value for cell in source]
        while values and values[-1] in (None, ""):
            values.pop()
        if not values or all(value in (None, "") for value in values):
            continue
        width = max(width, len(values))
        if width > MAX_COLUMNS:
            raise ValueError(f"В одном листе допускается до {MAX_COLUMNS} столбцов.")
        if not header:
            header = values
            fields = budget_fields([(clean_label(v), "") for v in header], accounting_role)
            tolerance_index = fields.get("tolerance") if fields else None
            continue
        if tolerance_index is not None and tolerance_index < len(values):
            value = values[tolerance_index]
            if type(value) in (int, float) and "%" in (source[tolerance_index].number_format or ""):
                values[tolerance_index] = f"{Decimal(str(value))*100:f}%"
        rows.append(values)
        if len(rows) > remaining_rows or len(rows) * width > remaining_cells:
            raise ValueError("Книга превышает лимит 50 000 строк или 500 000 ячеек.")
    if not rows:
        return [], []
    names = []
    taken = set()
    for index in range(width):
        label = clean_label(header[index]) if index < len(header) else ""
        if label.casefold() in DATE_COLUMNS | UTC_COLUMNS | {"client_id"}:
            label = label.casefold()
        names.append(unique_name(label or f"column_{index + 1}", taken))
    for row in rows:
        row.extend([None] * (width - len(row)))
    return names, rows


def text_value(value):
    if value is None:
        return None
    if isinstance(value, (date, time)):
        return value.isoformat()
    return str(value)


def calendar_date(value):
    if isinstance(value, datetime):
        if value.time() == time():
            return value.date()
        raise ValueError("Expected a calendar date.")
    if isinstance(value, date):
        return value
    return date.fromisoformat(value)


def utc_timestamp(value):
    if isinstance(value, datetime):
        timestamp = value
    elif isinstance(value, date):
        timestamp = datetime.combine(value, time())
    else:
        timestamp = datetime.fromisoformat(value)
    if timestamp.utcoffset() is None:
        return timestamp.replace(tzinfo=timezone.utc)
    return timestamp.astimezone(timezone.utc)


def typed_column(name, source):
    values = [None if value == "" else value for value in source]
    present = [value for value in values if value is not None]
    if name in DATE_COLUMNS | UTC_COLUMNS:
        convert, data_type = (calendar_date, "DATE") if name in DATE_COLUMNS else (utc_timestamp, "TIMESTAMPTZ")
        try:
            return data_type, [convert(value) if value is not None else None for value in values]
        except (ValueError, TypeError, OverflowError):
            return "VARCHAR", [text_value(value) for value in values]
    if name == "client_id" or not present:
        return "VARCHAR", [text_value(value) for value in values]
    if all(type(value) is bool for value in present):
        return "BOOLEAN", values
    if all(type(value) is int and -(2 ** 63) <= value < 2 ** 63 for value in present):
        return "BIGINT", values
    if all(type(value) in {int, float, Decimal} and math.isfinite(value) for value in present):
        decimals = [Decimal(str(value)) if value is not None else None for value in values]
        finite = [value for value in decimals if value is not None]
        scale = max(0, max(-value.as_tuple().exponent for value in finite))
        digits = max(1, max(value.adjusted() + 1 for value in finite))
        if digits + scale <= 38:
            return f"DECIMAL({digits + scale},{scale})", decimals
        if any(isinstance(value, Decimal) for value in present):
            raise ValueError("Числа CSV превышают точность DECIMAL(38).")
        return "DOUBLE", values
    if all(isinstance(value, date) for value in present):
        if all(not isinstance(value, datetime) or value.time() == time() for value in present):
            return "DATE", [calendar_date(value) if value is not None else None for value in values]
        return "TIMESTAMP", values
    if all(isinstance(value, time) for value in present):
        return "TIME", values
    if all(isinstance(value, timedelta) for value in present):
        return "INTERVAL", values
    return "VARCHAR", [text_value(value) for value in values]


def quoted(label):
    return '"' + label.replace('"', '""') + '"'


def insert_sheet(db, name, columns, rows):
    typed = [typed_column(name, column) for name, column in zip(columns, zip(*rows), strict=True)]
    if len(columns)>256:
        # Bound arrays are unnested side by side, preserving nulls and avoiding per-row statement plans.
        projection=", ".join(f"unnest(?::{dtype}[]) AS {quoted(label)}"
                             for label,(dtype,_) in zip(columns,typed,strict=True))
        with _WIDE_WRITE:
            if len(columns)>1024:
                db.execute("SET memory_limit='224MB'")
            try:
                db.execute(f"CREATE TABLE {quoted(name)} AS SELECT {projection}",[v for _,v in typed])
                db.execute("CHECKPOINT")
            finally:
                if len(columns)>1024:
                    db.execute("SET memory_limit='128MB'")
        return
    definition = ", ".join(f"{quoted(column)} {data_type}" for column, (data_type, _) in zip(columns, typed, strict=True))
    db.execute(f"CREATE TABLE {quoted(name)} ({definition})")
    placeholder = "(" + ", ".join("?" for _ in columns) + ")"
    batch_size = 2048 // len(columns)
    columns_data = [values for _, values in typed]
    for start in range(0, len(rows), batch_size):
        batch = list(zip(*(values[start:start + batch_size] for values in columns_data)))
        bindings = ", ".join([placeholder] * len(batch))
        db.execute(f"INSERT INTO {quoted(name)} VALUES {bindings}", [value for row in batch for value in row])


def import_csv(payload, destination, title):
    """Keep identifier strings intact and use decimal arithmetic for amounts."""
    if not 1 <= len(payload) <= MAX_UPLOAD_BYTES or b"\0" in payload:
        raise ValueError("Проверь размер CSV и кодировку UTF-8.")
    try:
        text = payload.decode("utf-8-sig")
        header = text.split("\n", 1)[0]
        delimiter = max((",", ";", "\t"), key=lambda char: len(next(csv.reader([header], delimiter=char))))
        source = csv.reader(StringIO(text, newline=""), delimiter=delimiter, strict=True)
        raw = next(source)
        if len(raw)>MAX_COLUMNS:
            raise ValueError(f"В CSV допускается до {MAX_COLUMNS} столбцов.")
        if not any(field.strip() for field in raw):
            raise ValueError("Проверь заголовок CSV.")
        taken = set()
        columns = [unique_name(clean_label(value) or f"column_{i+1}", taken) for i, value in enumerate(raw)]
        rows = []
        for row in source:
            if not row:
                continue
            if len(row) != len(columns):
                raise ValueError("Число полей строки CSV отличается от заголовка.")
            if len(rows) >= MAX_ROWS or (len(rows) + 1) * len(columns) > MAX_CELLS:
                raise ValueError("CSV превышает лимит строк или ячеек.")
            rows.append([value if value != "" else None for value in row])
    except (StopIteration, UnicodeError, csv.Error) as error:
        raise ValueError("Проверь CSV, разделитель и кодировку UTF-8.") from error
    if not rows:
        raise ValueError("В CSV нужны заголовок и строки данных.")
    for i, name in enumerate(columns):
        role = accounting_role(name)
        values = [row[i] for row in rows if row[i] is not None]
        if role in {"date", "period_date"} and all(re.fullmatch(r"\d{4}-\d\d-\d\d", x) for x in values):
            convert = date.fromisoformat
        elif role in MONEY_ROLES and all(re.fullmatch(r"[+-]?[0-9]{1,38}([.,][0-9]{1,38})?", x) for x in values):
            def convert(value):
                return Decimal(value.replace(",", "."))
        else:
            continue
        for row in rows:
            if row[i] is not None:
                row[i] = convert(row[i])
    table = clean_label(title) or "CSV"
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="csv-", dir=destination.parent) as stage:
        path = Path(stage) / "data.duckdb"
        with closing(open_sandbox(path, read_only=False)) as db:
            insert_sheet(db, table, columns, rows)
        path.chmod(0o600)
        os.replace(path, destination)
    return [{"sheet": table, "table": table, "rows": len(rows), "columns": len(columns), "headers": columns}]


def import_workbook(payload, destination):
    from defusedxml.common import DefusedXmlException
    from openpyxl import DEFUSEDXML, load_workbook

    if not DEFUSEDXML:
        raise ImportError("The Excel library requires defusedxml.")
    check_archive(payload)
    destination = Path(destination)
    if destination.exists():
        raise ValueError("Песочница для этой книги уже существует.")
    try:
        workbook = load_workbook(BytesIO(payload), read_only=True, data_only=True, keep_links=False)
    except (OSError, ValueError, KeyError, BadZipFile, ParseError, DefusedXmlException) as error:
        raise ValueError("Не удалось прочитать книгу Excel .xlsx.") from error

    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tables, seen = [], set()
    remaining_rows, remaining_cells = MAX_ROWS, MAX_CELLS
    with closing(workbook), TemporaryDirectory(prefix="import-", dir=destination.parent) as stage:
        intermediate = Path(stage) / "book.duckdb"
        with closing(open_sandbox(intermediate, read_only=False)) as db:
            visible = [sheet for sheet in workbook.worksheets if sheet.sheet_state == "visible"]
            if len(visible) > MAX_SHEETS:
                raise ValueError("В книге допускается до 12 видимых листов.")
            for sheet in visible:
                try:
                    columns, rows = sheet_rows(sheet, remaining_rows, remaining_cells)
                except (BadZipFile, ParseError, DefusedXmlException) as error:
                    raise ValueError("Не удалось прочитать один из листов книги .xlsx.") from error
                if not rows:
                    continue
                name = unique_name(clean_label(sheet.title) or "Лист", seen)
                insert_sheet(db, name, columns, rows)
                tables.append({"sheet": sheet.title, "table": name, "rows": len(rows), "columns": len(columns),
                               "headers": columns})
                remaining_rows -= len(rows)
                remaining_cells -= len(rows) * len(columns)
        if not tables:
            raise ValueError("Нужен видимый лист с заголовками и хотя бы одной строкой данных.")
        intermediate.chmod(0o600)
        os.replace(intermediate, destination)
    return tables
