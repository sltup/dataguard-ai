"""Read-only comparison of two bounded imports. No agent or remote calls."""

from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal, localcontext

from .accounting import analyze_sheet, detect_sheet, money_string
from .excel_source import open_sandbox, quoted


def budget_index(db, table, layout, columns):
    rows = db.execute("SELECT * FROM " + quoted(table)).fetchall()
    report = analyze_sheet(layout, columns, rows, complete=True, preview=True)["budget"]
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
            elif layout and layout.mode == "debt":
                entry["debt"] = debt_diff(debt_index(old, table, layout, columns),
                                          debt_index(new, table, layout, columns))
            elif layout and layout.kind == "accounting_cashflow":
                entry["cashflow"] = cashflow_diff(cashflow_index(old, table, layout, columns),
                                                  cashflow_index(new, table, layout, columns))
            elif layout and layout.kind == "accounting_journal":
                entry["journal"] = journal_diff(journal_index(old, table, layout, columns),
                                                journal_index(new, table, layout, columns), layout)
            result.append(entry)
    return {"sheets": result}


def sales_index(db, table, layout, columns):
    rows = db.execute("SELECT * FROM " + quoted(table)).fetchall()
    report = analyze_sheet(layout, columns, rows, complete=True, preview=True)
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


def debt_index(db, table, layout, columns):
    rows = db.execute("SELECT * FROM " + quoted(table)).fetchall()
    return analyze_sheet(layout, columns, rows, complete=True, preview=True)["debt"]


def debt_diff(before, after):
    if before["excluded"] or after["excluded"]:
        return dict(excluded_before=before["excluded"], excluded_after=after["excluded"])
    old, new = before["groups"], after["groups"]
    dates_old = {key[0] for key in old}
    dates_new = {key[0] for key in new}
    shared = dates_old & dates_new
    result = dict(added_dates=sorted(d.isoformat() for d in dates_new - dates_old),
                  removed_dates=sorted(d.isoformat() for d in dates_old - dates_new),
                  shared_dates=len(shared), matched=0, added=0, removed=0, total_groups=0, groups=[])
    for key in sorted(old.keys() | new.keys(), reverse=True):
        cutoff, currency, kind = key
        if cutoff not in shared:
            continue
        a, b = old.get(key, {}), new.get(key, {})
        common = a.keys() & b.keys()
        added, removed = len(b) - len(common), len(a) - len(common)
        result["matched"] += len(common)
        result["added"] += added
        result["removed"] += removed
        if a == b:
            continue
        result["total_groups"] += 1
        if len(result["groups"]) >= 12:
            continue
        group = dict(date=cutoff.isoformat(), currency=currency, kind=kind, added=added, removed=removed,
                     balance_delta=None, overdue_delta=None, due_changes=0, examples=[])
        if common:
            group.update(debt_changes(cutoff, a, b, common))
        result["groups"].append(group)
    return result


def debt_changes(cutoff, old, new, common):
    def overdue(line):
        due, balance = line
        return balance if due < cutoff else Decimal(0)

    changed = [key for key in common if old[key] != new[key]]
    with localcontext() as ctx:
        ctx.prec = 64
        balance = sum((new[k][1] - old[k][1] for k in changed), Decimal(0))
        late = {k: overdue(new[k]) - overdue(old[k]) for k in changed}
        ranked = sorted(changed, key=lambda k: (-abs(late[k]), -abs(new[k][1] - old[k][1]), k))
        examples = [dict(counterparty=k[0], obligation=k[1], due_before=old[k][0].isoformat(),
                         due_after=new[k][0].isoformat(), balance_before=money_string(old[k][1]),
                         balance_after=money_string(new[k][1])) for k in ranked[:3]]
        return dict(balance_delta=money_string(balance), overdue_delta=money_string(sum(late.values())),
                    due_changes=sum(old[k][0] != new[k][0] for k in changed), examples=examples)


def cashflow_index(db, table, layout, columns):
    rows = db.execute("SELECT * FROM " + quoted(table)).fetchall()
    return analyze_sheet(layout, columns, rows, complete=True, preview=True)["accounting"]["periods"]


def cashflow_diff(before, after):
    if before["reasons"] or after["reasons"]:
        return dict(errors_before=sum(before["reasons"].values()), errors_after=sum(after["reasons"].values()),
                    reasons_before=before["reasons"], reasons_after=after["reasons"])
    old, new = before["values"], after["values"]
    common = old.keys() & new.keys()
    added, removed = new.keys() - old.keys(), old.keys() - new.keys()

    def labels(keys):
        return [f"{date} {currency}" for date, currency in sorted(keys, reverse=True)[:6]]

    def deltas(currency, incoming, outgoing):
        return dict(currency=currency, inflow_delta=money_string(incoming), outflow_delta=money_string(outgoing),
                    net_delta=money_string(incoming - outgoing))

    groups = []
    changes = 0
    totals = defaultdict(lambda: [Decimal(0), Decimal(0)])
    with localcontext() as ctx:
        ctx.prec = 64
        for key in sorted(common, reverse=True):
            count_a, count_b = before["counts"][key], after["counts"][key]
            if old[key] == new[key] and count_a == count_b:
                continue
            period, currency = key
            changes += 1
            incoming = new[key][0] - old[key][0]
            outgoing = new[key][1] - old[key][1]
            totals[currency][0] += incoming
            totals[currency][1] += outgoing
            if len(groups) < 12:
                groups.append(dict(period=period, rows_before=count_a, rows_after=count_b,
                                   **deltas(currency, incoming, outgoing)))
        summary = [deltas(c, *totals[c]) for c in sorted(totals)[:12]]
    return dict(matched=len(common), added=labels(added), removed=labels(removed),
                added_count=len(added), removed_count=len(removed), groups=groups, total_groups=changes,
                totals=summary, currency_count=len(totals))


