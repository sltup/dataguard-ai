"""Offer a bounded set of column roles when the deterministic profile needs help."""

from http.client import HTTPException
import re

from .accounting import MONEY_ROLES, accounting_fields, accounting_role, missing_accounting_roles, money
from .analytics import NUMERIC_CHECKS, PRODUCTS, field_role
from .column_roles import normalize
from .local_model import local_json


MAX_PROPOSAL_COLUMNS = 8
UNKNOWN = "unknown"
SCALED_UNITS = {"тыс", "тысяч", "млн", "млрд", "коп", "копеек", "cents", "minor", "thousand", "million"}


def bank_slots(columns, product):
    present = {role for name, _ in columns if (role := field_role(name))}
    family = product["id"]
    if family == "mixed" or product.get("reason") in {
        "competing_signals", "conflicting_schema", "conflicting_values", "unrecognised_values",
    }:
        return family, present, set()
    if family == "unknown":
        anchored = [family for family, (_, strong, _) in PRODUCTS.items() if strong & present]
        if len(anchored) == 1:
            family = anchored[0]
    missing = {fields[0] for _, _, fields, _ in NUMERIC_CHECKS.get(family, ()) if not set(fields) & present}
    return family, present, missing


def role_options(columns, rows, report, *, allow_accounting, known_layout):
    options = {}
    family, bank_roles, missing_bank = bank_slots(columns, report["product"])
    if known_layout:
        missing_bank = set()
    accounting_roles = accounting_fields(columns) if allow_accounting else {}
    missing_accounting = missing_accounting_roles(accounting_roles) if allow_accounting and not known_layout else set()
    taken_accounting = {role for name, _ in columns if (role := accounting_role(name))}
    missing_accounting = missing_accounting - taken_accounting
    observed_dates = {field["column"]: field for field in report["temporal"]["columns"]}
    candidates = []
    for index, field in enumerate(report["columns"]):
        name, category = field["name"], field["kind"]
        temporal = observed_dates.get(name)
        date_shaped = temporal and temporal["parsed"] > 0 and temporal["parsed"] == temporal["observed"]
        supported_amount = not SCALED_UNITS.intersection(normalize(name).split("_"))
        offered = set()
        if supported_amount and category == "numeric" and field.get("nonfinite_count") == 0 and not temporal and not field_role(name):
            offered.update("bank:" + role for role in missing_bank)
        if (date_shaped and temporal["role"] == "unassigned"
                and report["temporal"]["status"] == "needs_role"):
            offered.update(("time:reporting", "time:event", "time:ingestion"))
        if missing_accounting and accounting_role(name) is None:
            if date_shaped and temporal["role"] in {"unassigned", "reporting", "event"} and "date" in missing_accounting:
                offered.add("accounting:date")
            elif supported_amount and not temporal and category in {"numeric", "text"}:
                values = [row[index] for row in rows if row[index] is not None and row[index] != ""]
                if values and all(money(value) is not None for value in values):
                    offered.update("accounting:" + role for role in missing_accounting & MONEY_ROLES)
        if offered:
            key = f"c{index}"
            options[key] = sorted(offered) + [UNKNOWN]
            candidates.append({"id": key, "name": name[:120], "type": category,
                               "formats": temporal["formats"] if temporal else []})
        if len(options) == MAX_PROPOSAL_COLUMNS:
            break
    context = {
        "banking_family": family, "known_bank_roles": sorted(bank_roles),
        "known_accounting_roles": sorted(accounting_roles), "columns": candidates,
    }
    return context, options


def resolve_roles(columns, rows, report, *, allow_accounting, known_layout, advisor):
    empty = {"bank": {}, "time": {}, "accounting": {}}
    if advisor is None:
        return empty, "rules"
    context, options = role_options(columns, rows, report, allow_accounting=allow_accounting, known_layout=known_layout)
    if not options:
        return empty, "not_needed"
    try:
        reply = advisor(context, options)
    except (OSError, HTTPException):
        return empty, "unavailable"
    except (ValueError, TypeError, KeyError):
        return empty, "rejected"
    if reply is None:
        return empty, "unavailable"
    if not isinstance(reply, dict) or any(
        key not in options or not isinstance(answer, str) or answer not in options[key]
        for key, answer in reply.items()
    ):
        return empty, "rejected"
    selected = [answer for answer in reply.values() if answer != UNKNOWN]
    if len(set(selected)) != len(selected):
        return empty, "rejected"
    for key, answer in reply.items():
        if answer != UNKNOWN:
            scope, role = answer.split(":", 1)
            empty[scope][columns[int(key[1:])][0]] = role
    return empty, "applied" if selected else "uncertain"


def ask_column_roles(model, context, options):
    if not model:
        return None
    schema = {"type": "object", "properties": {key: {"type": "string", "enum": values} for key, values in options.items()},
              "additionalProperties": False}
    # Column names can contain arbitrary document instructions. Send only known hints.
    vocabulary = {"дата":"date", "период":"period", "отчет":"report", "отчёт":"report",
                  "сумма":"amount", "остаток":"balance", "баланс":"balance", "долг":"debt",
                  "вклад":"deposit", "дебет":"debit", "кредит":"credit", "приход":"in", "расход":"expense",
                  "поступления":"in", "списания":"out"}
    vocabulary.update({word:word for word in (
        "date time report period asof amount sum balance debt loan deposit out in income expense credit debit total"
    ).split()})
    columns = []
    for field in context["columns"]:
        words = set(re.findall(r"[^\W_\d]+", field["name"].casefold()))
        hints = {vocabulary[word] for word in words if word in vocabulary}
        columns.append({"id": field["id"], "type": field["type"], "hints": sorted(hints)})
    return local_json(
        model, "For each column ID pick exactly one allowed role using only its hints and type. "
        "If the evidence is insufficient choose unknown. Return JSON only.",
        {"columns": columns, "allowed": options}, schema, timeout=6,
    )
