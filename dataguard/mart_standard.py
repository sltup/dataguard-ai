"""Report only structural evidence, never individual identifiers, dates or source values."""
from collections import defaultdict
from datetime import datetime, timezone
import re

from pydantic import Field

from .mart_join import Model
from .mart_time import parse_observed_date, TIME_ROLES

CLOCK = ("valid_from", "valid_to", "recorded_at", "superseded_at")
KEY_PRIORITY = (
    {"transaction_id", "payment_id", "operation_id", "идентификатор_операции", "номер_платежа", "платеж"},
    {"contract_id", "deal_id", "agreement_id", "loan_id", "договор", "номер_договора", "код_договора"},
    {"account_id", "obligation_id", "account_number", "номер_счета", "document_id", "номер_документа"},
    {"entity_id", "client_id", "customer_id", "организация", "код_организации", "клиент", "код_клиента"},
    {"идентификатор", "ключ", "id", "key", "код"},
)
FUTURE = datetime.max.replace(tzinfo=timezone.utc)


class Grain(Model):
    date: str = Field(min_length=1, max_length=256)
    keys: list[str] = Field(min_length=1, max_length=8)


def _token(field):
    return re.sub(r"[\W_]+", "_", field.strip().casefold().replace("ё", "е")).strip("_")


def _role(field):
    k = _token(field)
    if k in {"дата", "дата_отчета", "период"}:
        return "reporting"
    return TIME_ROLES.get(k)


def _suggest(headers):
    dates = [s for s in headers if _role(s) in {"reporting", "event"}]
    primary = [s for s in dates if _token(s) in {"date", "дата"}]
    candidates = primary or [s for s in dates if _role(s) == "reporting"] or dates
    chosen = candidates[0] if len(candidates) == 1 else None
    ranked = [[s for s in headers if _token(s) in choices] for choices in KEY_PRIORITY]
    all_keys = [s for group in ranked for s in group]
    all_keys.extend(s for s in headers if _token(s).endswith("_id") and s not in all_keys)
    preferred = next((g for g in ranked if g), all_keys)
    return chosen, preferred if len(preferred) == 1 else [], dates, all_keys


def _instant(value):
    dt = datetime.fromisoformat(value) if isinstance(value, str) else value
    if not isinstance(dt, datetime) or dt.utcoffset() is None:
        raise ValueError
    return dt.astimezone(timezone.utc)


def _window(d, begin, end, recorded, superseded):
    try:
        start = parse_observed_date(begin, compact=True)
        until = parse_observed_date(end, compact=True) if end is not None else None
        if not start or start[1] > d or end is not None and (not until or d >= until[1]):
            return None
        left = _instant(recorded)
        right = FUTURE if superseded is None else _instant(superseded)
        if left < right:
            return left, right
    except (ValueError, TypeError, OverflowError):
        pass
    return None


def assess(headers, rows, grain=None):
    """Check the proposed grain on the entire bounded dataset, including overlapping revisions."""
    stamp, keys, dates, candidates = _suggest(headers)
    if grain:
        stamp, keys = grain.date, grain.keys
        if (stamp in keys or len(set(keys)) != len(keys) or not set([stamp, *keys]) <= set(headers)
                or _role(stamp) in {"recorded", "superseded", "ingestion", "valid_from", "valid_to"}):
            raise ValueError("Укажи бизнес-дату и отдельные колонки ключа из результата.")
    missing_clock = [name for name in CLOCK if name not in headers]
    times = [headers.index(k) for k in CLOCK] if not missing_clock else []
    ids = [headers.index(k) for k in keys]
    date_col = headers.index(stamp) if stamp else None
    versions = defaultdict(list)
    invalid_dates = incomplete_keys = duplicates = usable = invalid_history = count = 0
    for row in rows:
        count += 1
        day = parse_observed_date(row[date_col], compact=True) if stamp else None
        values = tuple(row[i] for i in ids)
        complete = bool(keys) and all(v is not None and not isinstance(v, bool) and
                                      (not isinstance(v, str) or v.strip()) for v in values)
        if stamp and not day:
            invalid_dates += 1
        if keys and not complete:
            incomplete_keys += 1
        if not (day and complete):
            continue
        usable += 1
        interval = _window(day[1], *(row[i] for i in times)) if times else None
        if times and not interval:
            invalid_history += 1
        versions[(day[1], values)].append(interval)
    for intervals in versions.values():
        if len(intervals) < 2:
            continue
        if None in intervals:
            duplicates += len(intervals)-1
            continue
        latest = None
        for start, end in sorted(intervals):
            if latest and start < latest:
                duplicates += 1
            latest = max(latest, end) if latest else end
    status = ("missing" if not usable else "review" if invalid_dates or incomplete_keys or duplicates else "ready")
    return dict(status=status, rows=count, usable=usable, date=stamp, keys=keys, date_options=dates,
                key_options=candidates, invalid_dates=invalid_dates, incomplete_keys=incomplete_keys,
                duplicates=duplicates, missing_history=missing_clock, invalid_history=invalid_history,
                history=bool(times and not invalid_history and stamp=="date" and status=="ready"))


def inspect_upload(root, kind, content):
    """Use the production parsers in a private scratch directory. Return only structural diagnostics."""
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from .excel_source import import_csv, import_workbook
    from .structured_source import TYPES, import_records
    from .mart_api import read_tables

    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="inspect-", dir=root) as work:
        path = Path(work)/"data.duckdb"
        if kind in TYPES:
            sheets = import_records(kind, content, path, "Данные")
        elif kind == "csv":
            sheets = import_csv(content, path, "Данные")
        elif kind == "xlsx":
            sheets = import_workbook(content, path)
        else:
            raise ValueError("Неподдерживаемый тип файла.")
        profile = {"engine":"duckdb", "sheets":sheets, "_sandbox_path":str(path)}
        tables = read_tables([(profile, sheet) for sheet in sheets])
        return dict(temporary=True, sheets=[
            dict(table=sheet["table"], rows=sheet["rows"], columns=len(table.columns),
                 standard=assess(table.columns, table.rows))
            for sheet, table in zip(sheets, tables, strict=True)])
