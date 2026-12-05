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
from datetime import date, datetime
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import UUID, uuid4

from .analysis_jobs import AnalysisJobError, AnalysisJobs
from .dbt_lineage import HISTORY_LIMIT, MAX_ARTIFACT_BYTES, build_history, import_artifacts, mart_lineage
from .excel_source import EXCEL_IMPORT_VERSION, EXCEL_MIME, MAX_UPLOAD_BYTES, import_workbook
from .parquet_reports import PARQUET_MIME, report_folder, saved_parquet, write_cohort_parquet
from .table_source import (
    SourceError,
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


def analyze_job(profile, password, request, *, parquet_folder=None):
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

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            yield db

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

    def dbt_report(self, owner, profile, table):
        with self.transaction() as db:
            rows = db.execute("""
                WITH runs AS (
                    SELECT connection_id, generated_at, graph FROM dbt_lineage WHERE connection_id = ?
                    UNION ALL
                    SELECT connection_id, generated_at, graph FROM dbt_lineage_history WHERE connection_id = ?
                )
                SELECT runs.graph FROM runs JOIN connections AS c ON c.id = runs.connection_id
                WHERE c.user_id = ? ORDER BY runs.generated_at DESC
            """, (profile["id"], profile["id"], owner)).fetchall()
        if not rows:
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

    def import_excel(self, owner, filename, content):
        key = uuid4().hex
        path = self.sandbox_file(owner, key)
        try:
            sheets = import_workbook(content, path)
            profile = {"engine": "duckdb", "auth": "LOCAL", "schema": "main", "database": filename,
                       "label": filename, "sheets": sheets, "_sandbox_key": key,
                       "_excel_sha256": hashlib.sha256(content).hexdigest(),
                       "_excel_import_version": EXCEL_IMPORT_VERSION}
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
                    SELECT 1 FROM analysis_jobs WHERE connection_id = ? AND status IN ('queued', 'running')
                """, (key,)).fetchone():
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
                return self.json(202, jobs.retry(owner, job_id, source_password(body)))
            if body is not None and operation == "cancel":
                return self.json(200, jobs.cancel(owner, job_id))
        risk = path == "/api/jobs/portfolio-risk"
        snapshot_paths = {"/api/monthly-reporting", "/api/monthly-cohort", "/api/jobs/monthly-cohort",
                          "/api/jobs/portfolio-risk"}
        if path in ({"/api/tables", "/api/profile", "/api/mart-history"} | snapshot_paths) and body is not None:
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
                report = profile_table(profile, password, table, body.get("limit", 300))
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
            return self.json(200, profile_mart_history(
                profile, password, table=table, day_column=text_field(body, "day_column", 256, strip=False),
                target=target, history_days=body.get("history_days", 90), **optional_columns,
            ))
        raise RequestError(404, "Страница не найдена.")

    def handle_request(self, post):
        try:
            hosts = self.headers.get_all("Host", [])
            if [host.lower() for host in hosts] != [self.server.expected_host]:
                raise RequestError(403, "Открой DataGuard по адресу рабочего пространства.")
            if post and self.headers.get_all("Origin") != [self.server.origin]:
                raise RequestError(403, "Запрос отклонён. Повтори действие на странице DataGuard.")
            path = urlsplit(self.path).path
            if not post and path == "/healthz":
                return self.json(200, {"status": "ok"})
            if post and path == "/api/excel":
                return self.excel_upload()
            if post and path == "/api/dbt/import":
                return self.dbt_upload()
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


class WorkspaceServer(HTTPServer):
    jobs = None
    state_lock = None

    def server_close(self):
        try:
            if self.jobs is not None:
                self.jobs.close()
                self.jobs = None
        finally:
            if self.state_lock is not None:
                self.state_lock.close()
                self.state_lock = None
            super().server_close()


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
        server.server_activate()
        server.state = State(path)
        server.jobs = AnalysisJobs(server.state, analyze_job)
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
