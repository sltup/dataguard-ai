"""Independent aggregate checks, sharing per-owner and coordinator slots with analysis."""

import json
import os
import sqlite3
import time
from datetime import datetime, timezone
from threading import Thread

from . import custom_rules
from .monitoring import transition
from .relational import SourceInputError
from .table_source import SourceError


class RuleWorker:
    def __init__(self, state, stop, jobs):
        self.state, self.stop, self.jobs = state, stop, jobs
        self.threads = [Thread(target=self.run, name=f"dataguard-rule-{i}", daemon=True) for i in range(2)]
        for thread in self.threads:
            thread.start()

    def run(self):
        while not self.stop.wait(.5):
            try:
                self.check_due()
            except sqlite3.OperationalError:
                continue

    def check_due(self):
        with self.state.transaction() as db:
            db.row_factory = sqlite3.Row
            tasks = db.execute("""SELECT r.*, c.user_id, c.profile FROM custom_rules r
                JOIN connections c ON c.id=r.connection_id WHERE r.enabled=1 AND r.next_at<=?
                ORDER BY r.next_at LIMIT 128""", (time.time(),)).fetchall()
        for task in tasks:
            profile = json.loads(task["profile"])
            with self.jobs.monitor_slot(task["user_id"], profile, task["connection_id"]) as acquired:
                if acquired:
                    self.check(task, profile)
                    return

    @staticmethod
    def current(db, task):
        return db.execute("""SELECT 1 FROM custom_rules r JOIN connections c ON c.id=r.connection_id
            WHERE token=? AND r.enabled=1 AND r.next_at=? AND c.user_id=? AND c.profile=?""",
            (task["token"], task["next_at"], task["user_id"], task["profile"])).fetchone()

    def check(self, task, profile):
        with self.state.transaction() as db:
            if not self.current(db, task):
                return
        user, token = task["user_id"], task["token"]
        spec = json.loads(task["spec"])
        try:
            password = os.getenv(task["secret_key"]) if task["secret_key"] else ""
            if password is None or (task["secret_key"] and not password):
                raise SourceInputError("Нет секрета для фонового чтения.")
            source = self.state.source_profile(user, profile)
            result = custom_rules.evaluate(source, password, task["table_name"], spec)
        except (SourceInputError, SourceError) as exc:
            result = {"status": "error", "detail": str(exc)}
        except Exception:
            result = {"status": "error", "detail": "Не удалось выполнить проверку. Проверь источник и схему."}
        failed = result["status"] == "error"
        failures = task["failures"] + 1 if failed else 0
        delay = task["interval_seconds"]
        if failed:
            delay = min(86400, delay * 2 ** min(failures, 5))
        unknown = result["status"] in ("unknown", "error")
        conditions = {"rule_unavailable:" + token: unknown}
        if not unknown:
            conditions["rule_breach:" + token] = result["status"] == "breach"
        now = datetime.now(timezone.utc).isoformat()
        evidence = {"rule": spec["summary"], "scope": spec["scope"], "detail": result["detail"]}
        with self.state.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            if not self.current(db, task):
                return
            issues = transition(db, user, task["connection_id"], task["table_name"], now,
                                {"active_issues": json.loads(task["issues"])}, conditions, evidence)
            db.execute("""UPDATE custom_rules SET next_at=?, failures=?, checked_at=?, status=?, detail=?, issues=?
                       WHERE token=?""", (time.time()+delay, failures, now, result["status"], result["detail"],
                                          json.dumps(issues), token))
