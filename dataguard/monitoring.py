"""Scheduled observations and durable incident transitions for workspace views."""

import hashlib
import json
import os
import sqlite3
import stat
import time
from threading import Thread

from .table_source import READ_FAILURES, SourceError, profile_table


MIN_INTERVAL = 5
MAX_INTERVAL = 86400
LABELS = {
    "cbr_threshold": "ЦБ РФ · выход за проверяемый порог",
    "cbr_review": "ЦБ РФ · требуется сверка условий",
    "basel_advisory": "Basel · отклонение от ориентира",
    "regulatory_quality": "Резкое изменение показателя · проверьте данные",
    "report_rounding": "Возможное округление на одну единицу отчёта",
    "report_difference": "Расхождение при сверке отчётности",
    "rule_breach": "Нарушено пользовательское правило",
    "rule_unavailable": "Нет результата пользовательской проверки",
    "product_findings": "Отклонение в выборке продукта",
    "schema_changed": "Изменилась схема витрины",
    "empty_mart": "Витрина опустела",
    "accounting_findings": "Финансовая проверка выявила нарушения",
    "budget_variance": "Бюджет за пределами допуска",
    "source_unavailable": "Источник недоступен для мониторинга",
}


def migrate_incidents(db):
    db.execute("BEGIN IMMEDIATE")
    columns = {row[1] for row in db.execute("PRAGMA table_info(monitor_incidents)")}
    if "incident_id" not in columns:
        db.execute("ALTER TABLE monitor_incidents ADD COLUMN incident_id INTEGER")
        db.execute("""
            WITH history AS (
                SELECT id, MAX(CASE WHEN status = 'opened' THEN id END) OVER (
                    PARTITION BY user_id, connection_id, table_name, code ORDER BY id
                ) AS opening
                FROM monitor_incidents
            )
            UPDATE monitor_incidents SET incident_id = COALESCE(
                (SELECT opening FROM history WHERE history.id = monitor_incidents.id), id
            )
        """)
    # Keep the display name for audit. Never infer a live link for an older event from a reusable rowid.
    if "source_id" not in columns:
        db.execute("ALTER TABLE monitor_incidents ADD COLUMN source_id INTEGER REFERENCES connections(id) ON DELETE SET NULL")
        db.execute("ALTER TABLE monitor_incidents ADD COLUMN source_label TEXT")
    if "evidence" not in columns:
        db.execute("ALTER TABLE monitor_incidents ADD COLUMN evidence TEXT")
    db.execute("CREATE INDEX IF NOT EXISTS monitor_incident_timeline ON monitor_incidents(user_id, incident_id, id)")
    db.execute("""
        CREATE INDEX IF NOT EXISTS monitor_incident_openings
        ON monitor_incidents(user_id, connection_id, table_name, code, id) WHERE status = 'opened'
    """)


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
    if snapshot["sample_has_rows"] or snapshot["row_count"] is not None:
        conditions["empty_mart"] = expected_rows and snapshot["row_count"] == 0
    # A missing line, a different month or an unclassified item cannot prove recovery.
    coverage = snapshot.pop("budget_coverage", {})
    pending = set(before.get("budget_open", ()))
    for key, breach in coverage.items():
        if breach:
            pending.add(key)
        else:
            pending.discard(key)
    snapshot["budget_open"] = sorted(pending)
    if coverage:
        conditions["budget_variance"] = bool(pending)
    for kind in ("accounting", "product"):
        code = kind + "_findings"
        checks = kind + "_checks"
        pending_key = kind + "_open_checks"
        outstanding = {}
        if code in before.get("active_issues", ()):
            outstanding.update(before.get(pending_key) or {
                check: 1 for check, count in (before.get(code) or {}).items() if count
            })
        measured = {check["id"]: check for check in snapshot.get(checks, []) if check["evaluated"] > 0}
        failed = {key: check["evaluated"] for key, check in measured.items() if check["violations"]}
        if failed:
            conditions[code] = True
            for key, coverage in failed.items():
                outstanding[key] = max(outstanding.get(key, 0), coverage)
        elif measured and all(key in measured and measured[key]["evaluated"] >= coverage
                              for key, coverage in outstanding.items()):
            # A different LIMIT sample cannot prove a previous anomaly disappeared.
            if kind != "product" or snapshot["row_count"] is not None:
                conditions[code] = False
                outstanding.clear()
        snapshot[pending_key] = outstanding
    return conditions


