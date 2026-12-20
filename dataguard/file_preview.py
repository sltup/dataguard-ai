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
            result.append(entry)
    return {"sheets": result}
