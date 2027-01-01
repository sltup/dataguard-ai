"""DataGuard workspace for user-owned connections and mart reports."""

import argparse
import errno
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from threading import BoundedSemaphore, Event
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import UUID, uuid4

import uvicorn
from starlette.responses import JSONResponse, Response, StreamingResponse

from .analysis_jobs import AnalysisJobError, AnalysisJobs
from . import regulatory_archive
from .agent_memory import AgentMemory
from .dbt_lineage import HISTORY_LIMIT, build_history, import_artifacts, mart_lineage
from .structured_source import TYPES as RECORD_MIME, import_records
from .excel_source import CSV_MIME, EXCEL_IMPORT_VERSION, EXCEL_MIME, import_csv, import_workbook
from .investigations import (
    InvestigationStore, canonical, demo_incident, evidence_for, investigation_answer, utc_stamp,
)
from .monitoring import (
    LABELS, MAX_INTERVAL, MIN_INTERVAL, MonitorWorker, credential_key, describe_observation, migrate_incidents,
    observation_conditions, schedule_status, transition, confirmed_import,
)
from .monitor_demo import SCENARIOS, demo_workbook, publish_demo
from .parquet_reports import PARQUET_MIME, report_folder, saved_parquet, write_cohort_parquet
from .reconciliation import reconcile
from .repair_history import record_first_check
from .relational import SourceInputError
from .schema_assistant import ask_column_roles
from .table_source import (
    READ_FAILURES,
    SourceError,
    capture_portfolio,
    list_tables,
    monthly_cutoff,
    profile_mart_history,
    profile_monthly_cohort,
    profile_monthly_reporting,
    profile_portfolio_risk,
    profile_table,
    snapshot_cutoff,
    text_field,
    validate_connection,
)


STATIC = Path(__file__).with_name("workspace_assets")
ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "sites" / "dataguard-mvp" / "dist"
SESSION_SECONDS = 8 * 60 * 60
SESSION_COOKIE = "dataguard_session"
HTTPS_ORIGIN = re.compile(r"https://(?:[a-z0-9.-]+|\[[a-f0-9:.]+\])(?::[0-9]{1,5})?/?", re.I | re.ASCII)


def file_revision(profile):
    return hashlib.sha256(profile["_sandbox_key"].encode()).hexdigest()


def file_version(filename, sheets, number, uploaded_at):
    return {"number": number, "filename": filename, "uploaded_at": uploaded_at,
            "rows": sum(sheet["rows"] for sheet in sheets)}


class RequestError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def password_hash(password, salt):
    return hashlib.scrypt(
        password.encode(), salt=salt, n=2 ** 15, r=8, p=3, maxmem=64 * 1024 * 1024, dklen=32,
    )


def session_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def source_password(body):
    password = body.get("password", "")
    if not isinstance(password, str) or len(password) > 2048:
        raise ValueError("Пароль кластера имеет некорректный формат.")
    return password


def requested_cutoff(body):
    try:
        target = date.fromisoformat(text_field(body, "date", 10))
        as_of = datetime.fromisoformat(text_field(body, "as_of", 40))
    except ValueError as error:
        raise ValueError("Укажи бизнес-дату и момент доступности в формате ISO 8601.") from error
    if as_of.utcoffset() is None:
        raise ValueError("Укажи часовой пояс момента доступности.")
    return target, as_of


def source_identity(profile):
    return hashlib.sha256(canonical({key: value for key, value in profile.items()
                                     if key not in {"id", "label", "_sandbox_path", "sheets"}}).encode()).hexdigest()


def comparison_inputs(state, owner, body):
    target, as_of = requested_cutoff(body)
    sides, profiles, passwords = {}, {}, {}
    for name in ("left", "right"):
        item = body.get(name)
        if not isinstance(item, dict):
            raise ValueError("Укажи обе витрины для сверки.")
        profile = state.connection(owner, item.get("id"))
        profiles[name] = profile
        passwords[name] = source_password(item)
        sides[name] = {
            "id": profile["id"], "table": text_field(item, "table", 256, strip=False),
            "identity": source_identity(profile),
            **{field: text_field(item, field, 256, strip=False) for field in ("key", "currency", "amount")},
        }
    request = {"kind": "reconciliation", "date": target.isoformat(), "as_of": as_of.isoformat(), **sides}
    request["table"] = f'{sides["left"]["table"]} ↔ {sides["right"]["table"]}'
    return request, profiles, passwords


def compare_owned(state, owner, request, credentials):
    target, as_of = requested_cutoff(request)
    sides, sources = [], []
    for name in ("left", "right"):
        item = request[name]
        try:
            profile = state.connection(owner, item["id"])
        except RequestError as error:
            raise SourceInputError("Подключение для сверки было удалено.") from error
        if source_identity(profile) != item["identity"]:
            raise SourceInputError("Подключение изменилось после отправки заявки.")
        fields = {field: item[field] for field in ("key", "currency", "amount")}
        sides.append((profile, credentials[name], item["table"], fields))
        sources.append({"id": profile["id"], "table": item["table"], "label": profile["label"], "fields": fields})
    return {**reconcile(*sides, target=target, as_of=as_of), "sources": sources}


def analyze_job(profile, password, request, *, parquet_folder=None, state=None, owner=None):
    if request.get("kind") == "reconciliation":
        return compare_owned(state, owner, request, password)
    if request.get("kind") == "mart-history":
        return profile_mart_history(
            profile, password, table=request["table"], target=date.fromisoformat(request["date"]),
            day_column=request["day_column"], history_days=request["history_days"],
            null_column=request["null_column"], mean_column=request["mean_column"], background=True,
        )
    snapshot = {"table": request["table"], "target": date.fromisoformat(request["date"]),
                "as_of": datetime.fromisoformat(request["as_of"])}
    if request.get("kind") == "portfolio-risk":
        return profile_portfolio_risk(profile, password, **snapshot)
    options = {}
    if parquet_folder is not None:
        options["detail_writer"] = lambda details: write_cohort_parquet(parquet_folder, details)
    return profile_monthly_cohort(
        profile, password, metric=request["metric"], background=True, **snapshot, **options,
    )