def observation_evidence(code, detected, snapshot, before):
    if "rule" in snapshot and ":" in code:
        return snapshot
    if code == "source_unavailable":
        evidence = {"source_readable": not detected}
        if attempt := snapshot.get("last_attempt"):
            evidence.update(cause=attempt["cause"], duration_ms=attempt["duration_ms"])
        return evidence
    if code == "budget_variance":
        return {"budget": snapshot["budget_examples"] if detected else [],
                "outstanding": len(snapshot["budget_open"])}
    if code in ("accounting_findings", "product_findings"):
        kind = code.split("_")[0]
        check_ids = set((snapshot if detected else before).get(kind + "_open_checks", ()))
        return {"checks": [check for check in snapshot[kind + "_checks"]
                           if check["evaluated"] > 0 and (not check_ids or check["id"] in check_ids)]}
    if code == "schema_changed":
        baseline = dict(snapshot["baseline_schema"] or [])
        current = dict(snapshot["schema"] or [])
        return {
            "columns_matched": baseline == current,
            "added_columns": sorted(current.keys() - baseline.keys()),
            "removed_columns": sorted(baseline.keys() - current.keys()),
            "changed_types": sorted(name for name in baseline.keys() & current.keys()
                                    if baseline[name] != current[name]),
        }
    return {"rows": snapshot["row_count"], "sample_rows": snapshot["sample_rows"]}


def describe_observation(evidence):
    if not evidence:
        return []
    if "rule" in evidence:
        return [evidence["rule"], evidence["scope"], evidence["detail"]]
    if "budget" in evidence:
        if not evidence["outstanding"]:
            return ["Повторная сверка подтвердила возвращение всех открытых статей в пределы допуска."]
        lines = [f'Статей за пределами допуска — {evidence["outstanding"]}.']
        for row in evidence["budget"]:
            reason = "Перерасход" if row["kind"] == "expense" else "Недобор доходов"
            lines.append(f'{row["month"]} · {row["department"]} · {row["item"]}. '
                         f'{reason} {row["variance"].lstrip("-")} {row["currency"]}. '
                         f'План {row["plan"]}, факт {row["actual"]}, допуск {row["tolerance_pct"]}%.')
        return lines
    if "checks" in evidence:
        return [
            f'Проверка «{check["label"]}». Проверено {check["evaluated"]}, нарушений {check["violations"]}.'
            for check in evidence["checks"]
        ]
    if "source_readable" in evidence:
        if evidence["source_readable"]:
            return ["Источник снова отвечает на проверку."]
        return [READ_FAILURES.get(evidence.get("cause"), "Чтение источника завершилось ошибкой.")]
    if "columns_matched" in evidence:
        if evidence["columns_matched"]:
            return ["Схема снова совпадает с исходной."]
        return [
            f'{label} · {", ".join(evidence[key])}.'
            for key, label in (("added_columns", "Добавлены колонки"),
                               ("removed_columns", "Отсутствуют колонки"),
                               ("changed_types", "Изменён тип"))
            if evidence[key]
        ]
    if evidence["rows"] is None:
        return [f'Строк в выборке {evidence["sample_rows"]}.']
    return [f'Строк в витрине {evidence["rows"]}.']


def transition(db, owner, connection_id, table, at, before, conditions, snapshot, *, closing_status="resolved"):
    active = set(before.get("active_issues", ()))
    for code, detected in conditions.items():
        if detected == (code in active):
            continue
        if detected:
            active.add(code)
        else:
            active.remove(code)
        incident_id = None
        if not detected:
            opening = db.execute("""
                SELECT id FROM monitor_incidents WHERE user_id = ? AND connection_id = ?
                    AND table_name = ? AND code = ? AND status = 'opened'
                ORDER BY id DESC LIMIT 1
            """, (owner, connection_id, table, code)).fetchone()
            if opening is not None:
                incident_id = opening[0]
        evidence = observation_evidence(code, detected, snapshot, before)
        event = db.execute("""
            INSERT INTO monitor_incidents
                (user_id, connection_id, table_name, observed_at, code, status, incident_id, evidence,
                 source_id, source_label)
            SELECT ?, ?, ?, ?, ?, ?, ?, ?, id, json_extract(profile, '$.label')
            FROM connections WHERE id=? AND user_id=?
        """, (owner, connection_id, table, at, code, "opened" if detected else closing_status,
              incident_id, json.dumps(evidence, ensure_ascii=False), connection_id, owner))
        if incident_id is None:
            db.execute("UPDATE monitor_incidents SET incident_id = id WHERE id = ?", (event.lastrowid,))
    return sorted(active)


