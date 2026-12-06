"""DataGuard workspace for user-owned connections and mart reports."""

import argparse
import errno
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import date, datetime, timezone
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore, Event
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import UUID, uuid4

from .analysis_jobs import AnalysisJobError, AnalysisJobs
from .agent_memory import AgentMemory
from .dbt_lineage import HISTORY_LIMIT, MAX_ARTIFACT_BYTES, build_history, import_artifacts, mart_lineage
from .excel_source import EXCEL_IMPORT_VERSION, EXCEL_MIME, MAX_UPLOAD_BYTES, import_workbook
from .investigations import (
    MAX_LINEAGE_BYTES, InvestigationStore, canonical, demo_incident, evidence_for, investigation_answer, utc_stamp,
)
from .monitoring import (
    LABELS, MAX_INTERVAL, MIN_INTERVAL, MonitorWorker, credential_key, describe_observation, migrate_incidents,
    observation_conditions, schedule_status, transition,
)
from .monitor_demo import SCENARIOS, demo_workbook, publish_demo
from .parquet_reports import PARQUET_MIME, report_folder, saved_parquet, write_cohort_parquet
from .reconciliation import reconcile
from .relational import SourceInputError
from .schema_assistant import ask_column_roles
from .table_source import (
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
            migrate_incidents(db)
            if "enabled" not in {row[1] for row in db.execute("PRAGMA table_info(mart_watch_settings)")}:
                db.execute("ALTER TABLE mart_watch_settings ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1")
        self.investigations = InvestigationStore(self.transaction)

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            yield db

    def observe_mart(self, owner, connection_id, table, report, *, register,
                     interval=None, limit=300, requires_secret=False, scheduled_source=None, scheduled_at=None):
        with self.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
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
            accounting = report.get("accounting")
            full_accounting = accounting is not None and accounting["complete"]
            sample = report["sample"]
            row_count = accounting["rows"] if full_accounting else (sample["rows"] if not sample["limited"] else None)
            snapshot = {
                "schema": sorted([field["name"], field["type"]] for field in report["columns"])
                if not report["columns_limited"] else None,
                "row_count": row_count,
                "sample_has_rows": sample["rows"] > 0,
                "sample_rows": sample["rows"],
                "accounting_findings": {item["id"]: item["violations"] for item in report["checks"]}
                if full_accounting and accounting["rows"] else None,
                "accounting_checks": [
                    {key: item[key] for key in ("id", "label", "evaluated", "violations")} for item in report["checks"]
                ] if full_accounting else [],
            }
            changes = []
            last_change = None
            before = {}
            if previous is not None:
                before = json.loads(previous[2])
                for key in ("baseline_schema", "has_had_rows", "active_issues", "accounting_open_checks"):
                    if key in before:
                        snapshot[key] = before[key]
                last_change = before.get("last_change")
                for key in ("schema", "row_count", "accounting_findings"):
                    if before.get(key) is not None and snapshot[key] is not None and before[key] != snapshot[key]:
                        changes.append(key + "_changed")
            observations = 1 if previous is None else previous[0] + 1
            observed = datetime.now(timezone.utc).isoformat()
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
                conditions = observation_conditions(snapshot, before)
                snapshot["active_issues"] = transition(db, owner, connection_id, table, observed, before, conditions, snapshot)
                db.execute("UPDATE mart_monitors SET snapshot = ? WHERE connection_id = ? AND table_name = ?",
                           (json.dumps(snapshot, ensure_ascii=False), connection_id, table))
            return {
                "observations": observations, "observed_at": observed,
                "previous_at": previous[1] if previous is not None else None, "changes": changes,
                "row_count": snapshot["row_count"], "last_change": last_change,
                "interval_seconds": schedule[0] if schedule else None,
                "schedule_status": schedule_status(schedule[3], secret_key) if schedule else "manual",
                "credential_env": secret_key,
            }

    def monitor_failed(self, owner, connection_id, table, stored_profile, due_at):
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
                before["active_issues"] = transition(db, owner, connection_id, table, observed, before,
                                                     {"source_unavailable": True}, before)
                db.execute("UPDATE mart_monitors SET snapshot = ? WHERE connection_id = ? AND table_name = ?",
                           (json.dumps(before, ensure_ascii=False), connection_id, table))

    def monitor_incidents(self, owner, after=None):
        with self.transaction() as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("""
                SELECT id, incident_id, connection_id, table_name, observed_at, code, status
                FROM monitor_incidents WHERE user_id = ? AND (? IS NULL OR id > ?)
                ORDER BY id """ + ("DESC" if after is None else "ASC") + " LIMIT 50",
                (owner, after, after)).fetchall()
            return [{**dict(row), "label": LABELS[row["code"]]} for row in (reversed(rows) if after is None else rows)]

    def monitor_incident_details(self, owner, event):
        with self.transaction() as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("""
                SELECT id, incident_id, connection_id, table_name, observed_at, code, status, evidence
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
            "code": latest["code"], "label": LABELS[latest["code"]], "status": latest["status"],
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
        return {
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

    def edit_monitor(self, owner, connection_id, table, *, interval=None, enabled=None, required=True):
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
            if (interval, enabled) == (current["interval_seconds"], current["enabled"]):
                return self.monitor_item(owner, current)
            db.execute("""
                UPDATE mart_watch_settings SET interval_seconds = ?, enabled = ?, next_at = ?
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

    def user(self, token):
        if not token:
            return None
        with self.transaction() as db:
            return db.execute("""
                SELECT users.id, users.username FROM users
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
            return [self.public_connection(key, json.loads(profile)) for key, profile in rows]

    @staticmethod
    def public_connection(key, profile):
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
            return [dict(row) for row in db.execute("""
                SELECT status, resource, sheets, rows, created_at
                FROM workspace_audit WHERE user_id = ? AND kind = 'xlsx' ORDER BY id DESC LIMIT 20
            """, (owner,))]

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

    def import_excel(self, owner, filename, content, *, demo_scenario=None):
        key = uuid4().hex
        path = self.sandbox_file(owner, key)
        try:
            sheets = import_workbook(content, path)
            profile = {"engine": "duckdb", "auth": "LOCAL", "schema": "main", "database": filename,
                       "label": filename, "sheets": sheets, "_sandbox_key": key,
                       "_excel_sha256": hashlib.sha256(content).hexdigest(),
                       "_excel_import_version": EXCEL_IMPORT_VERSION}
            if demo_scenario is not None:
                profile["_monitor_demo"] = demo_scenario
            with self.transaction() as db:
                connection_id = db.execute(
                    "INSERT INTO connections (user_id, profile) VALUES (?, ?)", (owner, json.dumps(profile)),
                ).lastrowid
                self.audit(db, owner, "xlsx", "imported", filename, len(sheets), sum(sheet["rows"] for sheet in sheets))
        except Exception:
            path.unlink(missing_ok=True)
            with self.transaction() as db:
                self.audit(db, owner, "xlsx", "rejected", filename)
            raise
        return self.public_connection(connection_id, profile)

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
                if db.execute("""
                    SELECT 1 FROM analysis_jobs WHERE user_id = ? AND status IN ('queued', 'running')
                    AND (connection_id = ? OR json_extract(request, '$.right.id') = ?)
                """, (owner, key, key)).fetchone():
                    raise RequestError(409, "Дождись завершения фонового расчёта или отмени его в очереди.")
                self.audit(db, owner, "xlsx", "removed", profile["label"])
            if remove:
                db.execute("DELETE FROM connections WHERE id = ? AND user_id = ?", (key, owner))
        source = self.source_profile(owner, profile)
        if remove and profile["engine"] == "duckdb":
            Path(source["_sandbox_path"]).unlink(missing_ok=True)
        return {"id": key, **source}


FILES = {
    "/": (STATIC / "index.html", "text/html; charset=utf-8"),
    "/workspace.mjs": (STATIC / "workspace.mjs", "text/javascript; charset=utf-8"),
    "/agent_panel.mjs": (STATIC / "agent_panel.mjs", "text/javascript; charset=utf-8"),
    "/investigations.mjs": (STATIC / "investigations.mjs", "text/javascript; charset=utf-8"),
    "/workspace.css": (STATIC / "workspace.css", "text/css; charset=utf-8"),
    "/styles.css": (DEMO / "styles.css", "text/css; charset=utf-8"),
    "/demo/": (DEMO / "index.html", "text/html; charset=utf-8"),
    "/demo/styles.css": (DEMO / "styles.css", "text/css; charset=utf-8"),
    "/demo/app.mjs": (DEMO / "app.mjs", "text/javascript; charset=utf-8"),
    "/demo/models.mjs": (DEMO / "models.mjs", "text/javascript; charset=utf-8"),
    "/demo/demo.json": (DEMO / "demo.json", "application/json"),
}


class WorkspaceHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        # Skip standard request logging. Reports and credentials stay outside logs.
        pass

    def respond(self, status, content, content_type, cookie=None, *, file_size=None, filename=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content) if file_size is None else file_size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' https://fonts.googleapis.com; "
                         "font-src 'self' https://fonts.gstatic.com; form-action 'self'; frame-ancestors 'none'")
        if cookie is not None:
            value, age = cookie
            attributes = f"Path=/; HttpOnly; SameSite=Strict; Max-Age={age}"
            if self.server.public_origin:
                attributes += "; Secure"
            self.send_header("Set-Cookie", f"{SESSION_COOKIE}={value}; {attributes}")
        if filename is not None:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        if file_size is None:
            self.wfile.write(content)
        else:
            shutil.copyfileobj(content, self.wfile, length=64 * 1024)

    def json(self, status, data, cookie=None):
        self.respond(status, json.dumps(data, ensure_ascii=False, allow_nan=False).encode(), "application/json", cookie)

    def token(self):
        jar = SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie", ""))
        except CookieError:
            return None
        token = jar.get(SESSION_COOKIE)
        return token.value if token else None

    def monitor_stream(self, query):
        state = self.server.state
        token = self.token()
        user = state.user(token)
        if not user:
            raise RequestError(401, "Войди в рабочее пространство.")
        values = parse_qs(query, max_num_fields=4)
        cursor = self.headers.get("Last-Event-ID") or values.get("after", ["0"])[0]
        if not re.fullmatch(r"[0-9]{1,18}", cursor):
            raise RequestError(400, "Недопустимый номер события.")
        if not self.server.stream_slots.acquire(blocking=False):
            raise RequestError(503, "Достигнут лимит открытых трансляций.")
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.wfile.write(b"retry: 500\n: connected\n\n")
            self.wfile.flush()
            after = int(cursor)
            expires = time.monotonic() + 18
            heartbeat = time.monotonic() + 4
            while time.monotonic() < expires and not self.server.monitor_stop.is_set():
                if not state.user(token):
                    return
                for event in state.monitor_incidents(user[0], after):
                    after = event["id"]
                    self.wfile.write(f"id: {after}\nevent: incident\ndata: {canonical(event)}\n\n".encode())
                    self.wfile.flush()
                if time.monotonic() >= heartbeat:
                    self.wfile.write(b": alive\n\n")
                    self.wfile.flush()
                    heartbeat = time.monotonic() + 4
                self.server.monitor_stop.wait(0.35)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return
        finally:
            self.server.stream_slots.release()

    def accept_lineage(self):
        state = self.server.state
        token = self.server.lineage_token
        headers = self.headers.get_all("Authorization", [])
        if not token or len(headers) != 1 or not hmac.compare_digest(headers[0].encode("utf-8"), token):
            raise RequestError(401, "Требуется ключ приёмника OpenLineage.")
        with state.transaction() as db:
            owner = db.execute("SELECT id FROM users WHERE username=?", (self.server.lineage_owner,)).fetchone()
        if owner is None:
            raise RequestError(503, "Аккаунт приёмника OpenLineage не настроен.")
        return self.json(200, {"accepted": bool(state.investigations.ingest(owner[0], [self.lineage_body()]))})

    def lineage_body(self):
        timeout = self.connection.gettimeout()
        try:
            self.connection.settimeout(10)
            return self.body(MAX_LINEAGE_BYTES)
        except TimeoutError as error:
            raise RequestError(408, "Не удалось получить событие OpenLineage целиком.") from error
        finally:
            self.connection.settimeout(timeout)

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
            return self.respond(200, (STATIC / "bank-ml.json").read_bytes(), "application/json")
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

    def body(self, maximum=16000):
        if self.headers.get_content_type() != "application/json":
            raise RequestError(415, "Ожидается запрос JSON.")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as error:
            raise RequestError(400, "Некорректный запрос.") from error
        if not 1 <= length <= maximum:
            raise RequestError(413, "Некорректный размер запроса.")
        try:
            payload = json.loads(self.rfile.read(length))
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
        timeout = self.connection.gettimeout()
        try:
            self.connection.settimeout(10)
            body = self.body(MAX_ARTIFACT_BYTES)
        except TimeoutError as error:
            raise RequestError(408, "Не удалось получить артефакты dbt целиком.") from error
        finally:
            self.connection.settimeout(timeout)
        owner = user[0]
        profile = state.connection(owner, body.get("id"))
        snapshot = import_artifacts(body.get("manifest"), body.get("run_results"), profile["engine"])
        added = state.save_dbt_lineage(owner, profile, snapshot)
        return self.json(201 if added else 200, {
            "invocation_id": snapshot["invocation_id"], "generated_at": snapshot["generated_at"],
        })

    def excel_upload(self):
        state = self.server.state
        user = state.user(self.token())
        if not user:
            raise RequestError(401, "Войди в рабочее пространство.")
        if self.headers.get_content_type() != EXCEL_MIME:
            raise RequestError(415, "Ожидается файл Excel .xlsx.")
        filename = unquote(self.headers.get("X-DataGuard-Filename", ""), errors="strict").strip()
        if (not 6 <= len(filename) <= 180 or not filename.casefold().endswith(".xlsx")
                or any(character in filename for character in "/\\")
                or any(ord(character) < 32 for character in filename)):
            raise ValueError("Укажи имя файла Excel с расширением .xlsx.")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as error:
            raise RequestError(400, "Некорректный размер файла.") from error
        if not 1 <= length <= MAX_UPLOAD_BYTES:
            raise RequestError(413, "Размер файла .xlsx должен быть не больше 8 МБ.")
        timeout = self.connection.gettimeout()
        try:
            self.connection.settimeout(10)
            content = self.rfile.read(length)
        except TimeoutError as error:
            raise RequestError(408, "Не удалось получить файл целиком.") from error
        finally:
            self.connection.settimeout(timeout)
        if len(content) != length:
            raise RequestError(400, "Не удалось получить файл целиком.")
        return self.json(201, state.import_excel(user[0], filename, content))

    def download_parquet(self, owner, job_id):
        job = self.server.jobs.get(owner, job_id)
        metadata = (job["result"] or {}).get("parquet")
        artifact = saved_parquet(report_folder(self.server.state.path, owner), metadata)
        if artifact is None:
            raise RequestError(404, "Выгрузка Parquet недоступна для этого расчёта.")
        try:
            with artifact.open("rb") as stream:
                size = os.fstat(stream.fileno()).st_size
                if size != metadata["size_bytes"]:
                    raise RequestError(404, "Выгрузка Parquet недоступна для этого расчёта.")
                return self.respond(200, stream, PARQUET_MIME, file_size=size,
                                    filename=f"dataguard-cohort-{job_id}.parquet")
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
        if path == "/api/monitors" and body is None:
            return self.json(200, state.list_monitors(owner))
        if path == "/api/monitor/settings" and body is not None:
            profile = state.connection(owner, body.get("id"))
            table = text_field(body, "table", 256, strip=False)
            interval = body.get("interval_seconds")
            enabled = body.get("enabled")
            if "interval_seconds" in body and (type(interval) is not int or not MIN_INTERVAL <= interval <= MAX_INTERVAL):
                raise ValueError(f"Укажи интервал от {MIN_INTERVAL} до {MAX_INTERVAL} секунд.")
            if ("enabled" in body and type(enabled) is not bool) or (interval is None and enabled is None):
                raise ValueError("Укажи интервал или состояние мониторинга.")
            return self.json(200, state.edit_monitor(owner, profile["id"], table, interval=interval, enabled=enabled))
        if path == "/api/monitor/incidents" and body is None:
            query = parse_qs(urlsplit(self.path).query, max_num_fields=4)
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
            source = state.import_excel(owner, label + ".xlsx", demo_workbook(scenario), demo_scenario=scenario)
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
        if path == "/api/agent/search" and body is not None:
            question = text_field(body, "question", 700)
            if "incident_id" in body:
                incident_id = body["incident_id"]
                if type(incident_id) is not int or not 1 <= incident_id < 10 ** 18:
                    raise ValueError("Укажи допустимый номер инцидента.")
                detail = state.monitor_incident_details(owner, incident_id)
                response = investigation_answer(question, evidence_for("monitor", detail),
                                                use_model=body.get("use_model") is True)
                timeline = {str(event["id"]): event for event in detail["timeline"]}
                sources = []
                for item in response["evidence"]:
                    event = timeline[item["id"]]
                    sources.append({
                        "kind": "monitor_event", "ref": event["id"], "incident_id": detail["id"],
                        "project": f'Инцидент №{detail["id"]}',
                        "title": "Обнаружение" if event["status"] == "opened" else "Проверка восстановления",
                        "observed_at": event["observed_at"], "summary": item["text"],
                    })
                return self.json(200, {
                    "status": "ready", "mode": response["mode"], "decision": response["decision"],
                    "answer": sources[0]["summary"] if sources else None, "evidence": sources,
                })
            if self.server.agent_memory is None:
                raise RequestError(503, "Для памяти агента установи зависимости из deploy/requirements.txt.")
            project = text_field(body, "project", 256) if body.get("project") not in (None, "") else None
            result = self.server.agent_memory.search(owner, question, project)
            if body.get("use_model") is True and result["evidence"]:
                facts = {str(i): item for i, item in enumerate(result["evidence"])}
                chosen = investigation_answer(question, [
                    {"id": key, "text": item["title"] + " · " + item["summary"], "action": "inspect_run"}
                    for key, item in facts.items()
                ])
                if chosen["mode"] == "ollama":
                    result["mode"] = "ollama"
                    result["decision"] = chosen["decision"]
                    result["evidence"] = [facts[item["id"]] for item in chosen["evidence"]]
                    result["answer"] = result["evidence"][0]["summary"] if result["evidence"] else None
            return self.json(200, result)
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
                                                           interval=interval, limit=limit, requires_secret=bool(password))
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

    def handle_request(self, post):
        try:
            hosts = self.headers.get_all("Host", [])
            if [host.lower() for host in hosts] != [self.server.expected_host]:
                raise RequestError(403, "Открой DataGuard по адресу рабочего пространства.")
            url = urlsplit(self.path)
            path = url.path
            if not post and path == "/api/monitor/events":
                return self.monitor_stream(url.query)
            if post and path == "/api/v1/lineage":
                return self.accept_lineage()
            if post and self.headers.get_all("Origin") != [self.server.origin]:
                raise RequestError(403, "Запрос отклонён. Повтори действие на странице DataGuard.")
            if not post and path == "/healthz":
                return self.json(200, {"status": "ok"})
            if post and path == "/api/excel":
                return self.excel_upload()
            if post and path == "/api/dbt/import":
                return self.dbt_upload()
            if post and path == "/api/investigations/events":
                if not self.server.state.user(self.token()):
                    raise RequestError(401, "Войди в рабочее пространство.")
                return self.route(path, self.lineage_body())
            if path.startswith("/api/"):
                return self.route(path, self.body() if post else None)
            if not post and path in FILES:
                file, content_type = FILES[path]
                return self.respond(200, file.read_bytes(), content_type)
            raise RequestError(404, "Страница не найдена.")
        except (RequestError, AnalysisJobError) as error:
            self.json(error.status, {"error": str(error)})
        except ValueError as error:
            self.json(400, {"error": str(error)})
        except ImportError:
            self.json(503, {"error": "Драйвер источника не установлен. См. инструкции в README."})
        except SourceError as error:
            self.json(502, {"error": str(error)})
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:
            self.json(500, {"error": "Сервер не смог обработать запрос."})

    def do_GET(self):
        self.handle_request(False)

    def do_POST(self):
        self.handle_request(True)


class WorkspaceServer(ThreadingHTTPServer):
    daemon_threads = False
    jobs = None
    agent_memory = None
    state_lock = None
    monitor_worker = None

    def __init__(self, *args, **kwargs):
        self.request_slots = BoundedSemaphore(24)
        self.stream_slots = BoundedSemaphore(8)
        self.monitor_stop = Event()
        super().__init__(*args, **kwargs)

    def get_request(self):
        request, address = super().get_request()
        request.settimeout(20)
        return request, address

    def process_request(self, request, client_address):
        if not self.request_slots.acquire(blocking=False):
            try:
                request.settimeout(0.5)
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.request_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.request_slots.release()

    def server_close(self):
        self.monitor_stop.set()
        super().server_close()
        try:
            if self.monitor_worker is not None:
                self.monitor_worker.thread.join()
                self.monitor_worker = None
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


def create_server(port, state_path, *, public_origin=None, signup_code=None):
    public = normalize_public_origin(public_origin)
    server = WorkspaceServer(("127.0.0.1", port), WorkspaceHandler, bind_and_activate=False)
    try:
        path = Path(state_path).resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        server.state_lock = path.with_suffix(path.suffix + ".lock").open("a+b")
        lock_state_file(server.state_lock)
        server.server_bind()
        server.public_origin = public
        server.origin = public or f"http://127.0.0.1:{server.server_port}"
        server.expected_host = urlsplit(server.origin).netloc
        server.signup_code = signup_code.encode("utf-8") if signup_code else None
        server.signup_mode = "invite" if server.signup_code else ("closed" if public else "open")
        server.lineage_owner = os.environ.get("DATAGUARD_LINEAGE_OWNER", "").strip().casefold()
        lineage_key = os.environ.get("DATAGUARD_LINEAGE_TOKEN")
        server.lineage_token = f"Bearer {lineage_key}".encode() if lineage_key else None
        server.server_activate()
        server.state = State(path)
        server.monitor_worker = MonitorWorker(server.state, server.monitor_stop)
        server.jobs = AnalysisJobs(server.state, lambda *args, **kwargs: analyze_job(*args, state=server.state, **kwargs),
                                   workers=2)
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