class State:
    def __init__(self, path):
        self.archive_wake = Event()
        self.archive_online = False
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.touch(mode=0o600, exist_ok=True)
        with self.transaction() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY,
                    username TEXT NOT NULL UNIQUE,
                    salt BLOB NOT NULL,
                    password_hash BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    expires_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS connections (
                    id INTEGER PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    profile TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS user_connections ON connections(user_id, id);
                CREATE TABLE IF NOT EXISTS repair_history (
                    connection_id INTEGER NOT NULL REFERENCES connections(id) ON DELETE CASCADE,
                    version INTEGER NOT NULL,
                    table_name TEXT NOT NULL,
                    strategy TEXT NOT NULL,
                    removed INTEGER NOT NULL,
                    filled INTEGER NOT NULL DEFAULT 0,
                    currency TEXT,
                    currency_basis TEXT,
                    first_check TEXT NOT NULL DEFAULT 'pending',
                    checked_at INTEGER,
                    observed_loss REAL,
                    PRIMARY KEY(connection_id, version)
                );
                CREATE TABLE IF NOT EXISTS mart_monitors (
                    connection_id INTEGER NOT NULL REFERENCES connections(id) ON DELETE CASCADE,
                    table_name TEXT NOT NULL,
                    observations INTEGER NOT NULL,
                    observed_at TEXT NOT NULL,
                    snapshot TEXT NOT NULL,
                    PRIMARY KEY (connection_id, table_name)
                );
                CREATE TABLE IF NOT EXISTS mart_watch_settings (
                    connection_id INTEGER NOT NULL,
                    table_name TEXT NOT NULL,
                    interval_seconds INTEGER NOT NULL,
                    next_at REAL NOT NULL,
                    sample_limit INTEGER NOT NULL,
                    requires_secret INTEGER NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (connection_id, table_name),
                    FOREIGN KEY (connection_id, table_name)
                        REFERENCES mart_monitors(connection_id, table_name) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS monitor_points (
                    id INTEGER PRIMARY KEY, connection_id INTEGER NOT NULL, table_name TEXT NOT NULL,
                    observed_at TEXT NOT NULL, row_count INTEGER, issues INTEGER NOT NULL,
                    FOREIGN KEY (connection_id, table_name)
                        REFERENCES mart_monitors(connection_id, table_name) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS monitor_points_source ON monitor_points(connection_id, table_name, id);
                CREATE INDEX IF NOT EXISTS monitor_due ON mart_watch_settings(next_at);
                CREATE TABLE IF NOT EXISTS monitor_incidents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    connection_id INTEGER NOT NULL,
                    table_name TEXT NOT NULL,
                    observed_at TEXT NOT NULL,
                    code TEXT NOT NULL,
                    status TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS monitor_incident_hours ON monitor_incidents(user_id, observed_at);
                CREATE INDEX IF NOT EXISTS monitor_incidents_owner ON monitor_incidents(user_id, id);
                CREATE TABLE IF NOT EXISTS workspace_audit (
                    id INTEGER PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    kind TEXT NOT NULL,
                    status TEXT NOT NULL,
                    resource TEXT,
                    sheets INTEGER,
                    rows INTEGER,
                    created_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS audit_by_owner ON workspace_audit(user_id, kind, id);
                CREATE TABLE IF NOT EXISTS dbt_lineage (
                    connection_id INTEGER PRIMARY KEY REFERENCES connections(id) ON DELETE CASCADE,
                    invocation_id TEXT NOT NULL,
                    generated_at TEXT NOT NULL,
                    graph TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS dbt_lineage_history (
                    connection_id INTEGER NOT NULL REFERENCES connections(id) ON DELETE CASCADE,
                    invocation_id TEXT NOT NULL,
                    generated_at TEXT NOT NULL,
                    graph TEXT NOT NULL,
                    PRIMARY KEY (connection_id, invocation_id)
                );
            """)
            db.executescript(regulatory_archive.DDL)
            migrate_incidents(db)
            history_fields = {row[1] for row in db.execute("PRAGMA table_info(repair_history)")}
            for name, definition in (("filled", "INTEGER NOT NULL DEFAULT 0"), ("currency", "TEXT"),
                                     ("currency_basis", "TEXT")):
                if name not in history_fields:
                    db.execute(f"ALTER TABLE repair_history ADD COLUMN {name} {definition}")
            if "enabled" not in {row[1] for row in db.execute("PRAGMA table_info(mart_watch_settings)")}:
                db.execute("ALTER TABLE mart_watch_settings ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1")
            if "confirmed_input" not in {row[1] for row in db.execute("PRAGMA table_info(mart_watch_settings)")}:
                db.execute("ALTER TABLE mart_watch_settings ADD COLUMN confirmed_input TEXT")
        self.investigations = InvestigationStore(self.transaction)

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            yield db

    def observe_mart(self, owner, connection_id, table, report, *, register,
                     interval=None, limit=300, requires_secret=False, scheduled_source=None, scheduled_at=None,
                     source_key=None, duration_ms=None, schema_source=None, watch_mode=None, schema_session=None):
        budget_coverage = report.pop("_budget_coverage", {})
        with self.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            if schema_source is not None and not db.execute("""
                SELECT 1 FROM sessions WHERE token_hash=? AND user_id=? AND expires_at>?
            """, (schema_session, owner, int(time.time()))).fetchone():
                raise RequestError(401, "Сессия завершена. Войди снова.")
            if schema_source is not None and not db.execute("""
                SELECT 1 FROM connections c WHERE c.id=? AND c.user_id=? AND c.profile=?
                AND NOT EXISTS (SELECT 1 FROM mart_watch_settings s WHERE s.connection_id=c.id AND s.table_name=?)
            """, (connection_id, owner, schema_source, table)).fetchone():
                raise RequestError(409, "Источник или расписание изменились. Обнови обзор схемы.")
            if source_key and not db.execute("""
                SELECT 1 FROM connections WHERE id=? AND user_id=? AND json_extract(profile,'$._sandbox_key')=?
            """, (connection_id, owner, source_key)).fetchone():
                raise ValueError("Файл изменился. Проверь актуальную версию.")
            previous = db.execute("""
                SELECT m.observations, m.observed_at, m.snapshot, c.profile FROM mart_monitors m
                JOIN connections c ON c.id = m.connection_id
                WHERE c.user_id = ? AND m.connection_id = ? AND m.table_name = ?
            """, (owner, connection_id, table)).fetchone()
            if previous is None and not register:
                return None
            if scheduled_source is not None:
                due = db.execute("""
                    SELECT 1 FROM mart_watch_settings
                    WHERE connection_id = ? AND table_name = ? AND enabled = 1 AND next_at = ?
                """, (connection_id, table, scheduled_at)).fetchone()
                if previous is None or previous[3] != scheduled_source or due is None:
                    return None
            before = json.loads(previous[2]) if previous else {}
            mode = watch_mode or before.get("watch_mode", "standard")
            accounting = report.get("accounting")
            full_accounting = accounting is not None and accounting["complete"]
            sample = report["sample"]
            row_count = accounting["rows"] if full_accounting else (sample["rows"] if not sample["limited"] else None)
            quality_checks = [item for item in report["checks"] if item["id"] != "budget_variance"] if full_accounting else []
            snapshot = {
                "schema": sorted([field["name"], field["type"]] for field in report["columns"])
                if not report["columns_limited"] else None,
                "row_count": row_count,
                "sample_has_rows": sample["rows"] > 0,
                "sample_rows": sample["rows"],
                "accounting_findings": {item["id"]: item["violations"] for item in quality_checks}
                if full_accounting and accounting["rows"] else None,
                "accounting_checks": [
                    {key: item[key] for key in ("id", "label", "evaluated", "violations")} for item in quality_checks
                ],
            }
            changes = []
            last_change = None
            product = report.get("product", {})
            specific = mode == "auto" and not accounting and product.get("id") not in (None, "unknown", "mixed")
            snapshot["watch_mode"] = mode
            snapshot["product"] = product.get("label")
            snapshot["available_checks"] = [c["label"] for c in report.get("checks", [])
                                            if full_accounting or (not accounting and product.get("id")
                                               not in (None, "unknown", "mixed"))]
            snapshot["edit_revision"] = before.get("edit_revision") or secrets.token_hex(16)
            snapshot["product_checks"] = [
                {key: item[key] for key in ("id", "label", "evaluated", "violations")}
                for item in report.get("checks", []) if specific
            ]
            if mode == "basic":
                snapshot["accounting_checks"] = []
                snapshot["accounting_findings"] = None
            if previous is not None:
                for key in ("baseline_schema", "has_had_rows", "active_issues", "accounting_open_checks", "budget_open"):
                    if key in before:
                        snapshot[key] = before[key]
                last_change = before.get("last_change")
                for key in ("schema", "row_count", "accounting_findings"):
                    if before.get(key) is not None and snapshot[key] is not None and before[key] != snapshot[key]:
                        changes.append(key + "_changed")
            observations = 1 if previous is None else previous[0] + 1
            observed = datetime.now(timezone.utc).isoformat()
            if duration_ms is not None:
                snapshot["last_attempt"] = dict(at=observed, duration_ms=duration_ms, failures=0, cause=None)
            if changes:
                last_change = {"at": observed, "codes": changes}
            snapshot["last_change"] = last_change
            updated = db.execute("""
                INSERT INTO mart_monitors (connection_id, table_name, observations, observed_at, snapshot)
                SELECT id, ?, ?, ?, ? FROM connections WHERE id = ? AND user_id = ?
                ON CONFLICT(connection_id, table_name) DO UPDATE SET
                    observations = excluded.observations, observed_at = excluded.observed_at,
                    snapshot = excluded.snapshot
            """, (table, observations, observed, json.dumps(snapshot, ensure_ascii=False), connection_id, owner))
            if not updated.rowcount:
                raise RequestError(404, "Подключение не найдено.")
            if register and (previous is None or interval is not None and not db.execute(
                    "SELECT 1 FROM mart_watch_settings WHERE connection_id=? AND table_name=?",
                    (connection_id, table)).fetchone()):
                regulatory_archive.request(self, db)
            if interval is not None:
                db.execute("""
                    INSERT INTO mart_watch_settings
                        (connection_id, table_name, interval_seconds, next_at, sample_limit, requires_secret, enabled)
                    VALUES (?, ?, ?, ?, ?, ?, 1)
                    ON CONFLICT(connection_id, table_name) DO UPDATE SET interval_seconds=excluded.interval_seconds,
                        next_at=excluded.next_at, sample_limit=excluded.sample_limit,
                        requires_secret=excluded.requires_secret, enabled=1
                """, (connection_id, table, interval, time.time() + interval, limit, int(requires_secret)))
            schedule = db.execute("""
                SELECT s.interval_seconds, s.requires_secret, c.profile, s.enabled
                FROM mart_watch_settings s JOIN connections c ON c.id = s.connection_id
                WHERE s.connection_id = ? AND s.table_name = ?
            """, (connection_id, table)).fetchone()
            secret_key = credential_key(connection_id, owner, schedule[2]) if schedule and schedule[1] else None
            if schedule and schedule[3]:
                if scheduled_source is not None or register:
                    marker = confirmed_import(self.source_profile(owner, json.loads(schedule[2]))) if source_key or scheduled_source else None
                    db.execute("UPDATE mart_watch_settings SET confirmed_input=? WHERE connection_id=? AND table_name=?",
                               (marker, connection_id, table))
                if mode != "basic" and full_accounting and "budget" in report:
                    snapshot["budget_coverage"] = budget_coverage
                    snapshot["budget_examples"] = [i for i in report["budget"]["items"] if i["status"] == "breach"][:3]
                conditions = observation_conditions(snapshot, before)
                snapshot["active_issues"] = transition(db, owner, connection_id, table, observed, before, conditions, snapshot)
                self.record_point(db, connection_id, table, observed, row_count, snapshot["active_issues"])
                if scheduled_source is not None or source_key:
                    findings = snapshot.get("accounting_findings") or {}
                    passed = not any(findings.values()) and not snapshot["active_issues"]
                    record_first_check(db, connection_id, table, passed, findings)
                db.execute("UPDATE mart_monitors SET snapshot = ? WHERE connection_id = ? AND table_name = ?",
                           (json.dumps(snapshot, ensure_ascii=False), connection_id, table))
            if scheduled_source is not None:
                self.finish_schedule(db, connection_id, table)
            if schema_source is not None:
                return self.monitor_item(owner, self.monitor_rows(db, owner, connection_id, table)[0])
            return {
                "observations": observations, "observed_at": observed,
                "previous_at": previous[1] if previous is not None else None, "changes": changes,
                "row_count": snapshot["row_count"], "last_change": last_change,
                "interval_seconds": schedule[0] if schedule else None,
                "schedule_status": schedule_status(schedule[3], secret_key) if schedule else "manual",
                "credential_env": secret_key,
            }

    def monitor_failed(self, owner, connection_id, table, stored_profile, due_at, *, cause, duration_ms):
        with self.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT m.snapshot FROM mart_monitors m
                JOIN connections c ON c.id = m.connection_id
                JOIN mart_watch_settings s USING(connection_id, table_name)
                WHERE m.connection_id = ? AND m.table_name = ? AND c.user_id = ? AND c.profile = ?
                  AND s.enabled = 1 AND s.next_at = ?
            """, (connection_id, table, owner, stored_profile, due_at)).fetchone()
            if row is not None:
                before = json.loads(row[0])
                observed = datetime.now(timezone.utc).isoformat()
                failures = before.get("last_attempt", {}).get("failures", 0) + 1
                before["last_attempt"] = dict(at=observed, duration_ms=duration_ms, failures=failures, cause=cause)
                before["active_issues"] = transition(db, owner, connection_id, table, observed, before,
                                                     {"source_unavailable": True}, before)
                self.record_point(db, connection_id, table, observed, None, before["active_issues"])
                db.execute("UPDATE mart_watch_settings SET confirmed_input=NULL WHERE connection_id=? AND table_name=?",
                           (connection_id, table))
                record_first_check(db, connection_id, table, False)
                db.execute("UPDATE mart_monitors SET snapshot = ? WHERE connection_id = ? AND table_name = ?",
                           (json.dumps(before, ensure_ascii=False), connection_id, table))
                self.finish_schedule(db, connection_id, table)

    @staticmethod
    def finish_schedule(db, connection_id, table):
        # Both callers verified the attempt under BEGIN IMMEDIATE.
        db.execute("""UPDATE mart_watch_settings SET next_at = ? + interval_seconds
                      WHERE connection_id = ? AND table_name = ?""", (time.time(), connection_id, table))

    @staticmethod
    def record_point(db, connection_id, table, observed, rows, issues):
        db.execute("""INSERT INTO monitor_points (connection_id, table_name, observed_at, row_count, issues)
                      VALUES (?,?,?,?,?)""", (connection_id, table, observed, rows, len(issues)))
        db.execute("""DELETE FROM monitor_points WHERE connection_id=? AND table_name=? AND id <= (
                      SELECT id FROM monitor_points WHERE connection_id=? AND table_name=?
                      ORDER BY id DESC LIMIT 1 OFFSET 36)""", (connection_id, table, connection_id, table))

    def monitor_overview(self, owner):
        end = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
        start = end - timedelta(hours=24)
        hours = [{"at": (start + timedelta(hours=i)).isoformat(), "opened": 0, "resolved": 0} for i in range(24)]
        with self.transaction() as db:
            db.execute("BEGIN")
            monitors = {(row["connection_id"], row["table_name"]): dict(self.monitor_item(owner, row), history=[])
                        for row in self.monitor_rows(db, owner)}
            for row in db.execute("""
                SELECT p.connection_id, p.table_name, p.observed_at, p.row_count, p.issues
                FROM connections c JOIN monitor_points p ON p.connection_id=c.id
                WHERE c.user_id=? ORDER BY p.id
            """, (owner,)):
                item = monitors.get((row[0], row[1]))
                if item:
                    item["history"].append({"at": row[2], "rows": row[3], "issues": row[4]})
            for stamp, status, count in db.execute("""
                SELECT substr(observed_at,1,13), status, count(*) FROM monitor_incidents
                WHERE user_id=? AND observed_at>=? AND observed_at<? GROUP BY 1,2
            """, (owner, start.isoformat(), end.isoformat())):
                index = int((datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc) - start).total_seconds() // 3600)
                if 0 <= index < 24:
                    hours[index][status] = count
        return {"monitors": list(monitors.values()), "hours": hours}

    def monitor_incidents(self, owner, after=None):
        with self.transaction() as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("""
                SELECT id, incident_id, connection_id, source_id, source_label, table_name, observed_at, code, status
                FROM monitor_incidents WHERE user_id = ? AND (? IS NULL OR id > ?)
                ORDER BY id """ + ("DESC" if after is None else "ASC") + " LIMIT 50",
                (owner, after, after)).fetchall()
            return [{**dict(row), "label": LABELS[row["code"].split(":")[0]]} for row in (reversed(rows) if after is None else rows)]

    def monitor_incident_details(self, owner, event):
        with self.transaction() as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("""
                SELECT id, incident_id, connection_id, source_id, source_label, table_name, observed_at, code, status, evidence
                FROM monitor_incidents
                WHERE user_id = ? AND incident_id = (SELECT incident_id FROM monitor_incidents WHERE user_id = ? AND id = ?)
                ORDER BY id
            """, (owner, owner, event)).fetchall()
        if not rows:
            raise RequestError(404, "Инцидент не найден.")
        latest = rows[-1]
        timeline = []
        for row in rows:
            evidence = json.loads(row["evidence"]) if row["evidence"] is not None else None
            timeline.append({"id": row["id"], "observed_at": row["observed_at"], "status": row["status"],
                             "evidence": evidence, "summary": describe_observation(evidence)})
        return {
            "id": latest["incident_id"], "connection_id": latest["connection_id"], "table_name": latest["table_name"],
            "source_id": latest["source_id"], "source_label": latest["source_label"],
            "code": latest["code"], "label": LABELS[latest["code"].split(":")[0]], "status": latest["status"],
            "timeline": timeline,
        }

    @staticmethod
    def monitor_rows(db, owner, connection_id=None, table=None):
        db.row_factory = sqlite3.Row
        return db.execute("""
            SELECT s.connection_id, s.table_name, s.enabled, s.interval_seconds, s.next_at,
                   s.requires_secret, m.observed_at, m.snapshot, c.profile
            FROM mart_watch_settings s JOIN mart_monitors m USING (connection_id, table_name)
            JOIN connections c ON c.id = s.connection_id
            WHERE c.user_id = ? AND (? IS NULL OR (s.connection_id = ? AND s.table_name = ?))
            ORDER BY s.enabled DESC, s.connection_id, s.table_name
        """, (owner, connection_id, connection_id, table)).fetchall()

    @staticmethod
    def monitor_item(owner, row):
        key = credential_key(row["connection_id"], owner, row["profile"]) if row["requires_secret"] else None
        status = schedule_status(row["enabled"], key)
        snapshot = json.loads(row["snapshot"])
        attempt = snapshot.get("last_attempt")
        if attempt:
            attempt["detail"] = READ_FAILURES.get(attempt["cause"])
        mode = snapshot.get("watch_mode", "standard")
        if mode == "standard":
            mode = "auto" if snapshot.get("accounting_checks") else "basic"
        checks = snapshot.get("available_checks", [item["label"] for item in snapshot.get("accounting_checks", [])])
        revision = hashlib.sha256(json.dumps([
            owner, row["connection_id"], row["table_name"], row["profile"], row["enabled"], row["interval_seconds"],
            mode, checks, snapshot.get("product"), snapshot.get("edit_revision"),
        ]).encode()).hexdigest()
        return {
            "last_attempt": attempt, "revision": revision,
            "mode": mode, "product": snapshot.get("product"), "checks": checks,
            "id": row["connection_id"], "table": row["table_name"], "label": json.loads(row["profile"])["label"],
            "status": status, "enabled": bool(row["enabled"]), "interval_seconds": row["interval_seconds"],
            "last_observed_at": row["observed_at"], "credential_env": key,
            "next_at": datetime.fromtimestamp(row["next_at"], timezone.utc).isoformat()
            if status == "scheduled" else None,
            "issues": [LABELS[code] for code in snapshot.get("active_issues", [])],
        }

    def list_monitors(self, owner):
        with self.transaction() as db:
            rows = self.monitor_rows(db, owner)
        return [self.monitor_item(owner, row) for row in rows]

    def edit_monitor(self, owner, connection_id, table, *, interval=None, enabled=None, required=True,
                     revision=None, mode=None):
        with self.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = self.monitor_rows(db, owner, connection_id, table)
            if not rows:
                if required:
                    raise RequestError(404, "Расписание витрины не найдено.")
                return None
            current = rows[0]
            interval = current["interval_seconds"] if interval is None else interval
            enabled = current["enabled"] if enabled is None else int(enabled)
            settings = self.monitor_item(owner, current)
            if revision is not None and revision != settings["revision"]:
                raise RequestError(409, "Настройки или продукт изменились. Обнови обзор схемы.")
            snapshot = json.loads(current["snapshot"])
            if mode is not None and mode != settings["mode"]:
                if mode == "basic" and {"accounting_findings", "budget_variance", "product_findings"}.intersection(
                        snapshot.get("active_issues", ())):
                    raise RequestError(409, "Сначала проверь открытые сигналы продукта. Можно поставить витрину на паузу.")
                if mode == "auto" and not settings["checks"]:
                    raise ValueError("Для этой витрины доступны базовые проверки.")
                snapshot["watch_mode"] = mode
            elif (interval, enabled) == (current["interval_seconds"], current["enabled"]):
                return settings
            snapshot["edit_revision"] = secrets.token_hex(16)
            db.execute("UPDATE mart_monitors SET snapshot=? WHERE connection_id=? AND table_name=?",
                       (json.dumps(snapshot, ensure_ascii=False), connection_id, table))
            db.execute("""
                UPDATE mart_watch_settings SET interval_seconds = ?, enabled = ?, next_at = ?, confirmed_input=NULL
                WHERE connection_id = ? AND table_name = ?
            """, (interval, enabled, time.time() + interval, connection_id, table))
            return self.monitor_item(owner, self.monitor_rows(db, owner, connection_id, table)[0])

    def authenticate(self, body, signup):
        username = text_field(body, "username", 32).casefold()
        password = body.get("password")
        if not isinstance(password, str) or len(password) > 160:
            raise ValueError("Введи пароль длиной до 160 символов.")
        if signup:
            if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{2,31}", username):
                raise ValueError("Логин должен содержать 3–32 латинские буквы, цифры или символы _.−.")
            if len(password) < 12:
                raise ValueError("Пароль аккаунта должен содержать не менее 12 символов.")

        with self.transaction() as db:
            if signup:
                salt = secrets.token_bytes(16)
                digest = password_hash(password, salt)
                try:
                    user_id = db.execute(
                        "INSERT INTO users (username, salt, password_hash) VALUES (?, ?, ?)",
                        (username, salt, digest),
                    ).lastrowid
                except sqlite3.IntegrityError as error:
                    raise RequestError(409, "Этот логин уже занят.") from error
            else:
                row = db.execute(
                    "SELECT id, salt, password_hash FROM users WHERE username = ?", (username,)
                ).fetchone()
                salt = row[1] if row else bytes(16)
                digest = password_hash(password, salt)
                if not row or not hmac.compare_digest(digest, row[2]):
                    raise RequestError(401, "Логин или пароль неверны.")
                user_id = row[0]

            token = secrets.token_urlsafe(32)
            now = int(time.time())
            db.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
            db.execute(
                "INSERT INTO sessions VALUES (?, ?, ?)", (session_hash(token), user_id, now + SESSION_SECONDS),
            )
            self.audit(db, user_id, "auth", "signed_up" if signup else "logged_in")
        return username, token

    def user(self, token, *, with_one_c_revision=False):
        if not token:
            return None
        with self.transaction() as db:
            extra = (", COALESCE((SELECT revision FROM one_c_demo_signals WHERE user_id=users.id), 0)"
                     if with_one_c_revision else "")
            return db.execute(f"""
                SELECT users.id, users.username{extra} FROM users
                JOIN sessions ON sessions.user_id = users.id
                WHERE token_hash = ? AND expires_at > ?
            """, (session_hash(token), int(time.time()))).fetchone()

    def logout(self, token):
        if token:
            with self.transaction() as db:
                db.execute("DELETE FROM sessions WHERE token_hash = ?", (session_hash(token),))

    def connections(self, owner):
        with self.transaction() as db:
            rows = db.execute("SELECT id, profile FROM connections WHERE user_id = ? ORDER BY id", (owner,))
            outcomes = {(cid, version): status for cid, version, status in db.execute("""
                SELECT h.connection_id,h.version,h.first_check FROM repair_history h
                JOIN connections c ON c.id=h.connection_id WHERE c.user_id=?
            """, (owner,))}
            result = []
            for key, raw in rows:
                profile = json.loads(raw)
                for version in profile.get("versions", []):
                    if (key, version["number"]) in outcomes:
                        version["first_check"] = outcomes[key, version["number"]]
                result.append(self.public_connection(key, profile))
            return result

    @staticmethod
    def public_connection(key, profile):
        if profile["engine"] == "duckdb" and not profile.get("_monitor_demo"):
            profile = {**profile, "revision": file_revision(profile)}
        return {"id": key, **{name: value for name, value in profile.items() if not name.startswith("_")}}

    def add_connection(self, owner, profile):
        with self.transaction() as db:
            key = db.execute(
                "INSERT INTO connections (user_id, profile) VALUES (?, ?)", (owner, json.dumps(profile)),
            ).lastrowid
        return self.public_connection(key, profile)

    @staticmethod
    def audit(db, owner, kind, status, resource=None, sheets=None, rows=None):
        db.execute("""
            INSERT INTO workspace_audit (user_id, kind, status, resource, sheets, rows, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (owner, kind, status, resource, sheets, rows, int(time.time())))

    def import_log(self, owner):
        with self.transaction() as db:
            db.row_factory = sqlite3.Row
            events=[]
            for record in db.execute("""
                SELECT kind, status, resource, sheets, rows, created_at
                FROM workspace_audit WHERE user_id = ? AND kind IN ('xlsx', 'csv', 'json', 'xml', 'jsonl', 'ndjson') ORDER BY id DESC LIMIT 20
            """, (owner,)):
                event=dict(record)
                kind=event.pop("kind").upper()
                # Previously stored free-form names may contain personal information.
                if not re.fullmatch(kind+r" №[0-9]{1,19}",event.get("resource") or ""):
                    event["resource"]=kind
                events.append(event)
            return events

    def save_dbt_lineage(self, owner, profile, snapshot):
        key, invocation, stamp = profile["id"], snapshot["invocation_id"], snapshot["generated_at"]
        with self.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT d.invocation_id, d.generated_at
                FROM connections AS c LEFT JOIN dbt_lineage AS d ON d.connection_id = c.id
                WHERE c.id = ? AND c.user_id = ?
            """, (key, owner)).fetchone()
            if row is None:
                raise RequestError(404, "Подключение не найдено.")
            if row[0] == invocation:
                return False
            if row[1] is not None and row[1] >= stamp:
                raise RequestError(409, "Для подключения уже сохранён более новый запуск dbt.")
            if db.execute("""
                SELECT 1 FROM dbt_lineage_history WHERE connection_id = ? AND invocation_id = ?
            """, (key, invocation)).fetchone():
                raise RequestError(409, "Этот запуск dbt уже есть в истории подключения.")
            if row[0] is not None:
                db.execute("""
                    INSERT INTO dbt_lineage_history (connection_id, invocation_id, generated_at, graph)
                    SELECT connection_id, invocation_id, generated_at, graph FROM dbt_lineage WHERE connection_id = ?
                """, (key,))
                db.execute("""
                    DELETE FROM dbt_lineage_history WHERE connection_id = ? AND invocation_id IN (
                        SELECT invocation_id FROM dbt_lineage_history WHERE connection_id = ?
                        ORDER BY generated_at DESC LIMIT -1 OFFSET ?
                    )
                """, (key, key, HISTORY_LIMIT - 1))
            db.execute("""
                INSERT INTO dbt_lineage (connection_id, invocation_id, generated_at, graph)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(connection_id) DO UPDATE SET invocation_id = excluded.invocation_id,
                    generated_at = excluded.generated_at, graph = excluded.graph
            """, (key, invocation, stamp, json.dumps(snapshot, ensure_ascii=False, allow_nan=False)))
        return True

    def dbt_report(self, owner, profile, table, *, before=None):
        with self.transaction() as db:
            rows = db.execute("""
                WITH runs AS (
                    SELECT connection_id, generated_at, graph FROM dbt_lineage WHERE connection_id = ?
                    UNION ALL
                    SELECT connection_id, generated_at, graph FROM dbt_lineage_history WHERE connection_id = ?
                )
                SELECT runs.graph FROM runs JOIN connections AS c ON c.id = runs.connection_id
                WHERE c.user_id = ? AND (? IS NULL OR runs.generated_at <= ?)
                ORDER BY runs.generated_at DESC
            """, (profile["id"], profile["id"], owner, before, before)).fetchall()
        if not rows:
            return None
        if before is not None:
            for (raw,) in rows:
                report = mart_lineage(json.loads(raw), profile, table)
                if report:
                    return report
            return None
        report = mart_lineage(json.loads(rows[0][0]), profile, table)
        if report and report["status"] == "available":
            previous = (mart_lineage(json.loads(row[0]), profile, table) for row in rows[1:])
            report["history"] = build_history([report, *previous])
        return report

    def sandbox_file(self, owner, key):
        if not re.fullmatch(r"[a-f0-9]{32}", key):
            raise ValueError("Некорректный идентификатор песочницы.")
        return self.path.with_name(self.path.name + ".excel") / str(owner) / (key + ".duckdb")

    def source_profile(self, owner, profile):
        if profile["engine"] == "duckdb":
            return {**profile, "_sandbox_path": str(self.sandbox_file(owner, profile["_sandbox_key"]))}
        return profile

    @staticmethod
    def _import_session(db,owner,session):
        if session is not None and not db.execute("""SELECT 1 FROM sessions
            WHERE user_id=? AND token_hash=? AND expires_at>?""",(owner,session,int(time.time()))).fetchone():
            raise RequestError(401,"Сессия завершена. Войди снова.")

    def _review_plans(self,owner,session,connection,previous):
        with self.transaction() as db:
            db.execute("BEGIN")
            self._import_session(db,owner,session)
            if not db.execute("""SELECT 1 FROM connections WHERE id=? AND user_id=?
                AND json_extract(profile,'$._sandbox_key')=?""",
                (connection,owner,previous["_sandbox_key"])).fetchone():
                raise RequestError(409,"Подключение изменилось. Открой сравнение заново.")
            return db.execute("""SELECT rowid,table_name,spec FROM custom_rules WHERE connection_id=?
                AND enabled=1 AND interval_seconds IS NOT NULL AND json_extract(spec,'$.engine')='finance'
                AND json_extract(spec,'$.form') IN ('internal','regulatory') ORDER BY rowid""",(connection,)).fetchall()

    def import_excel(self, owner, filename, content, *, demo_scenario=None, project="Личное", replace=None,
                     preview=False, repair_token=None, session=None):
        repair = None
        if repair_token is not None and not re.fullmatch(r"[a-f0-9]{64}", repair_token):
            raise ValueError("Сначала выбери исправление в предпросмотре.")
        if (preview or repair_token is not None) and replace is None:
            raise ValueError("Выбери исходное подключение.")
        key = uuid4().hex
        path = self.sandbox_file(owner, key)
        kind = filename.rsplit(".", 1)[-1].casefold()
        previous = None
        title = filename.rsplit(".",1)[0]
        if replace is not None:
            match = re.fullmatch(r"([1-9][0-9]{0,18}):([a-f0-9]{64})", replace)
            if not match:
                raise ValueError("Некорректная версия подключения.")
            connection_id = int(match[1])
            previous = self.connection(owner, connection_id)
            if (previous["engine"] != "duckdb" or previous.get("_monitor_demo") or previous.get("derived")
                    or match[2] != file_revision(previous)):
                raise RequestError(409, "Версия недоступна. Обнови страницу и проверь подключение.")
            if not previous["label"].lower().endswith("." + kind):
                raise ValueError("Сохрани исходный формат файла.")
            title = previous["label"].rsplit(".",1)[0]
        try:
            if kind in RECORD_MIME:
                sheets = import_records(kind, content, path, title)
            else:
                sheets = import_csv(content, path, title) if kind == "csv" else import_workbook(content, path)
            profile = {"engine": "duckdb", "auth": "LOCAL", "schema": "main", "database": filename,
                       "label": filename, "project": project, "sheets": sheets, "_sandbox_key": key,
                       "_excel_sha256": hashlib.sha256(content).hexdigest(),
                       "_excel_import_version": EXCEL_IMPORT_VERSION if kind == "xlsx" else kind+"-v1"}
            if demo_scenario is not None:
                profile["_monitor_demo"] = demo_scenario
            history = []
            if previous:
                def layout(items):
                    return {item["table"]: (item.get("headers"), item.get("paths")) for item in items}
                if layout(previous["sheets"]) != layout(sheets):
                    raise RequestError(409, "Сохрани названия листов, заголовки и порядок столбцов.")
                if preview or repair_token is not None:
                    from .file_preview import compare_files
                    from .file_repair import propose
                    if preview:
                        plans=self._review_plans(owner,session,connection_id,previous)
                    comparison = compare_files(previous, path, sheets)
                    repair = propose(previous, path, sheets, comparison, replace, profile["_excel_sha256"])
                    if preview:
                        if plans:
                            from .internal_calculations import forecast
                            comparison["internal"]=forecast(self.source_profile(owner,profile),plans)
                        path.unlink(missing_ok=True)
                        if plans!=self._review_plans(owner,session,connection_id,previous):
                            raise RequestError(409,"Изменились активные расчёты. Повтори сравнение.")
                        if repair:
                            comparison["repair"] = repair
                        return comparison
                    if not repair or not hmac.compare_digest(repair_token, repair["token"]):
                        raise RequestError(409, "Предложение изменилось. Повтори сравнение версий.")
                    profile["_excel_import_version"] += {"journal_dedup": ":journal-dedup-v1",
                                                       "cashflow_currency": ":cashflow-currency-v1"}[repair["strategy"]]
                for field in ("project", "label", "database"):
                    profile[field] = previous.get(field, profile[field])
                history = previous.get("versions") or [file_version(previous["label"], previous["sheets"], 1, None)]
            number = history[-1]["number"] + 1 if history else 1
            version = file_version(filename, sheets, number, int(time.time()))
            if repair and repair["strategy"] == "cashflow_currency":
                version.update(currencies_filled=repair["filled"], currency=repair["currency"],
                               currency_basis=repair["basis"])
            elif repair:
                version["duplicates_removed"] = repair["removed"]
            profile["versions"] = history[-19:] + [version]
            with self.transaction() as db:
                db.execute("BEGIN IMMEDIATE")
                self._import_session(db,owner,session)
                if previous:
                    self.require_idle(db, owner, connection_id)
                    changed = db.execute("""
                        UPDATE connections SET profile=? WHERE id=? AND user_id=?
                        AND json_extract(profile,'$._sandbox_key')=?
                    """, (json.dumps(profile), connection_id, owner, previous["_sandbox_key"]))
                    if not changed.rowcount:
                        raise RequestError(409, "Файл уже изменился. Обнови страницу.")
                    db.execute("""UPDATE repair_history SET first_check='superseded'
                                  WHERE connection_id=? AND first_check='pending'""", (connection_id,))
                    if repair:
                        db.execute("""INSERT INTO repair_history
                                      (connection_id, version, table_name, strategy, removed, filled, currency, currency_basis)
                                      VALUES (?,?,?,?,?,?,?,?)""",
                                   (connection_id, number, repair["table"], repair["strategy"], repair.get("removed", 0),
                                    repair.get("filled", 0), repair.get("currency"), repair.get("basis")))
                    for table in ("mart_watch_settings", "custom_rules"):
                        db.execute(f"UPDATE {table} SET next_at=? WHERE connection_id=? AND enabled=1",
                                   (time.time(), connection_id))
                    db.execute("DELETE FROM rule_schemas WHERE connection_id=?", (connection_id,))
                    db.execute("DELETE FROM custom_rules WHERE connection_id=? AND interval_seconds IS NULL",
                               (connection_id,))
                else:
                    connection_id = db.execute(
                        "INSERT INTO connections (user_id, profile) VALUES (?, ?)", (owner, json.dumps(profile)),
                    ).lastrowid
                self.audit(db, owner, kind, "imported", f"{kind.upper()} №{connection_id}", len(sheets), version["rows"])
        except Exception:
            path.unlink(missing_ok=True)
            with self.transaction() as db:
                self.audit(db, owner, kind, "rejected")
            raise
        if previous:
            Path(previous["_sandbox_path"]).unlink(missing_ok=True)
        return self.public_connection(connection_id, profile)

    @staticmethod
    def require_idle(db, owner, key):
        if db.execute("""
            SELECT 1 FROM analysis_jobs WHERE user_id = ? AND status IN ('queued', 'running')
            AND (connection_id = ? OR json_extract(request, '$.right.id') = ?)
        """, (owner, key, key)).fetchone():
            raise RequestError(409, "Дождись завершения фонового расчёта или отмени его в очереди.")

    def connection(self, owner, key, *, remove=False):
        if type(key) is not int or not 1 <= key < 2 ** 63:
            raise ValueError("Выбери сохранённое подключение.")
        with self.transaction() as db:
            if remove:
                db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT profile FROM connections WHERE id = ? AND user_id = ?", (key, owner),
            ).fetchone()
            if row is None:
                raise RequestError(404, "Подключение не найдено.")
            profile = json.loads(row[0])
            if remove and profile["engine"] == "duckdb":
                self.require_idle(db, owner, key)
                kind="mart" if profile.get("derived") else profile["label"].rsplit(".", 1)[-1].lower()
                self.audit(db,owner,kind,"removed",f"{kind.upper()} №{key}")
            if remove:
                db.execute("DELETE FROM connections WHERE id = ? AND user_id = ?", (key, owner))
        source = self.source_profile(owner, profile)
        if remove and profile["engine"] == "duckdb":
            Path(source["_sandbox_path"]).unlink(missing_ok=True)
        return {"id": key, **source}


FILES = {
    "/": (STATIC / "index.html", "text/html; charset=utf-8"),
    "/file_preview.mjs": (STATIC / "file_preview.mjs", "text/javascript; charset=utf-8"),
    "/workspace.mjs": (STATIC / "workspace.mjs", "text/javascript; charset=utf-8"),
    "/regulatory_monitor.mjs": (STATIC / "regulatory_monitor.mjs", "text/javascript; charset=utf-8"),
    "/regulatory_updates.mjs": (STATIC / "regulatory_updates.mjs", "text/javascript; charset=utf-8"),
    "/finance.mjs": (STATIC / "finance.mjs", "text/javascript; charset=utf-8"),
    "/internal_reports.mjs": (STATIC / "internal_reports.mjs", "text/javascript; charset=utf-8"),
    "/report_map.mjs": (STATIC / "report_map.mjs", "text/javascript; charset=utf-8"),
    "/mart_studio.mjs": (STATIC / "mart_studio.mjs", "text/javascript; charset=utf-8"),
    "/sheet_guide.mjs": (STATIC / "sheet_guide.mjs", "text/javascript; charset=utf-8"),
    "/diagram.mjs": (STATIC / "diagram.mjs", "text/javascript; charset=utf-8"),
    "/diagram.css": (STATIC / "diagram.css", "text/css; charset=utf-8"),
    "/atlas.mjs": (STATIC / "atlas.mjs", "text/javascript; charset=utf-8"),
    "/atlas.css": (STATIC / "atlas.css", "text/css; charset=utf-8"),
    "/basel.mjs": (STATIC / "basel.mjs", "text/javascript; charset=utf-8"),
    "/basel.css": (STATIC / "basel.css", "text/css; charset=utf-8"),
    "/one_c_files.mjs": (STATIC / "one_c_files.mjs", "text/javascript; charset=utf-8"),
    "/one_c_demo.mjs": (STATIC / "one_c_demo.mjs", "text/javascript; charset=utf-8"),
    "/custom_rules.mjs": (STATIC / "custom_rules.mjs", "text/javascript; charset=utf-8"),
    "/rule_archive.mjs": (STATIC / "rule_archive.mjs", "text/javascript; charset=utf-8"),
    "/discovery.mjs": (STATIC / "discovery.mjs", "text/javascript; charset=utf-8"),
    "/monitor_dashboard.mjs": (STATIC / "monitor_dashboard.mjs", "text/javascript; charset=utf-8"),
    "/schema_monitor.mjs": (STATIC / "schema_monitor.mjs", "text/javascript; charset=utf-8"),
    "/agent_panel.mjs": (STATIC / "agent_panel.mjs", "text/javascript; charset=utf-8"),
    "/investigations.mjs": (STATIC / "investigations.mjs", "text/javascript; charset=utf-8"),
    "/workspace.css": (STATIC / "workspace.css", "text/css; charset=utf-8"),
    "/signal.svg": (STATIC / "signal.svg", "image/svg+xml"),
    "/styles.css": (DEMO / "styles.css", "text/css; charset=utf-8"),
    "/demo/": (DEMO / "index.html", "text/html; charset=utf-8"),
    "/demo/styles.css": (DEMO / "styles.css", "text/css; charset=utf-8"),
    "/demo/app.mjs": (DEMO / "app.mjs", "text/javascript; charset=utf-8"),
    "/demo/models.mjs": (DEMO / "models.mjs", "text/javascript; charset=utf-8"),
    "/demo/demo.json": (DEMO / "demo.json", "application/json"),
}


class WorkspaceRequest:
    """Blocking workspace operations. FastAPI dispatches these in the worker pool."""

    def __init__(self, server, request, content):
        self.server = server
        self.request = request
        self.headers = request.headers
        self.content = content

    def token(self):
        return self.request.cookies.get(SESSION_COOKIE)

    def json(self, status, data, cookie=None):
        response = JSONResponse(data, status_code=status)
        if cookie is not None:
            value, age = cookie
            attributes = f"Path=/; HttpOnly; SameSite=Strict; Max-Age={age}"
            if self.server.public_origin:
                attributes += "; Secure"
            response.raw_headers.append((b"Set-Cookie", f"{SESSION_COOKIE}={value}; {attributes}".encode("ascii")))
        return response

    def dispatch(self):
        path = self.request.url.path
        if path == "/api/v1/lineage":
            return self.accept_lineage()
        if path in ("/api/excel", "/api/excel/inspect", "/api/excel/preview", "/api/excel/repair"):
            return self.excel_upload(preview=path.endswith("/preview"), repair=path.endswith("/repair"))
        if path == "/api/dbt/import":
            return self.dbt_upload()
        if path == "/api/investigations/events" and not self.server.state.user(self.token()):
            raise RequestError(401, "Войди в рабочее пространство.")
        return self.route(path, self.body() if self.content is not None else None)

    def accept_lineage(self):
        state = self.server.state
        token = self.server.lineage_token
        headers = self.headers.getlist("authorization")
        if not token or len(headers) != 1 or not hmac.compare_digest(headers[0].encode("utf-8"), token):
            raise RequestError(401, "Требуется ключ приёмника OpenLineage.")
        with state.transaction() as db:
            owner = db.execute("SELECT id FROM users WHERE username=?", (self.server.lineage_owner,)).fetchone()
        if owner is None:
            raise RequestError(503, "Аккаунт приёмника OpenLineage не настроен.")
        return self.json(200, {"accepted": bool(state.investigations.ingest(owner[0], [self.body()]))})

    def portfolio_passport(self, owner, body):
        state = self.server.state
        profile = state.connection(owner, body.get("id"))
        table = text_field(body, "table", 256, strip=False)
        target, as_of = requested_cutoff(body)
        until = utc_stamp(as_of.isoformat())
        namespace, dataset = body.get("lineage_namespace"), body.get("lineage_dataset")
        selected = None
        if namespace or dataset:
            selected = {
                "namespace": text_field(body, "lineage_namespace", 512, strip=False),
                "name": text_field(body, "lineage_dataset", 512, strip=False),
            }
        snapshot = capture_portfolio(profile, source_password(body), table=table, target=target, as_of=as_of)
        dbt = state.dbt_report(owner, profile, table, before=until)
        runs = [] if selected is None else [
            {name: run[name] for name in ("id", "job", "run_id", "event_at", "status")}
            for run in state.investigations.runs(owner, before=until, output=selected, compact=True)
            if run["status"] == "COMPLETE"
        ]
        return state.investigations.save(owner, "passport", {
            "format": "portfolio-closing-v1", "source": {
                "id": profile["id"], "engine": profile["engine"], "label": profile["label"], "table": table,
                "identity": source_identity(profile),
            },
            "date": target.isoformat(), "as_of": until, "requested_as_of": as_of.isoformat(),
            "snapshot": snapshot, "dbt": dbt if dbt and dbt["status"] == "available" else None,
            "lineage_dataset": selected, "lineage_runs": runs,
        })

    def compare_marts(self, owner, body):
        state = self.server.state
        request, _, passwords = comparison_inputs(state, owner, body)
        return state.investigations.save(owner, "reconciliation", compare_owned(state, owner, request, passwords))

    def investigation_route(self, owner, path, body):
        state = self.server.state
        store = state.investigations
        base = "/api/investigations/"
        if path == base + "bank-ml" and body is None:
            return Response((STATIC / "bank-ml.json").read_bytes(), media_type="application/json")
        if path == base + "reconciliations/jobs" and body is not None:
            request_key = UUID(text_field(body, "request_id", 36)).hex
            request, profiles, passwords = comparison_inputs(state, owner, body)
            return self.json(202, self.server.jobs.submit(
                owner, profiles["left"], request_key, request, passwords, secondary=profiles["right"],
            ))
        if path == base + "runs" and body is None:
            return self.json(200, store.runs(owner, compact=True))
        match = re.fullmatch(base + r"runs/([a-f0-9]{32})", path)
        if match and body is None:
            runs = store.runs(owner, match[1])
            if not runs:
                raise RequestError(404, "Запуск не найден.")
            return self.json(200, runs[0])
        if path == base + "events" and body is not None:
            events = body.get("events")
            if not isinstance(events, list) or not 1 <= len(events) <= 100 or not all(isinstance(e, dict) for e in events):
                raise ValueError("Передай от одного до 100 событий OpenLineage в поле events.")
            return self.json(200, {"accepted": store.ingest(owner, events)})

        match = re.fullmatch(base + r"demo/([a-z-]+)", path)
        if match and body is None:
            return self.json(200, demo_incident(match[1]))
        if path == base + "ask" and body is not None:
            question = text_field(body, "question", 700)
            kind = text_field(body, "kind")
            key = text_field(body, "id", 64)
            if kind == "demo":
                report = demo_incident(key)
            elif kind == "run":
                report = next(iter(store.runs(owner, key)), None)
            elif kind in {"passport", "reconciliation"}:
                report = store.get(owner, kind, key)
            else:
                raise ValueError("Выбери расследование, паспорт, сверку или запуск.")
            if report is None:
                raise RequestError(404, "Материалы расследования не найдены.")
            return self.json(200, investigation_answer(question, evidence_for(kind, report)))

        match = re.fullmatch(base + r"(passports|reconciliations)(?:/([a-f0-9]{32})(/verify)?)?", path)
        if match:
            collection, key, verify = match.groups()
            kind = "passport" if collection == "passports" else "reconciliation"
            if key is None:
                if body is None:
                    return self.json(200, store.list(owner, kind))
                make = self.portfolio_passport if kind == "passport" else self.compare_marts
                return self.json(201, make(owner, body))
            report = store.get(owner, kind, key)
            if report is None:
                raise RequestError(404, "Отчёт не найден.")
            if not verify and body is None:
                return self.json(200, report)
            if verify and kind == "passport" and body is not None:
                source = report["source"]
                profile = state.connection(owner, source["id"])
                if source_identity(profile) != source["identity"]:
                    raise RequestError(409, "Сохранившееся подключение отличается от источника паспорта.")
                target = date.fromisoformat(report["date"])
                as_of = datetime.fromisoformat(report["requested_as_of"])
                current = capture_portfolio(profile, source_password(body), table=source["table"],
                                            target=target, as_of=as_of)
                status = "reproduced" if current == report["snapshot"] else "changed"
                return self.json(200, {"status": status, "input_sha256": current["input_sha256"],
                                       "report": current["report"]})
        raise RequestError(404, "Действие расследования не найдено.")

    def body(self):
        try:
            payload = json.loads(self.content)
        except (ValueError, RecursionError) as error:
            raise RequestError(400, "Не удалось прочитать запрос.") from error
        if not isinstance(payload, dict):
            raise RequestError(400, "Ожидается объект JSON.")
        return payload

    def dbt_upload(self):
        state = self.server.state
        user = state.user(self.token())
        if not user:
            raise RequestError(401, "Войди в рабочее пространство.")
        body = self.body()
        owner = user[0]
        profile = state.connection(owner, body.get("id"))
        snapshot = import_artifacts(body.get("manifest"), body.get("run_results"), profile["engine"])
        added = state.save_dbt_lineage(owner, profile, snapshot)
        return self.json(201 if added else 200, {
            "invocation_id": snapshot["invocation_id"], "generated_at": snapshot["generated_at"],
        })

    def excel_upload(self, *, preview, repair):
        state = self.server.state
        user = state.user(self.token())
        if not user:
            raise RequestError(401, "Войди в рабочее пространство.")
        formats = {EXCEL_MIME: ".xlsx", CSV_MIME: ".csv", **{v:"."+k for k,v in RECORD_MIME.items()}}
        suffix = formats.get(self.headers.get("content-type", "").split(";")[0].strip().lower())
        if not suffix:
            raise RequestError(415, "Ожидается файл Excel, CSV, JSON, JSONL, NDJSON или XML.")
        filename = unquote(self.headers.get("X-DataGuard-Filename", ""), errors="strict").strip()
        if (not len(suffix) < len(filename) <= 180 or not filename.casefold().endswith(suffix)
                or any(character in filename for character in "/\\")
                or any(ord(character) < 32 for character in filename)):
            raise ValueError("Укажи имя файла с расширением, соответствующим формату.")
        content = self.content
        if self.request.url.path == "/api/excel/inspect":
            from .mart_standard import inspect_upload
            if self.headers.get("X-DataGuard-Replace") is not None or self.headers.get("X-DataGuard-Repair") is not None:
                raise ValueError("Для проверки структуры выбери файл без замены.")
            root = state.sandbox_file(user[0], uuid4().hex).parent
            result = inspect_upload(root, suffix[1:], content)
            if state.user(self.token()) != user:
                raise RequestError(401, "Сессия завершена. Войди снова.")
            return self.json(200, result)
        project = unquote(self.headers.get("X-DataGuard-Project", ""), errors="strict").strip() or "Личное"
        if len(project) > 128 or any(ord(char) < 32 for char in project):
            raise ValueError("Укажи название проекта длиной до 128 символов.")
        result = state.import_excel(user[0], filename, content, project=project, preview=preview,
                                    repair_token=self.headers.get("X-DataGuard-Repair", "") if repair else None,
                                    replace=self.headers.get("X-DataGuard-Replace"),session=session_hash(self.token()))
        if state.user(self.token())!=user:
            raise RequestError(401,"Сессия завершена. Войди снова.")
        return self.json(200 if preview else 201, result)

    def download_parquet(self, owner, job_id):
        job = self.server.jobs.get(owner, job_id)
        metadata = (job["result"] or {}).get("parquet")
        artifact = saved_parquet(report_folder(self.server.state.path, owner), metadata)
        if artifact is None:
            raise RequestError(404, "Выгрузка Parquet недоступна для этого расчёта.")
        try:
            stream = artifact.open("rb")
            size = os.fstat(stream.fileno()).st_size
            if size != metadata["size_bytes"]:
                stream.close()
                raise RequestError(404, "Выгрузка Parquet недоступна для этого расчёта.")

            def chunks():
                with stream:
                    yield from iter(lambda: stream.read(65536), b"")

            return StreamingResponse(chunks(), media_type=PARQUET_MIME, headers={
                "Content-Length": str(size), "Content-Disposition": f'attachment; filename="dataguard-cohort-{job_id}.parquet"',
            })
        except FileNotFoundError as error:
            raise RequestError(404, "Выгрузка Parquet недоступна для этого расчёта.") from error

    def route(self, path, body):
        state = self.server.state
        token = self.token()
        if path in {"/api/signup", "/api/login"} and body is not None:
            signup = path.endswith("signup")
            if signup and self.server.signup_mode != "open":
                if self.server.signup_mode == "closed":
                    raise RequestError(403, "Регистрация закрыта.")
                code = body.get("signup_code")
                if not isinstance(code, str) or not hmac.compare_digest(
                    code.encode("utf-8", errors="surrogatepass"), self.server.signup_code,
                ):
                    raise RequestError(403, "Укажи действующий код приглашения.")
            username, new_token = state.authenticate(body, signup)
            state.logout(token)
            return self.json(201 if signup else 200, {"username": username}, (new_token, SESSION_SECONDS))
        if path == "/api/logout" and body is not None:
            state.logout(token)
            return self.json(200, {}, ("", 0))

        user = state.user(token)
        if path == "/api/session" and body is None:
            session = {"username": user[1]} if user else {}
            if self.server.signup_mode != "open":
                session["signup"] = self.server.signup_mode
            return self.json(200, session)
        if not user:
            raise RequestError(401, "Войди в рабочее пространство.")
        owner = user[0]
        if path.startswith("/api/monitor/schema/") and body is not None:
            from .schema_monitor import schema_action
            result = schema_action(self.server, user, path.rsplit("/", 1)[1], body, RequestError,
                                   source_password(body), session_hash(token))
            if state.user(token) != user:
                raise RequestError(401, "Сессия завершена. Войди снова.")
            return self.json(200, result)
        if path == "/api/monitors" and body is None:
            return self.json(200, state.list_monitors(owner))
        if path == "/api/monitor/settings" and body is not None:
            profile = state.connection(owner, body.get("id"))
            table = text_field(body, "table", 256, strip=False)
            interval = body.get("interval_seconds")
            enabled = body.get("enabled")
            if "interval_seconds" in body and (type(interval) is not int or not MIN_INTERVAL <= interval <= MAX_INTERVAL):
                raise ValueError(f"Укажи интервал от {MIN_INTERVAL} до {MAX_INTERVAL} секунд.")
            mode, revision = body.get("mode"), body.get("revision")
            if "mode" in body and (mode not in ("auto", "basic") or not isinstance(revision, str)):
                raise ValueError("Проверь выбранный набор проверок и обнови обзор.")
            if ("enabled" in body and type(enabled) is not bool) or (interval is None and enabled is None and mode is None):
                raise ValueError("Укажи интервал или состояние мониторинга.")
            return self.json(200, state.edit_monitor(owner, profile["id"], table, interval=interval, enabled=enabled,
                                                     mode=mode, revision=revision))
        if path == "/api/monitor/incidents" and body is None:
            query = parse_qs(self.request.url.query, max_num_fields=4)
            after = query.get("after", [None])[0]
            if after is not None and not re.fullmatch(r"[0-9]{1,18}", after):
                raise RequestError(400, "Недопустимый номер события.")
            return self.json(200, state.monitor_incidents(owner, int(after) if after is not None else None))
        incident = re.fullmatch(r"/api/monitor/incidents/([0-9]{1,18})", path)
        if incident and body is None:
            return self.json(200, state.monitor_incident_details(owner, int(incident[1])))
        if path == "/api/monitor/pause" and body is not None:
            profile = state.connection(owner, body.get("id"))
            state.edit_monitor(owner, profile["id"], text_field(body, "table", 256, strip=False),
                               enabled=False, required=False)
            return self.json(200, {"paused": True})
        if path == "/api/monitor-demo" and body is not None:
            scenario = text_field(body, "scenario", 32)
            if scenario not in SCENARIOS:
                raise RequestError(404, "Сценарий не найден.")
            label, table = SCENARIOS[scenario]
            source = state.import_excel(owner, label + ".xlsx", demo_workbook(scenario), demo_scenario=scenario,
                                        session=session_hash(self.token()))
            return self.json(201, {"id": source["id"], "table": table, "label": label})
        if path == "/api/monitor-demo/stage" and body is not None:
            profile = state.connection(owner, body.get("id"))
            scenario = profile.get("_monitor_demo")
            if scenario not in SCENARIOS:
                raise RequestError(404, "Учебное подключение не найдено.")
            stage = text_field(body, "stage", 10)
            if stage not in {"fault", "recover"}:
                raise RequestError(400, "Выбери сбой или исправление.")
            table = SCENARIOS[scenario][1]
            with state.transaction() as db:
                active = db.execute("""
                    SELECT 1 FROM mart_watch_settings WHERE connection_id = ? AND table_name = ? AND enabled = 1
                """, (profile["id"], table)).fetchone()
            if active is None:
                raise RequestError(409, "Сначала настрой интервал и подключи мониторинг.")
            publish_demo(profile["_sandbox_path"], scenario, faulty=stage == "fault")
            return self.json(200, {"stage": stage})
        if path.startswith("/api/investigations/"):
            return self.investigation_route(owner, path, body)
        if path == "/api/connections" and body is None:
            return self.json(200, state.connections(owner))
        if path == "/api/import-log" and body is None:
            return self.json(200, state.import_log(owner))
        if path == "/api/connections" and body is not None:
            return self.json(201, state.add_connection(owner, validate_connection(body)))
        if path == "/api/connections/delete" and body is not None:
            state.connection(owner, body.get("id"), remove=True)
            return self.json(200, {})
        if path == "/api/dbt/lineage" and body is not None:
            profile = state.connection(owner, body.get("id"))
            table = text_field(body, "table", 256, strip=False)
            return self.json(200, state.dbt_report(owner, profile, table))
        jobs = self.server.jobs
        if path == "/api/jobs" and body is None:
            return self.json(200, jobs.list(owner))
        action = re.fullmatch(r"/api/jobs/([a-f0-9]{32})(?:/(retry|cancel|parquet))?", path)
        if action:
            job_id, operation = action.groups()
            if body is None and operation is None:
                return self.json(200, jobs.get(owner, job_id))
            if body is None and operation == "parquet":
                return self.download_parquet(owner, job_id)
            if body is not None and operation == "retry":
                job = jobs.get(owner, job_id)
                password = source_password(body)
                if job.get("kind") == "reconciliation":
                    password = {"left": password, "right": source_password({"password": body.get("right_password", "")})}
                return self.json(202, jobs.retry(owner, job_id, password))
            if body is not None and operation == "cancel":
                return self.json(200, jobs.cancel(owner, job_id))
        risk = path == "/api/jobs/portfolio-risk"
        snapshot_paths = {"/api/monthly-reporting", "/api/monthly-cohort", "/api/jobs/monthly-cohort",
                          "/api/jobs/portfolio-risk"}
        if path in ({"/api/tables", "/api/profile", "/api/mart-history", "/api/jobs/mart-history"} | snapshot_paths) and body is not None:
            profile = state.connection(owner, body.get("id"))
            if profile["engine"] == "sqlite":
                profile["_owner"] = user[1]
            password = source_password(body)
            if path == "/api/tables":
                return self.json(200, list_tables(profile, password))
            table = text_field(body, "table", 256, strip=False)
            if profile["engine"] == "duckdb" and table not in {sheet["table"] for sheet in profile["sheets"]}:
                raise RequestError(404, "Лист не найден в выбранной книге.")
            if path == "/api/profile":
                register_monitor = body.get("monitor", False)
                use_model = body.get("use_model", False)
                interval = body.get("interval_seconds")
                if type(register_monitor) is not bool or type(use_model) is not bool:
                    raise ValueError("Опции мониторинга и агента должны быть логическими значениями.")
                if interval is not None and (not register_monitor or type(interval) is not int
                                             or not MIN_INTERVAL <= interval <= MAX_INTERVAL):
                    raise ValueError(f"Интервал мониторинга должен быть от {MIN_INTERVAL} до {MAX_INTERVAL} секунд.")
                options = {}
                if use_model:
                    model = os.environ.get("DATAGUARD_OLLAMA_MODEL")
                    options["role_advisor"] = lambda context, allowed: ask_column_roles(model, context, allowed)
                limit = body.get("limit", 300)
                report = profile_table(profile, password, table, limit, **options)
                report["monitoring"] = state.observe_mart(owner, profile["id"], table, report, register=register_monitor,
                                                           interval=interval, limit=limit, requires_secret=bool(password),
                                                           source_key=profile.get("_sandbox_key"))
                from .rule_api import remember_schema
                remember_schema(state, owner, profile, table, report, password)
                report["monitor_demo"] = profile.get("_monitor_demo")
                lineage = state.dbt_report(owner, profile, table)
                if lineage is not None:
                    report["dbt_lineage"] = lineage
                return self.json(200, report)
            try:
                target = date.fromisoformat(text_field(body, "date", 10))
            except ValueError as error:
                raise ValueError("Укажи операционную дату в формате YYYY-MM-DD.") from error
            if path in snapshot_paths:
                try:
                    as_of = datetime.fromisoformat(text_field(body, "as_of", 40))
                except ValueError as error:
                    raise ValueError("Укажи момент доступности в формате ISO 8601 с часовым поясом.") from error
                if as_of.utcoffset() is None:
                    raise ValueError("Укажи часовой пояс момента доступности.")
                if path.startswith("/api/jobs/"):
                    cutoff = snapshot_cutoff if risk else monthly_cutoff
                    cutoff(profile["engine"], target, as_of)
                    if profile["auth"] == "LDAP" and not password:
                        raise ValueError("Для LDAP введи пароль от кластера.")
                    request_key = UUID(text_field(body, "request_id", 36)).hex
                    request = {"table": table, "date": target.isoformat(), "as_of": as_of.isoformat()}
                    if risk:
                        request["kind"] = "portfolio-risk"
                    else:
                        request["metric"] = text_field(body, "metric", 256, strip=False)
                        parquet = body.get("parquet", False)
                        if type(parquet) is not bool:
                            raise ValueError("Укажи, нужна ли детализация в Parquet.")
                        if parquet:
                            request["parquet"] = True
                    return self.json(202, jobs.submit(owner, profile, request_key, request, password))
                metric = text_field(body, "metric", 256, strip=False)
                if path == "/api/monthly-cohort":
                    return self.json(200, profile_monthly_cohort(
                        profile, password, table=table, target=target, as_of=as_of, metric=metric,
                    ))
                return self.json(200, profile_monthly_reporting(
                    profile, password, table=table, target=target, as_of=as_of,
                    client_id=text_field(body, "client_id", strip=False),
                    metric=metric, history_months=body.get("history_months", 24),
                ))
            optional_columns = {
                name: None if body.get(name) in (None, "") else text_field(body, name, 256, strip=False)
                for name in ("null_column", "mean_column")
            }
            day_column = text_field(body, "day_column", 256, strip=False)
            history_days = body.get("history_days", 90)
            if path == "/api/jobs/mart-history":
                if type(history_days) is not int or not 1 <= history_days <= 366 or target.toordinal() <= history_days:
                    raise ValueError("Укажи допустимое окно истории от 1 до 366 дней.")
                if profile.get("auth") == "LDAP" and not password:
                    raise ValueError("Для LDAP введи пароль от кластера.")
                if profile["engine"] == "sqlite":
                    raise ValueError("Для файла SQLite используй интерактивный профиль.")
                request_key = UUID(text_field(body, "request_id", 36)).hex
                request = {"kind": "mart-history", "table": table, "date": target.isoformat(),
                           "day_column": day_column, "history_days": history_days, **optional_columns}
                return self.json(202, jobs.submit(owner, profile, request_key, request, password))
            return self.json(200, profile_mart_history(profile, password, table=table, day_column=day_column,
                                                       target=target, history_days=history_days, **optional_columns))
        raise RequestError(404, "Страница не найдена.")


class WorkspaceServer:
    jobs = None
    agent_memory = None
    state_lock = None
    monitor_worker = None
    rule_worker = None
    archive_worker = None
    http = None

    def __init__(self):
        self.schema_key = secrets.token_bytes(32)
        self.request_slots = BoundedSemaphore(24)
        self.stream_slots = BoundedSemaphore(8)
        self.monitor_stop = Event()
        self.stopped = Event()
        self.stopped.set()
        self.socket = socket.socket()
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.server_close()

    def serve_forever(self, poll_interval=None):
        self.stopped.clear()
        try:
            self.http.run(sockets=[self.socket])
        finally:
            self.stopped.set()

    def shutdown(self):
        self.monitor_stop.set()
        if self.archive_worker is not None:
            self.state.archive_wake.set()
        if self.http:
            self.http.should_exit = True
        self.stopped.wait()

    def server_close(self):
        self.shutdown()
        self.socket.close()
        try:
            if self.archive_worker is not None:
                self.archive_worker.join()
                self.archive_worker = None
            if self.monitor_worker is not None:
                self.monitor_worker.join()
                self.monitor_worker = None
            if self.rule_worker is not None:
                for thread in self.rule_worker.threads:
                    thread.join()
                self.rule_worker = None
            if self.jobs is not None:
                self.jobs.close()
                self.jobs = None
        finally:
            try:
                if self.agent_memory is not None:
                    self.agent_memory.close()
                    self.agent_memory = None
            finally:
                if self.state_lock is not None:
                    self.state_lock.close()
                    self.state_lock = None


def lock_state_file(stream):
    try:
        if os.name == "nt":
            import msvcrt

            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        if error.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
            raise OSError("Рабочее пространство уже запущено с этой базой состояния.") from error
        raise


def normalize_public_origin(origin):
    if origin is None:
        return None
    message = "Публичный адрес DataGuard должен быть HTTPS-адресом без пути, параметров и логина."
    if not HTTPS_ORIGIN.fullmatch(origin):
        raise ValueError(message)
    try:
        address = urlsplit(origin)
        port = address.port
    except ValueError as error:
        raise ValueError(message) from error
    if port == 0:
        raise ValueError(message)
    host = address.netloc.lower()
    if port is not None:
        host = host.rsplit(":", 1)[0]
    return f"https://{host}" if port in (None, 443) else f"https://{host}:{port}"


def create_server(port, state_path, *, public_origin=None, signup_code=None, archive_transport=None,
                  archive_online=None):
    public = normalize_public_origin(public_origin)
    server = WorkspaceServer()
    try:
        path = Path(state_path).resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        server.state_lock = path.with_suffix(path.suffix + ".lock").open("a+b")
        lock_state_file(server.state_lock)
        server.socket.bind(("127.0.0.1", port))
        server.server_port = server.socket.getsockname()[1]
        server.public_origin = public
        server.origin = public or f"http://127.0.0.1:{server.server_port}"
        server.expected_host = urlsplit(server.origin).netloc
        server.signup_code = signup_code.encode("utf-8") if signup_code else None
        server.signup_mode = "invite" if server.signup_code else ("closed" if public else "open")
        server.lineage_owner = os.environ.get("DATAGUARD_LINEAGE_OWNER", "").strip().casefold()
        lineage_key = os.environ.get("DATAGUARD_LINEAGE_TOKEN")
        server.lineage_token = f"Bearer {lineage_key}".encode() if lineage_key else None
        from .workspace_api import create_workspace_app

        server.state = State(path)
        server.app = server.agent_app = create_workspace_app(server, WorkspaceRequest, FILES, RequestError, SESSION_COOKIE)
        config = uvicorn.Config(server.app, access_log=False, log_config=None, proxy_headers=False, ws="none",
                                lifespan="off", server_header=False, http="h11", timeout_keep_alive=5)
        server.http = uvicorn.Server(config)
        server.socket.listen(128)
        server.jobs = AnalysisJobs(server.state, lambda *args, **kwargs: analyze_job(*args, state=server.state, **kwargs),
                                   workers=2)
        server.monitor_worker = MonitorWorker(server.state, server.monitor_stop, server.jobs)
        from .rule_worker import RuleWorker
        server.rule_worker = RuleWorker(server.state, server.monitor_stop, server.jobs)
        if archive_online is None:
            archive_online = os.environ.get("DATAGUARD_ARCHIVE_OFFLINE", "") != "1"
        server.state.archive_online = archive_online
        if archive_online:
            server.archive_worker = regulatory_archive.ArchiveWorker(server.state, server.monitor_stop, archive_transport)
        try:
            server.agent_memory = AgentMemory(server.state)
        except ImportError:
            pass
    except Exception:
        server.server_close()
        raise
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--state", type=Path, default=Path("var/workspace.sqlite3"))
    parser.add_argument("--public-origin", default=os.environ.get("DATAGUARD_PUBLIC_ORIGIN"))
    args = parser.parse_args()
    try:
        server = create_server(
            args.port, args.state, public_origin=args.public_origin, signup_code=os.environ.get("DATAGUARD_SIGNUP_CODE"),
        )
    except ValueError as error:
        parser.error(str(error))
    with server:
        print(f"DataGuard AI: {server.origin}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
