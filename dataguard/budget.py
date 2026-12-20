"""Monthly management budgets. Compare only unique, fully identified lines on a complete sheet."""

import hashlib
import json
import re
from collections import Counter, defaultdict
from decimal import Decimal, localcontext

from .column_roles import name_parts
from .mart_time import parse_observed_date


FIELDS = {
    "department": ("department", "cost_center", "cost_centre", "business_unit", "подразделение", "цфо", "центр_затрат"),
    "item": ("budget_item", "expense_item", "line_item", "статья", "статья_бюджета", "статья_бдр"),
    "plan": ("plan", "planned", "budget", "plan_amount", "budget_amount", "план", "бюджет", "сумма_план"),
    "actual": ("actual", "actual_amount", "факт", "сумма_факт", "фактическая_сумма"),
    "direction": ("item_type", "budget_type", "вид_статьи", "тип_статьи", "доход_расход", "тип_бюджета"),
    "tolerance": ("tolerance_pct", "допуск", "допуск_проц", "допуск_в_процентах", "допустимое_отклонение"),
    "period_date": ("период", "period", "month", "budget_month"),
    "currency": ("валюта_отчета",),
}
ROLES = {name: role for role, names in FIELDS.items() for name in names}
REQUIRED = {"department", "item", "plan", "actual"}
DIRECTIONS = {"income": "income", "revenue": "income", "доход": "income", "доходы": "income",
              "выручка": "income", "expense": "expense", "expenses": "expense", "cost": "expense",
              "расход": "expense", "расходы": "expense", "затраты": "expense"}


def budget_fields(columns, accounting_role):
    bindings = {}
    repeated = set()
    for pos, (name, _) in enumerate(columns):
        token = name_parts(name)[0]
        role = ROLES.get(token) or accounting_role(name)
        if role not in {*FIELDS, "date"}:
            # Imports disambiguate identical column labels with _2, _3, ...
            base = re.sub(r"_\d+$", "", token)
            if base != token and (ROLES.get(base) or accounting_role(base)) in {*FIELDS, "date"}:
                return None
            continue
        if role in bindings:
            repeated.add(role)
        bindings[role] = pos
    if repeated or not REQUIRED <= bindings.keys():
        return None
    if "period_date" in bindings:
        bindings["date"] = bindings.pop("period_date")
    return bindings if "date" in bindings else None


def analyze_budget(data, names, complete, check, *, limit=120):
    from .accounting import identifier, money, money_string

    headers = {ccy for key in ("plan", "actual") if (ccy := name_parts(names[key])[1])}
    parsed, counts = [], Counter()
    for row in data:
        period = parse_observed_date(row["date"], compact=True)
        department, item = identifier(row["department"]), identifier(row["item"])
        kind = DIRECTIONS.get(identifier(row.get("direction")).casefold(), "unknown")
        currency = row["currency"]
        key = None
        if (period and department and item and currency and len(department) <= 160 and len(item) <= 160
                and (not headers or headers == {currency})):
            key = (period[1].isoformat()[:7], currency, kind, department, item)
            counts[key] += 1
        raw = identifier(row.get("tolerance"))
        tolerance = money(raw.removesuffix("%").strip()) if raw else Decimal(0)
        plan, actual = money(row["plan"]), money(row["actual"])
        if key and all(n is not None and n >= 0 for n in (plan, actual, tolerance)):
            parsed.append((key, plan, actual, tolerance))
    check("budget_inputs", "Неполные или некорректные строки бюджета", names, len(data), len(data) - len(parsed))
    check("budget_duplicate", "Повтор статьи по подразделению за месяц",
          ("date", "currency", "direction", "department", "item"),
          len(counts) if complete else 0, sum(n > 1 for n in counts.values()) if complete else 0)

    items, totals, coverage = [], defaultdict(lambda: [Decimal(0), Decimal(0), 0]), {}
    with localcontext() as ctx:
        ctx.prec = 64
        for key, plan, actual, tolerance in parsed:
            if not complete or counts[key] != 1:
                continue
            month, currency, kind, department, item = key
            delta = actual - plan
            pct = (delta * 100 / plan).quantize(Decimal("0.01")) if plan else None
            status = "unknown"
            if kind != "unknown":
                adverse = delta if kind == "expense" else -delta
                breach = adverse * 100 > plan * tolerance
                status = "breach" if breach else "within"
                token = hashlib.sha256(json.dumps(key, ensure_ascii=False).encode()).hexdigest()
                coverage[token] = breach
            group = totals[key[:3]]
            group[0] += plan
            group[1] += actual
            group[2] += status == "breach"
            items.append(dict(month=month, currency=currency, kind=kind, department=department, item=item,
                              plan=money_string(plan), actual=money_string(actual), variance=money_string(delta),
                              variance_pct=money_string(pct) if pct is not None else None,
                              tolerance_pct=money_string(tolerance), status=status))
        periods = [dict(month=m, currency=c, kind=k, plan=money_string(plan), actual=money_string(actual),
                        variance=money_string(actual-plan), breaches=breaches)
                   for (m, c, k), (plan, actual, breaches) in sorted(totals.items(), reverse=True)]
        results = []
        # A partial ledger must not be presented as the company's overall result.
        if len(coverage) == len(data):
            for month, currency, kind in sorted(totals, reverse=True):
                expenses = totals.get((month, currency, "expense"))
                if kind != "income" or not expenses:
                    continue
                revenue = totals[month, currency, kind]
                plan, actual = revenue[0] - expenses[0], revenue[1] - expenses[1]
                results.append(dict(month=month, currency=currency, plan=money_string(plan),
                                    actual=money_string(actual), variance=money_string(actual-plan)))
    failures = sum(coverage.values())
    check("budget_variance", "Перерасход или недобор доходов сверх допуска",
          ("plan", "actual", "direction", "tolerance"), len(coverage), failures)
    items.sort(key=lambda i: (i["status"] == "breach", i["month"], abs(Decimal(i["variance"]))), reverse=True)
    return {"budget": {"items": items[:limit], "totals": periods[:120], "results": results[:120], "total_groups": len(periods),
                       "included": len(items), "excluded": len(data)-len(items),
                       "unclassified": len(items)-len(coverage), "breaches": failures},
            "_budget_coverage": coverage}