def credential_key(connection_id, owner, stored_profile):
    fingerprint = hashlib.sha256(f"{owner}:{stored_profile}".encode()).hexdigest()[:16].upper()
    return f"DATAGUARD_MONITOR_PASSWORD_{connection_id}_{fingerprint}"


def schedule_status(enabled, secret_key):
    if not enabled:
        return "paused"
    if secret_key and not os.environ.get(secret_key):
        return "needs_secret"
    return "scheduled"


def confirmed_import(profile):
    """Only immutable, server-owned imports have a version we can trust."""
    if profile.get("engine") != "duckdb" or profile.get("_monitor_demo"):
        return None
    try:
        info = os.stat(profile["_sandbox_path"], follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or not info.st_size:
            return None
        identity = (profile["_sandbox_key"], info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
                    info.st_ctime_ns, "profile-v1")
        return hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    except (OSError, KeyError, TypeError):
        return None


class MonitorWorker:
    def __init__(self, state, stop, jobs):
        self.jobs = jobs
        self.state = state
        self.stop = stop
        self.threads = [Thread(target=self.run, name=f"dataguard-monitor-{i}", daemon=True) for i in range(2)]
        for thread in self.threads:
            thread.start()

    def join(self, timeout=None):
        for thread in self.threads:
            thread.join(timeout=timeout)

    def run(self):
        while not self.stop.wait(0.35):
            try:
                self.check_due()
            except sqlite3.DatabaseError:
                continue

    def check_due(self):
        with self.state.transaction() as db:
            tasks = db.execute("""
                SELECT c.user_id, u.username, s.connection_id, s.table_name, s.sample_limit,
                       s.requires_secret, c.profile, s.next_at
                FROM mart_watch_settings s JOIN connections c ON c.id = s.connection_id
                JOIN users u ON u.id = c.user_id
                WHERE s.enabled = 1 AND s.next_at <= ?
                ORDER BY s.next_at, s.connection_id, s.table_name LIMIT 128
            """, (time.time(),)).fetchall()
        for task in tasks:
            with self.jobs.monitor_slot(task[0], json.loads(task[6]), task[2]) as acquired:
                if acquired:
                    if self.check(task):
                        return

    def check(self, task):
        owner, username, connection_id, table, limit, requires_secret, stored_profile, due_at = task
        # Commit a fallback deadline before remote I/O. It also identifies this
        # attempt, so a pause or reschedule invalidates the in-flight result.
        with self.state.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT s.interval_seconds, s.confirmed_input FROM mart_watch_settings s JOIN connections c ON c.id=s.connection_id
                WHERE s.connection_id=? AND s.table_name=? AND s.enabled=1 AND s.next_at=?
                    AND c.user_id=? AND c.profile=?
            """, (connection_id, table, due_at, owner, stored_profile)).fetchone()
            if not row:
                return False
            deadline = time.time() + row[0]
            db.execute("UPDATE mart_watch_settings SET next_at=? WHERE connection_id=? AND table_name=?",
                       (deadline, connection_id, table))
        password = os.environ.get(credential_key(connection_id, owner, stored_profile), "")
        if requires_secret and not password:
            return True
        started = time.monotonic()
        try:
            profile = self.state.source_profile(owner, json.loads(stored_profile))
            version = confirmed_import(profile)
            if version and version == row[1]:
                return True
            if profile["engine"] == "sqlite":
                profile["_owner"] = username
            report = profile_table(profile, password, table, limit)
        except Exception as error:
            cause = error.code if isinstance(error, SourceError) and error.code in READ_FAILURES else "unavailable"
        else:
            try:
                self.state.observe_mart(owner, connection_id, table, report, register=False,
                                        scheduled_source=stored_profile, scheduled_at=deadline,
                                        duration_ms=round((time.monotonic() - started) * 1000))
                return True
            except (KeyError, TypeError, ValueError, IndexError, AttributeError):
                cause = "unavailable"
        self.state.monitor_failed(owner, connection_id, table, stored_profile, deadline,
                                  cause=cause, duration_ms=round((time.monotonic() - started) * 1000))
        return True
