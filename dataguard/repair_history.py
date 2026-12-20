"""One observation per applied repair. Never overwrite the first outcome."""

from .repair_ranking import loss


def record_first_check(db, connection_id, table, passed, findings=None):
    row = db.execute("""SELECT strategy FROM repair_history WHERE connection_id=? AND table_name=?
                        AND first_check='pending'""", (connection_id, table)).fetchone()
    if not row:
        return
    required, kind = {"journal_dedup": ("journal_row_inputs", "journal"),
                      "cashflow_currency": ("cashflow_row_inputs", "identifier")}[row[0]]
    findings = findings or {}
    passed = passed and required in findings and not any(findings.values())
    cost = loss(passed, kind, sum(findings.values()), 0)
    db.execute("""UPDATE repair_history SET first_check=?, observed_loss=?, checked_at=unixepoch()
                  WHERE connection_id=? AND table_name=? AND first_check='pending'""",
               ("passed" if passed else "failed", cost, connection_id, table))
