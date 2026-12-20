"""Read-only comparison of two bounded imports. No agent or remote calls."""

from collections import defaultdict
from contextlib import closing
from decimal import Decimal, localcontext

from .accounting import analyze_sheet, detect_sheet, money_string
from .excel_source import open_sandbox, quoted


def budget_index(db, table, layout, columns):
    rows = db.execute("SELECT * FROM " + quoted(table)).fetchall()
    report = analyze_sheet(layout, columns, rows, complete=True, budget_limit=None)["budget"]
    lines = {(i["month"], i["currency"], i["kind"], i["department"], i["item"]):
             (i["plan"], i["actual"], i["tolerance_pct"], i["status"]) for i in report["items"]}
    return lines, report["excluded"]


def budget_diff(before, after):
    old, excluded_old = before
    new, excluded_new = after
    if excluded_old or excluded_new:
        return {"excluded_before": excluded_old, "excluded_after": excluded_new}
    added, removed = new.keys() - old.keys(), old.keys() - new.keys()
    shared = new.keys() & old.keys()
    changed = [key for key in shared if old[key] != new[key]]
    totals = defaultdict(lambda: [Decimal(0), Decimal(0)])
    with localcontext() as ctx:
        ctx.prec = 64
        for key in changed:
            group = totals[key[:3]]
            for index in (0, 1):
                group[index] += Decimal(new[key][index]) - Decimal(old[key][index])
        groups = [dict(month=m, currency=c, kind=k, plan_delta=money_string(plan), actual_delta=money_string(actual))
                  for (m, c, k), (plan, actual) in sorted(totals.items(), reverse=True)]
    examples = []
    for action, keys in (("removed", removed), ("added", added), ("changed", changed)):
        for key in sorted(keys)[:4]:
            month, currency, kind, department, item = key
            examples.append(dict(action=action, month=month, currency=currency, kind=kind,
                                 department=department, item=item, before=old.get(key), after=new.get(key)))
    return dict(matched=len(shared), added=len(added), removed=len(removed), changed=len(changed),
                new_breaches=sum(line[3] == "breach" and (k not in old or old[k][3] != "breach")
                                 for k, line in new.items()),
                cleared=sum(old[k][3] == "breach" and new[k][3] == "within" for k in changed),
                groups=groups[:12], total_groups=len(groups), examples=examples)


def compare_files(previous, path, sheets):
    prior = {sheet["table"]: sheet["rows"] for sheet in previous["sheets"]}
    result = []
    with closing(open_sandbox(previous["_sandbox_path"], read_only=True)) as old, \
            closing(open_sandbox(str(path), read_only=True)) as new:
        for sheet in sheets:
            table = sheet["table"]
            entry = dict(table=table, before=prior[table], after=sheet["rows"])
            columns = [(name, "") for name in sheet["headers"]]
            layout = detect_sheet(columns)
            if layout and layout.mode == "budget":
                entry["budget"] = budget_diff(budget_index(old, table, layout, columns),
                                              budget_index(new, table, layout, columns))
            elif layout and layout.mode == "sales":
                entry["sales"] = sales_diff(sales_index(old, table, layout, columns),
                                            sales_index(new, table, layout, columns))
            result.append(entry)
    return {"sheets": result}


def sales_index(db, table, layout, columns):
    rows = db.execute("SELECT * FROM " + quoted(table)).fetchall()
    report = analyze_sheet(layout, columns, rows, complete=True, sales_preview=True)
    return report["sales"], sum(check["violations"] for check in report["checks"])


def sales_diff(before, after):
    old, errors_before = before
    new, errors_after = after
    if errors_before or errors_after:
        return dict(errors_before=errors_before, errors_after=errors_after)
    groups = []
    matched = added = removed = 0

    def margin(profit, revenue):
        if revenue > 0:
            return money_string((profit * 100 / revenue).quantize(Decimal("0.01")))
        return None

    with localcontext() as ctx:
        ctx.prec = 64
        for period in sorted(old.keys() | new.keys(), reverse=True):
            a, b = old.get(period, {}), new.get(period, {})
            common = a.keys() & b.keys()
            extra, lost = b.keys() - a.keys(), a.keys() - b.keys()
            matched += len(common)
            added += len(extra)
            removed += len(lost)
            if a == b:
                continue
            month, currency = period
            group = dict(month=month.isoformat()[:7], currency=currency, added=sorted(extra)[:4],
                         removed=sorted(lost)[:4], revenue_delta=None, profit_delta=None,
                         margin_before=None, margin_after=None, drivers=[])
            if common:
                def totals(lines):
                    return tuple(sum(lines[k][i] for k in common) for i in (0, 1))
                rev_a, profit_a = totals(a)
                rev_b, profit_b = totals(b)
                changes = {k: b[k][1] - a[k][1] for k in common if b[k][1] != a[k][1]}
                top = sorted(changes, key=lambda k: (-abs(changes[k]), k))[:3]
                group.update(revenue_delta=money_string(rev_b-rev_a), profit_delta=money_string(profit_b-profit_a),
                             margin_before=margin(profit_a, rev_a), margin_after=margin(profit_b, rev_b),
                             drivers=[dict(name=k, change=money_string(changes[k])) for k in top])
            groups.append(group)
    return dict(matched=matched, added=added, removed=removed, total_groups=len(groups), groups=groups[:12])
