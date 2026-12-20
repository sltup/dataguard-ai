"""One observation per applied repair. Never overwrite the first outcome."""

from .repair_ranking import loss


def record_first_check(db, connection_id, table, passed, violations=None):
    db.execute("""UPDATE repair_history SET first_check=?, observed_loss=?, checked_at=unixepoch()
                  WHERE connection_id=? AND table_name=? AND first_check='pending'""",
               ("passed" if passed else "failed", loss(passed, "journal", violations, 0), connection_id, table))