def journal_index(db, table, layout, columns):
    rows = db.execute("SELECT * FROM " + quoted(table)).fetchall()
    report = analyze_sheet(layout, columns, rows, complete=True, preview=True)
    errors = {c["id"]: c["violations"] for c in report["checks"] if c["violations"]}
    return report["accounting"]["periods"], errors


def journal_diff(before, after, layout):
    old, errors_old = before
    new, errors_new = after
    dated = "date" in layout.fields
    documents = layout.mode == "split" or any(row[2] for rows in (old, new) for row in rows)
    if documents:
        for rows, errors in (before, after):
            missing = sum(not row[2] for row in rows)
            if missing:
                errors["missing_document"] = missing
    if errors_old or errors_new:
        result = dict(errors_before=errors_old, errors_after=errors_new)
        if errors_new.get("journal_duplicate_line"):
            result.update(journal_conflicts(old, new))
        return result
    if not documents and not dated:
        return {"basis": "unavailable"}

    dates_a, dates_b = {row[0] for row in old}, {row[0] for row in new}
    shared = dates_a & dates_b

    def aggregate(rows):
        totals = defaultdict(Decimal)
        entries = defaultdict(Counter)
        for day, currency, document, line, dt, kt, debit, credit in rows:
            if day not in shared:
                continue
            key = (day, currency, document) if documents else (day, currency, dt, kt)
            totals[key] += debit
            if documents:
                entries[key][line, dt, kt, debit, credit] += 1
        return totals, entries

    with localcontext() as ctx:
        ctx.prec = 64
        a, rows_a = aggregate(old)
        b, rows_b = aggregate(new)
        common = a.keys() & b.keys()
        added, removed = b.keys() - a.keys(), a.keys() - b.keys()
        changed = {k for k in common if a[k] != b[k] or documents and rows_a[k] != rows_b[k]}
        groups = []
        for key in sorted(changed | added | removed, reverse=True)[:12]:
            action = "changed" if key in common else "added" if key in added else "removed"
            group = dict(date=key[0], currency=key[1], action=action,
                         turnover_before=money_string(a[key]) if key in a else None,
                         turnover_after=money_string(b[key]) if key in b else None,
                         delta=money_string(b[key] - a[key]) if key in common else None)
            if documents:
                group.update(document=key[2], before=posting_examples(rows_a[key] - rows_b[key]),
                             after=posting_examples(rows_b[key] - rows_a[key]))
            else:
                group.update(debit_account=key[2], credit_account=key[3])
            groups.append(group)
    added_dates, removed_dates = dates_b - dates_a, dates_a - dates_b
    return dict(basis="documents" if documents else "accounts", dated=dated, shared_dates=len(shared) if dated else None,
                added_dates=sorted(added_dates, reverse=True)[:6], removed_dates=sorted(removed_dates, reverse=True)[:6],
                added_date_count=len(added_dates), removed_date_count=len(removed_dates),
                matched=len(common), added=len(added), removed=len(removed), changed=len(changed), groups=groups)


def posting_examples(entries):
    return [dict(line=line, debit_account=dt, credit_account=kt, debit=money_string(debit),
                 credit=money_string(credit), count=count)
            for (line, dt, kt, debit, credit), count in sorted(entries.items())[:3]]


def journal_conflicts(old, new):
    """Bound the displayed evidence, but check every affected document before offering a repair."""
    counts = Counter(row[:4] for row in new if row[2] and row[3])
    repeated = {key for key, count in counts.items() if count > 1}
    affected = {key[:3] for key in repeated}
    previous, current = defaultdict(set), defaultdict(set)
    variants = defaultdict(Counter)
    for row in old:
        if row[:3] in affected:
            previous[row[:3]].add(row[3])
    for row in new:
        if row[:3] in affected:
            current[row[:3]].add(row[3])
        if row[:4] in repeated:
            variants[row[:4]][row[3:]] += 1
    missing = {key: previous[key] - current[key] for key in affected}
    manual = any(missing.values()) or any(len(values) > 1 for values in variants.values())
    examples = []
    fields = ("debit_account", "credit_account", "debit", "credit")
    for key in sorted(repeated, key=lambda k: (not missing[k[:3]], len(variants[k]) == 1, k))[:5]:
        date, currency, document, line = key
        values = variants[key]
        differences = [name for i, name in enumerate(fields, 1) if len({v[i] for v in values}) > 1]
        lost = sorted(missing[key[:3]])
        examples.append(dict(document=document, line=line, date=date, currency=currency,
                             missing_lines=lost[:5], missing_count=len(lost), differences=differences,
                             postings=posting_examples(values), variant_count=len(values)))
    return dict(conflict_count=len(repeated), conflicts=examples, manual_review=manual)
