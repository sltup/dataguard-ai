"""Age open financial obligations against their explicit reporting dates."""

import re
from collections import Counter, defaultdict
from decimal import Decimal, localcontext

from .column_roles import name_parts
from .mart_time import parse_observed_date


ALIASES = {
    "snapshot": ("snapshot_date", "report_date", "as_of_date", "дата_среза", "отчетная_дата", "дата_отчета"),
    "counterparty": ("counterparty", "counterparty_name", "контрагент", "наименование_контрагента"),
    "obligation": ("obligation_id", "invoice_id", "идентификатор_обязательства", "ид_обязательства"),
    "direction": ("debt_type", "debt_direction", "вид_задолженности", "тип_задолженности"),
    "due": ("due_date", "payment_due_date", "срок_оплаты", "дата_оплаты_по_договору"),
    "balance": ("outstanding_balance", "open_balance", "debt_balance", "остаток_задолженности", "сумма_задолженности"),
    "currency": ("currency", "currency_code", "ccy", "валюта", "код_валюты"),
}
ROLES = {name: role for role, names in ALIASES.items() for name in names}
DIRECTIONS = {"receivable": "receivable", "дебиторская": "receivable", "дз": "receivable",
              "payable": "payable", "кредиторская": "payable", "кз": "payable"}
REQUIRED = set(ALIASES) - {"currency"}


def debt_fields(columns):
    bindings = {}
    for pos, (name, _) in enumerate(columns):
        token, _ = name_parts(name)
        role = ROLES.get(token)
        if role:
            if role in bindings:
                return None
            bindings[role] = pos
        elif ROLES.get(re.sub(r"_\d+$", "", token)):
            # The workbook importer suffixes duplicate labels.
            return None
    return bindings if REQUIRED <= bindings.keys() else None


def day(value):
    observed = parse_observed_date(value, compact=True)
    return observed[1] if observed and observed[0] != "month" else None


def age_bucket(days_late):
    if days_late <= 0:
        return 0
    if days_late <= 30:
        return 1
    if days_late <= 60:
        return 2
    if days_late <= 90:
        return 3
    return 4


def analyze_debt(data, names, complete, check, *, preview=False):
    from .accounting import identifier, money, money_string

    _, header_currency = name_parts(names["balance"])
    keys, parsed = Counter(), []
    for row in data:
        cutoff, due = day(row["snapshot"]), day(row["due"])
        currency, kind = row["currency"], DIRECTIONS.get(identifier(row["direction"]).casefold())
        counterparty, obligation = identifier(row["counterparty"]), identifier(row["obligation"])
        balance = money(row["balance"])
        if cutoff and currency and kind and 0 < len(counterparty) <= 160 and 0 < len(obligation) <= 160:
            key = (cutoff, currency, kind, counterparty, obligation)
            keys[key] += 1
            if due and balance is not None and balance >= 0 and header_currency in (None, currency):
                parsed.append((key, due, balance))
    invalid = len(data) - len(parsed)
    duplicates = sum(count > 1 for count in keys.values())
    excluded = len(data) - sum(keys[key] == 1 for key, _, _ in parsed)
    check("debt_inputs", "Некорректные даты, остатки или реквизиты обязательства",
          names, len(data), invalid)
    check("debt_duplicate", "Повтор обязательства в одном срезе",
          ("snapshot", "currency", "direction", "counterparty", "obligation"),
          len(keys) if complete else 0, duplicates if complete else 0)
    output = {"groups": [], "excluded": excluded, "group_count": 0}
    if not complete or invalid or duplicates:
        return {"debt": output}

    if preview:
        index = defaultdict(dict)
        for key, due, balance in parsed:
            index[key[:3]][key[3:]] = (due, balance)
        output["groups"] = index
        return {"debt": output}

    groups = {}
    with localcontext() as context:
        context.prec = 64
        for key, due, balance in parsed:
            cutoff, currency, kind, counterparty, _ = key
            group = groups.setdefault((cutoff, currency, kind), {
                "buckets": [Decimal(0)] * 5, "open_count": 0, "counterparties": defaultdict(lambda: [Decimal(0), Decimal(0)])
            })
            bucket = age_bucket((cutoff-due).days)
            group["buckets"][bucket] += balance
            if balance:
                group["open_count"] += 1
                totals = group["counterparties"][counterparty]
                totals[0] += balance
                if bucket:
                    totals[1] += balance
        output["group_count"] = len(groups)
        for (cutoff, currency, kind), group in sorted(groups.items(), reverse=True)[:120]:
            amounts = group["buckets"]
            top = sorted(group["counterparties"].items(),
                         key=lambda item: (-item[1][1], -item[1][0], item[0]))[:10]
            output["groups"].append({
                "date": cutoff.isoformat(), "currency": currency, "kind": kind,
                "balance": money_string(sum(amounts)), "overdue": money_string(sum(amounts[1:])),
                "open_count": group["open_count"], "buckets": [money_string(value) for value in amounts],
                "counterparties": [{"name": name, "balance": money_string(total), "overdue": money_string(overdue)}
                                    for name, (total, overdue) in top],
            })
    return {"debt": output}
