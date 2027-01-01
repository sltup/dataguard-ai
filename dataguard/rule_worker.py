"""Independent aggregate checks, sharing per-owner and coordinator slots with analysis."""

import json
import os
import sqlite3
import time
from datetime import datetime, timezone
from threading import Thread

from . import custom_rules, regulatory_approval
from .monitoring import confirmed_import, transition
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
                    key = self.group(task)
                    group = [t for t in tasks if self.group(t) == key][:custom_rules.MAX_BATCH]
                    self.check(group, profile)
                    return

    @staticmethod
    def group(task):
        spec = json.loads(task["spec"])
        return (task["user_id"], task["connection_id"], task["table_name"], task["secret_key"],
                spec["engine"], spec["day_column"], spec["day"])

    @staticmethod
    def current(db, task):
        return db.execute("""SELECT 1 FROM custom_rules r JOIN connections c ON c.id=r.connection_id
            WHERE token=? AND r.enabled=1 AND r.next_at=? AND r.spec=? AND c.user_id=? AND c.profile=?""",
            (task["token"], task["next_at"], task["spec"], task["user_id"], task["profile"])).fetchone()

    def check(self, group, profile):
        with self.state.transaction() as db:
            group = [task for task in group if self.current(db, task)]
        if not group:
            return
        version = None
        if profile["engine"] == "duckdb":
            version = confirmed_import(self.state.source_profile(group[0]["user_id"], profile))
        if version:
            from .finance_controls import method_current
            pending = []
            with self.state.transaction() as db:
                db.execute("BEGIN IMMEDIATE")
                for task in group:
                    if not self.current(db, task):
                        continue
                    spec = json.loads(task["spec"])
                    if (task["confirmed_input"] == version and method_current(spec)
                            and regulatory_approval.current(db, spec)):
                        db.execute("UPDATE custom_rules SET next_at=? WHERE token=?",
                                   (time.time()+task["interval_seconds"], task["token"]))
                    else:
                        pending.append(task)
            group = pending
            if not group:
                return
        first = group[0]
        specs = [json.loads(task["spec"]) for task in group]
        try:
            key = first["secret_key"]
            password = os.getenv(key) if key else ""
            if key and not password:
                raise SourceInputError("Нет секрета для фонового чтения.")
            source = self.state.source_profile(first["user_id"], profile)
            args = (source, password, first["table_name"])
            if specs[0]["engine"] == "finance":
                from .finance_controls import run
                results = []
                for spec in specs:
                    try:
                        results.append(run(source, first["table_name"], spec))
                    except Exception:
                        # Independent calculations can use different rows and dictionaries.
                        # Neither raw parser errors nor cells may reach incident history.
                        results.append({"status":"error","detail":"Не удалось выполнить расчёт. Проверьте состав регистров."})
            else:
                results = ([custom_rules.evaluate(*args, specs[0])] if len(specs) == 1
                           else custom_rules.evaluate_batch(*args, specs))
        except (SourceInputError, SourceError) as exc:
            results = [{"status": "error", "detail": str(exc)}] * len(group)
        except Exception:
            results = [{"status": "error", "detail": "Не удалось выполнить проверку. Проверь источник и схему."}] * len(group)
        finished = time.time()
        with self.state.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            for task, spec, result in zip(group, specs, results, strict=True):
                if self.current(db, task):
                    if not regulatory_approval.current(db, spec):
                        result = dict(status="unknown", incomplete=True,
                                      detail="Утверждена новая редакция. Проверьте условия и подтвердите замену.")
                    self.save(db, task, spec, result, finished)
                    marker = version if result["status"] in ("pass", "breach", "review") and not result.get("incomplete") else None
                    db.execute("UPDATE custom_rules SET confirmed_input=? WHERE token=?", (marker,task["token"]))

    @staticmethod
    def save(db, task, spec, result, finished):
        user, token = task["user_id"], task["token"]
        failed = result["status"] == "error"
        failures = task["failures"] + 1 if failed else 0
        delay = task["interval_seconds"]
        if failed:
            delay = min(86400, delay * 2 ** min(failures, 5))
        unknown = result["status"] in ("unknown", "error")
        conditions = {"rule_unavailable:" + token: unknown or result.get("incomplete",False)}
        if spec.get("engine") == "finance" and spec.get("form") == "regulatory":
            from .regulatory_monitor import SIGNALS
            # A missing value or preliminary quarter cannot demonstrate recovery.
            for code in SIGNALS:
                detected = code in result.get("signals", ())
                if detected or not (conditions["rule_unavailable:" + token] or result["status"] == "review"):
                    conditions[code+":"+token] = detected
        elif spec.get("engine")=="finance" and spec.get("form") in ("links","reporting","internal"):
            # Missing inputs cannot close an earlier discrepancy, including a one-unit difference.
            for key,code in (("rounding","report_rounding:"),("differences","report_difference:")):
                if result.get(key) or not conditions["rule_unavailable:" + token]:
                    conditions[code+token]=bool(result.get(key))
        elif not unknown:
            conditions["rule_breach:" + token] = result["status"] == "breach"
        now = datetime.fromtimestamp(finished, timezone.utc).isoformat()
        db.execute("""INSERT INTO rule_results(edition,checked_at,status)
                      SELECT e.id,?,? FROM rule_editions e JOIN custom_rules r
                      ON r.rowid=e.rule_id AND e.connection_id=r.connection_id
                      WHERE r.token=? AND e.superseded_at IS NULL""",(now,result["status"],token))
        evidence = {"rule": spec["summary"], "scope": spec["scope"], "detail": result["detail"]}
        issues = transition(db, user, task["connection_id"], task["table_name"], now,
                            {"active_issues": json.loads(task["issues"])}, conditions, evidence)
        db.execute("""UPDATE custom_rules SET next_at=?, failures=?, checked_at=?, status=?, detail=?, issues=?
                   WHERE token=?""", (finished + delay, failures, now, result["status"], result["detail"],
                                      json.dumps(issues), token))
