"""Plan changes on the disposable import and validate the resulting sheet."""

from collections import Counter
from contextlib import closing
from hashlib import sha256

from .accounting import MONEY_ROLES, currency_code, detect_sheet, identifier
from .column_roles import BASE_CURRENCY, name_parts
from .excel_source import open_sandbox, quoted
from .file_preview import compare_files
from .journal_repair import propose as journal_proposal


def currency_target(sheet):
    headers = sheet["headers"]
    layout = detect_sheet([(name, "") for name in headers])
    fields = layout.fields
    if "currency" not in fields:
        return None
    codes = {role: name_parts(headers[i])[1] for role, i in fields.items() if role in MONEY_ROLES}
    explicit = set(codes.values()) - {None}
    if not explicit:
        return BASE_CURRENCY, "default", fields["currency"]
    required = ("inflow", "outflow") if layout.mode == "in_out" else ("cash_amount",)
    if len(explicit) != 1 or not all(codes[role] for role in required):
        return None
    return explicit.pop(), "headers", fields["currency"]


def fill_currency(path, sheet, code, position):
    table = quoted(sheet["table"])
    if any(name.casefold() == "rowid" for name in sheet["headers"]):
        return 0
    column = quoted(sheet["headers"][position])
    with closing(open_sandbox(str(path), read_only=False)) as db:
        cursor = db.execute(f"SELECT rowid, * FROM {table}")
        dtype = str(cursor.description[position + 1][1])
        if dtype != "VARCHAR" and not (dtype == "BIGINT" and code == "RUB"):
            return 0
        value = code if dtype == "VARCHAR" else 643
        blank, expected = [], Counter()
        for rowid, *cells in cursor.fetchall():
            if not identifier(cells[position]):
                blank.append(rowid)
                cells[position] = value
            elif currency_code(cells[position]) != code:
                return 0
            expected[tuple(cells)] += 1
        if not blank:
            return 0
        db.execute(f"UPDATE {table} SET {column}=? WHERE rowid IN (SELECT unnest(?))", [value, blank])
        if expected != Counter(db.execute(f"SELECT * FROM {table}").fetchall()):
            return 0
        return len(blank)


def propose(previous, path, sheets, candidate, revision, digest):
    targets = [i for i, s in enumerate(candidate["sheets"])
               if s.get("cashflow", {}).get("reasons_after", {}).get("currency")]
    journals = any(s.get("journal", {}).get("errors_after", {}).get("journal_duplicate_line")
                   for s in candidate["sheets"])
    if journals and not targets:
        return journal_proposal(previous, path, sheets, candidate, revision, digest)
    if journals or len(targets) != 1:
        return None
    index = targets[0]
    sheet = sheets[index]
    target = currency_target(sheet)
    if target is None:
        return None
    code, basis, position = target
    filled = fill_currency(path, sheet, code, position)
    if not filled:
        return None
    result = compare_files(previous, path, sheets)
    if result["sheets"][index]["cashflow"].get("errors_after"):
        return None
    token = sha256(f"cashflow-currency-v1:{revision}:{digest}:{index}:{code}:{filled}".encode()).hexdigest()
    return dict(strategy="cashflow_currency", token=token, table=sheet["table"], filled=filled,
                currency=code, basis=basis, result=result)
