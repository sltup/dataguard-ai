"""Scheduled observations and durable incident transitions for workspace views."""

import hashlib
import json
import os
import sqlite3
import time
from threading import Thread

from .table_source import profile_table


MIN_INTERVAL = 5
MAX_INTERVAL = 86400
LABELS = {
    "schema_changed": "Изменилась схема витрины",
    "empty_mart": "Витрина опустела",
    "accounting_findings": "Бухгалтерская проверка выявила нарушения",
    "source_unavailable": "Источник недоступен для мониторинга",
}


def observation_conditions(snapshot, before):
    baseline = before.get("baseline_schema")
    if baseline is None:
        baseline = before.get("schema")
    if baseline is None:
        baseline = snapshot["schema"]
    snapshot["baseline_schema"] = baseline
    expected_rows = before.get("has_had_rows", before.get("sample_has_rows", bool(before.get("row_count"))))
    snapshot["has_had_rows"] = expected_rows or snapshot["sample_has_rows"]
    conditions = {"source_unavailable": False}
    if baseline is not None and snapshot["schema"] is not None:
        conditions["schema_changed"] = snapshot["schema"] != baseline
    if snapshot["row_count"] is not None:
        conditions["empty_mart"] = expected_rows and snapshot["row_count"] == 0
    if snapshot["accounting_findings"] is not None:
        conditions["accounting_findings"] = any(snapshot["accounting_findings"].values())
    return conditions


def transition(db, owner, connection_id, table, at, before, conditions):
    active = set(before.get("active_issues", ()))
    for code, detected in conditions.items():
        if detected == (code in active):
            continue
        if detected:
            active.add(code)
        else:
            active.remove(code)
        db.execute("""
            INSERT INTO monitor_incidents (user_id, connection_id, table_name, observed_at, code, status)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (owner, connection_id, table, at, code, "opened" if detected else "resolved"))
    return sorted(active)


def credential_key(connection_id, owner, stored_profile):
    fingerprint = hashlib.sha256(f"{owner}:{stored_profile}".encode()).hexdigest()[:16].upper()
    return f"DATAGUARD_MONITOR_PASSWORD_{connection_id}_{fingerprint}"


class MonitorWorker:
    def __init__(self, state, stop):
        self.state = state
        self.stop = stop
        self.thread = Thread(target=self.run, name="dataguard-monitor", daemon=True)
        self.thread.start()

    def run(self):
        while not self.stop.wait(0.35):
            try:
                self.check_due()
            except sqlite3.OperationalError:
                continue

    def check_due(self):
        with self.state.transaction() as db:
            task = db.execute("""
                SELECT c.user_id, u.username, s.connection_id, s.table_name, s.sample_limit,
                       s.requires_secret, c.profile
                FROM mart_watch_settings s JOIN connections c ON c.id = s.connection_id
                JOIN users u ON u.id = c.user_id
                WHERE s.next_at <= ? ORDER BY s.next_at, s.connection_id, s.table_name LIMIT 1
            """, (time.time(),)).fetchone()
        if task is None:
            return
        owner, username, connection_id, table, limit, requires_secret, stored_profile = task
        password = os.environ.get(credential_key(connection_id, owner, stored_profile), "")
        try:
            if requires_secret and not password:
                return
            profile = self.state.source_profile(owner, json.loads(stored_profile))
            if profile["engine"] == "sqlite":
                profile["_owner"] = username
            report = profile_table(profile, password, table, limit)
            self.state.observe_mart(owner, connection_id, table, report, register=False, scheduled_source=stored_profile)
        except Exception:
            self.state.monitor_failed(owner, connection_id, table, stored_profile)
        finally:
            with self.state.transaction() as db:
                db.execute("""
                    UPDATE mart_watch_settings SET next_at = ? + interval_seconds
                    WHERE connection_id = ? AND table_name = ?
                      AND EXISTS (SELECT 1 FROM connections c WHERE c.id = ? AND c.user_id = ? AND c.profile = ?)
                """, (time.time(), connection_id, table, connection_id, owner, stored_profile))
