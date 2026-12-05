"""Describe observed date encodings and keep reporting time separate from technical time."""

import re
from calendar import monthrange
from datetime import date, datetime


TIME_NAMES = {
    "reporting": (
        "date", "report_date", "reporting_date", "operating_date", "operation_date", "business_date", "business_dt",
        "snapshot_date", "snapshot_dt", "as_of_date", "report_month", "reporting_month", "period_end",
        "reporting_period", "month_end", "cob_date", "cutoff_date", "отчетная_дата", "дата_отчета",
        "отчетный_период", "отчетный_месяц", "операционная_дата", "дата_среза", "дата_закрытия_дня",
    ),
    "event": (
        "event_date", "event_time", "transaction_date", "txn_date", "value_date", "posting_date",
        "payment_date", "settlement_date", "clearing_date", "trade_date", "дата_операции",
        "дата_платежа", "дата_проводки", "дата_сделки", "дата_расчетов",
    ),
    "ingestion": (
        "loaded_at", "load_date", "loaded_date", "ingestion_date", "ingested_at", "etl_date", "etl_timestamp",
        "published_at", "publication_date", "дата_загрузки", "время_загрузки", "дата_публикации",
    ),
    "recorded": ("recorded_at", "system_from", "sys_from", "recorded_from", "дата_регистрации_версии"),
    "superseded": ("superseded_at", "system_to", "sys_to", "recorded_to", "дата_замены_версии"),
    "valid_from": ("valid_from", "effective_from", "действует_с", "начало_действия"),
    "valid_to": ("valid_to", "effective_to", "действует_до", "конец_действия"),
    "contract_start": (
        "opened_at", "open_date", "start_date", "issue_date", "contract_start_date", "начало_договора",
        "дата_открытия", "дата_начала_договора", "дата_выдачи",
    ),
    "maturity": (
        "maturity_date", "expiry_date", "end_date", "contract_end_date", "дата_погашения_договора",
        "дата_погашения", "дата_окончания_договора", "дата_закрытия",
    ),
}
TIME_ROLES = {name: role for role, names in TIME_NAMES.items() for name in names}


def parse_observed_date(value, *, compact=False):
    if isinstance(value, datetime):
        return "timestamp", value.date()
    if isinstance(value, date):
        return "date", value
    if type(value) is int and compact:
        value = str(value)
    if not isinstance(value, str):
        return None
    value = value.strip()
    try:
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            return "iso_date", date.fromisoformat(value)
        if re.match(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}[T ]", value):
            return "timestamp", datetime.fromisoformat(value).date()
        if re.fullmatch(r"[0-9]{2}\.[0-9]{2}\.[0-9]{4}", value):
            return "dotted_date", datetime.strptime(value, "%d.%m.%Y").date()
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}", value):
            return "month", date.fromisoformat(value + "-01")
        if compact and re.fullmatch(r"[0-9]{8}", value):
            return "compact_date", date.fromisoformat(value)
    except ValueError:
        return None
    return None


def cadence_for(dates, encodings):
    if len(dates) < 3:
        return None
    if encodings == {"month"}:
        return "monthly_period"
    months = {value.year * 12 + value.month for value in dates}
    if len(months) != len(dates) or not all(value.day == monthrange(value.year, value.month)[1] for value in dates):
        return None
    ordered = sorted(months)
    gaps = {right - left for left, right in zip(ordered, ordered[1:])}
    if len(gaps) != 1:
        return "period_end"
    return {1: "month_end", 3: "quarter_end", 12: "year_end"}.get(next(iter(gaps)), "period_end")


def describe_temporal(columns, proposals=None):
    result = []
    for column, normalized, data_type, category, values in columns:
        role = TIME_ROLES.get(normalized)
        inferred = role is None and column in (proposals or {})
        role = role or (proposals or {}).get(column, "unassigned")
        if category not in {"text", "numeric", "date"}:
            continue
        non_null = [value for value in values if value is not None]
        parsed = [item for value in non_null
                  if (item := parse_observed_date(value, compact=role != "unassigned")) is not None]
        if role == "unassigned" and category != "date" and (not non_null or len(parsed) / len(non_null) < 0.9):
            continue
        encodings = {encoding for encoding, _ in parsed}
        dates = {value for _, value in parsed}
        complete = bool(parsed) and len(parsed) == len(non_null)
        # A timestamp has no single business-day conversion until the source time zone is specified.
        sql_date = data_type.casefold() == "date" and encodings <= {"date", "iso_date"}
        iso_text = category == "text" and encodings == {"iso_date"}
        history_supported = complete and (sql_date or iso_text)
        result.append({
            "column": column, "role": role, "formats": sorted(encodings),
            "parsed": len(parsed), "observed": len(non_null),
            "cadence": cadence_for(dates, encodings) if complete else None, "history_supported": history_supported,
            "inferred": inferred,
        })
    reporting = [field for field in result if field["role"] == "reporting"]
    suggested = None
    if len(reporting) == 1 and reporting[0]["history_supported"] and not reporting[0]["inferred"]:
        status = "suggested"
        suggested = reporting[0]["column"]
    elif len(reporting) > 1:
        status = "multiple_cutoffs"
    elif reporting and reporting[0]["inferred"]:
        status = "needs_confirmation"
    elif reporting:
        status = "needs_conversion"
    else:
        status = "needs_role"
    return {"columns": result, "status": status, "suggested_history_column": suggested}
