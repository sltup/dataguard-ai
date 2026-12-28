"""Read one authorised DuckDB table using a closed set of operations."""

import re
from contextlib import closing
from dataclasses import dataclass
from datetime import date

from .accounting import MONEY_ROLES, accounting_role, currency_code, money_string
from .agent_memory import project_name
from .column_roles import BASE_CURRENCY, name_parts
from .excel_source import open_sandbox, quoted, text_value


@dataclass(frozen=True)
class Plan:
    operation: str
    argument: str | None = None
    day: date | None = None
    previous: bool = False


def sheet_plan(question):
    """Match the entire question. Never silently omit a condition."""
    text = question.strip().rstrip("?.").strip()
    previous = re.search(r"\s+(?:на том же листе|в той же таблице|там же|on the same sheet|in the same table)$", text, re.I)
    if previous:
        text = text[:previous.start()]
    day = None
    when = re.search(r"\s+(?:за|on|for) (\d{4}-\d\d-\d\d)$", text, re.I)
    if when:
        try:
            day = date.fromisoformat(when[1])
        except ValueError:
            return None
        text = text[:when.start()]
    if re.fullmatch(r"сколько строк(?: (?:на листе|в таблице))?|число строк|how many rows|count rows", text, re.I):
        return Plan("count", day=day, previous=bool(previous))
    match = re.fullmatch(r'(найди|найти|сумма по|сумма|find|sum of|sum)\s+(?:«([^«»]+)»|"([^"]+)"|“([^“”]+)”)', text, re.I)
    if match:
        operation = "find" if match[1].casefold().startswith(("най","find")) else "sum"
        return Plan(operation, match[2] or match[3] or match[4], day, bool(previous))
    return None


def totals(db, table, columns, name, where, bindings):
    candidates = [field for field in columns if field.casefold() == name.casefold()]
    if len(candidates) != 1:
        return None
    amount = candidates[0]
    currency_fields = [field for field in columns if accounting_role(field) == "currency"]
    if (len(currency_fields) > 1 or accounting_role(amount) not in MONEY_ROLES
            or not columns[amount].startswith(("BIGINT", "DECIMAL("))):
        return None
    unit = name_parts(amount)[1]
    currency = quoted(currency_fields[0]) if currency_fields else "?"
    params = [] if currency_fields else [unit or BASE_CURRENCY]
    groups = db.execute(f"""
        SELECT {currency}, sum({quoted(amount)}), count(*), count({quoted(amount)})
        FROM {quoted(table)} {where} GROUP BY 1 ORDER BY 1 LIMIT 33
    """, params + bindings).fetchall()
    if not groups or len(groups) > 32:
        return None
    values = {}
    for raw, total, rows, filled in groups:
        code = currency_code(raw)
        if not code or (unit and unit != code) or code in values or rows != filled:
            return None
        values[code] = money_string(total)
    summary = f'Сумма по «{amount}» — ' + ", ".join(f"{value} {code}" for code, value in values.items()) + "."
    if not currency_fields and not unit:
        summary += " Валюта не указана, применён RUB."
    return {"summary": summary, "totals": values, "rows": sum(row[2] for row in groups)}


def matches(db, table, columns, argument, where, bindings):
    fields = ", ".join(f"CAST({quoted(key)} AS VARCHAR)" for key in columns)
    condition = "AND" if where else "WHERE"
    hits = db.execute(f"""
        SELECT count(*) OVER (), * FROM {quoted(table)}
        {where} {condition} ? IN ({fields}) LIMIT 5
    """, bindings + [argument]).fetchall()
    rows = hits[0][0] if hits else 0
    records = [dict(zip(columns, map(text_value, hit[1:]), strict=True)) for hit in hits]
    summary = f"Строк с точным совпадением — {rows}."
    if rows > len(records):
        summary += f" Показаны первые {len(records)}."
    return {"rows": rows, "records": records, "summary": summary}


def read_sheet(profile, table, plan):
    import duckdb

    if not plan:
        return None
    try:
        with closing(open_sandbox(profile["_sandbox_path"], read_only=True)) as db:
            columns = dict(db.execute("""
                SELECT column_name, data_type FROM information_schema.columns
                WHERE table_schema='main' AND table_name=? ORDER BY ordinal_position
            """, [table]).fetchall())
            where, bindings = "", []
            if plan.day:
                dates = [key for key in columns if accounting_role(key) in {"date", "period_date"}]
                if len(dates) != 1 or columns[dates[0]] != "DATE":
                    return None
                where, bindings = f"WHERE {quoted(dates[0])} = ?", [plan.day]
            if plan.operation == "count":
                rows = db.execute(f"SELECT count(*) FROM {quoted(table)} {where}", bindings).fetchone()[0]
                result = {"rows": rows, "summary": f"Строк в таблице — {rows}."}
            elif plan.operation == "sum":
                result = totals(db, table, columns, plan.argument, where, bindings)
                if not result:
                    return None
            elif plan.operation == "find":
                result = matches(db, table, columns, plan.argument, where, bindings)
            else:
                return None
            if plan.day:
                result["summary"] += f" Дата отбора — {plan.day.isoformat()}."
    except duckdb.Error:
        return None
    return {"kind": "sheet", "ref": profile["id"], "table": table, "project": project_name(profile),
            "title": f'{profile["label"]} · {table}', "operation": plan.operation, **result}
