"""Plan and verify a single, explicit correction on a disposable DuckDB import."""

from collections import Counter
from contextlib import closing
from hashlib import sha256

from .accounting import detect_sheet, identifier
from .excel_source import open_sandbox, quoted
from .file_preview import compare_files


def propose(previous, path, sheets, candidate, revision, digest):
    targets = [i for i, sheet in enumerate(candidate["sheets"])
               if sheet.get("journal", {}).get("errors_after", {}).get("journal_duplicate_line")]
    if len(targets) != 1:
        return None
    index = targets[0]
    if candidate["sheets"][index]["journal"].get("manual_review"):
        return None
    sheet = sheets[index]
    columns = [(name, "") for name in sheet["headers"]]
    fields = detect_sheet(columns).fields
    if not {"date", "document", "line"} <= fields.keys() or any(name.casefold() == "rowid" for name, _ in columns):
        return None
    table = quoted(sheet["table"])
    # Only the temporary candidate is opened for writing, never the active connection.
    with closing(open_sandbox(str(path), read_only=False)) as db:
        seen, redundant, examples = set(), [], Counter()
        for rowid, *cells in db.execute(f"SELECT rowid, * FROM {table} ORDER BY rowid").fetchall():
            row = tuple(cells)
            if row in seen:
                document, line = (identifier(row[fields[key]]) for key in ("document", "line"))
                if not document or not line:
                    return None
                redundant.append(rowid)
                examples[(document, line)] += 1
            seen.add(row)
        if not redundant:
            return None
        db.execute(f"DELETE FROM {table} WHERE rowid IN (SELECT unnest(?))", [redundant])
        remaining = sheet["rows"] - len(redundant)
        # Compare every imported field, including ones outside the accounting layout.
        for retained in db.execute(f"SELECT * FROM {table}").fetchall():
            if retained not in seen:
                return None
            seen.remove(retained)
        if seen:
            return None
    sheet["rows"] = remaining
    result = compare_files(previous, path, sheets)
    if result["sheets"][index]["journal"].get("errors_after"):
        return None
    token = sha256(f"journal-dedup-v1:{revision}:{digest}:{index}:{redundant}".encode()).hexdigest()
    return dict(strategy="journal_dedup", token=token, table=sheet["table"], removed=len(redundant), result=result,
                examples=[dict(document=doc, line=line, removed=n) for (doc, line), n in list(examples.items())[:5]])
