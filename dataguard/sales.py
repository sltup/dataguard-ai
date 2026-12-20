"""Monthly sales and gross profit by product group in a single company export."""

import re
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal, localcontext

from .column_roles import name_parts
from .mart_time import parse_observed_date


ALIASES = {
    "period": ("месяц", "период", "отчетный_месяц", "report_month", "month", "отчетная_дата", "report_date"),
    "category": ("группа_продукции", "номенклатурная_группа", "товарная_группа", "product_group"),
    "revenue": ("выручка", "выручка_без_ндс", "revenue", "net_revenue"),
    "cost": ("себестоимость", "себестоимость_продаж", "cogs", "cost_of_sales"),
    "profit": ("валовая_прибыль", "gross_profit"),
    "currency": ("валюта", "код_валюты", "currency", "currency_code", "ccy"),
}
ROLES = {name: role for role, labels in ALIASES.items() for name in labels}


def sales_fields(columns):
    fields = {}
    for index, (name, _) in enumerate(columns):
        token, _ = name_parts(name)
        role = ROLES.get(token)
        if role:
            if role in fields:
                return None
            fields[role] = index
        elif re.sub(r"_\d+$", "", token) in ROLES:
            return None
    if {"period", "category", "revenue", "cost"} <= fields.keys():
        return fields


def analyze_sales(data, names, complete, check, *, preview=False):
    from .accounting import identifier, money, money_string

    currencies = {name_parts(names[k])[1] for k in ("revenue", "cost", "profit") if k in names} - {None}
    periods = defaultdict(dict)
    counts = Counter()
    invalid = mismatches = 0
    with localcontext() as ctx:
        ctx.prec = 64
        for row in data:
            observed = parse_observed_date(row["period"], compact=True)
            category = identifier(row["category"])
            currency = row["currency"]
            revenue, cost = money(row["revenue"]), money(row["cost"])
            reported = money(row.get("profit"))
            if (not observed or not 0 < len(category) <= 160 or not currency
                    or currencies and currencies != {currency} or revenue is None or cost is None
                    or "profit" in names and reported is None):
                invalid += 1
                continue
            month = observed[1].replace(day=1)
            counts[month, currency, category] += 1
            profit = revenue - cost
            mismatches += reported is not None and profit != reported
            periods[month, currency][category] = revenue, profit

        duplicates = sum(n > 1 for n in counts.values())
        check("sales_inputs", "Неполные или некорректные данные продаж", names, len(data), invalid)
        check("sales_duplicate", "Повтор группы продукции за месяц", ("period", "category", "currency"),
              len(counts) if complete else 0, duplicates if complete else 0)
        if "profit" in names:
            check("sales_profit", "Валовая прибыль расходится с выручкой за вычетом себестоимости",
                  ("revenue", "cost", "profit"), len(data)-invalid, mismatches)
        if preview:
            return {"sales": periods}
        result = {"periods": [], "period_count": len(periods), "reported": "profit" in names}
        if complete and not (invalid or mismatches or duplicates):
            for month, currency in sorted(periods, reverse=True)[:120]:
                previous = (month - timedelta(days=1)).replace(day=1) if month.year > 1 or month.month > 1 else None
                current = periods[month, currency]
                prior = periods.get((previous, currency))
                revenue = sum(x[0] for x in current.values())
                profit = sum(x[1] for x in current.values())
                item = dict(month=month.isoformat()[:7], currency=currency, revenue=money_string(revenue),
                            cost=money_string(revenue-profit), profit=money_string(profit),
                            margin=money_string((profit*100/revenue).quantize(Decimal("0.01"))) if revenue > 0 else None,
                            revenue_delta=None, profit_delta=None, drivers=[])
                if prior:
                    item["revenue_delta"] = money_string(revenue - sum(x[0] for x in prior.values()))
                    item["profit_delta"] = money_string(profit - sum(x[1] for x in prior.values()))
                    changes = {key: current.get(key, (0, 0))[1] - prior.get(key, (0, 0))[1]
                               for key in current.keys() | prior.keys()}
                    ordered = sorted(changes, key=lambda key: (-abs(changes[key]), key))
                    item["drivers"] = [{"name": key, "change": money_string(changes[key])}
                                       for key in ordered[:10] if changes[key]]
                result["periods"].append(item)
    return {"sales": result}
