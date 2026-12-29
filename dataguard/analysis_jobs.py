"""Persist read-only analysis requests and schedule bounded worker threads."""

import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from threading import Condition, Thread
from uuid import uuid4

from .parquet_reports import report_folder, saved_parquet
from .relational import SourceInputError
from .table_source import SourceError


QUEUE_LIMIT = 12
OWNER_QUEUE_LIMIT = 4
REPORT_VERSION = "monthly-cohort-v1"
PORTFOLIO_RISK_VERSION = "portfolio-risk-v1"
INTERRUPTED = "Сервер остановился. Для повтора заново введи пароль кластера, если он нужен."
RETRYABLE = {"failed", "cancelled", "interrupted"}


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def now_ms():
    return time.time_ns() // 1_000_000


def report_version(request):
    kind = request.get("kind")
    if kind == "portfolio-risk":
        return PORTFOLIO_RISK_VERSION
    if kind == "mart-history":
        return "mart-history-v1"
    if kind == "reconciliation":
        return "reconciliation-v1"
    return REPORT_VERSION


def input_key(connection, request):
    if connection["engine"] != "duckdb" or "as_of" not in request or request.get("kind") == "reconciliation":
        return None
    workbook = connection.get("_excel_sha256") or connection["_sandbox_key"]
    cutoff = datetime.fromisoformat(request["as_of"]).astimezone(timezone.utc).isoformat()
    return digest(canonical_json({
        "analysis": report_version(request),
        "workbook": workbook,
        "import_version": connection.get("_excel_import_version", "legacy"),
        "schema": connection["schema"],
        "request": {**request, "as_of": cutoff},
    }))


class AnalysisJobError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class AnalysisJobs:
    def __init__(self, state, analyze, *, workers=1):
        self.state = state
        self.analyze = analyze
        self.condition = Condition()
        self.pending = {}
        self.active_scopes = set()
        self.closing = False
        with self.state.transaction() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS analysis_jobs (
                    id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    connection_id INTEGER REFERENCES connections(id) ON DELETE SET NULL,
                    connection_label TEXT NOT NULL,
                    request_key TEXT NOT NULL,
                    request TEXT NOT NULL,
                    version TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    queued_at_ms INTEGER,
                    started_at_ms INTEGER,
                    finished_at_ms INTEGER,
                    result TEXT,
                    result_digest TEXT,
                    input_key TEXT,
                    cached INTEGER NOT NULL DEFAULT 0,
                    error TEXT,
                    UNIQUE(user_id, request_key)
                );
                CREATE INDEX IF NOT EXISTS analysis_jobs_by_owner ON analysis_jobs(user_id, created_at);
                CREATE TABLE IF NOT EXISTS calculation_results (
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    digest TEXT NOT NULL,
                    body TEXT NOT NULL,
                    PRIMARY KEY (user_id, digest)
                );
            """)
            self.migrate_results(db)
            self.interrupt(db)
        self.workers = [
            Thread(target=self.run, name=f"dataguard-analysis-{index}", daemon=True)
            for index in range(workers)
        ]
        for worker in self.workers:
            worker.start()

    @staticmethod
    def scopes(owner, *connections):
        sources = {(conn["host"].lower(), conn["port"]) if conn.get("host") else (conn["id"],)
                   for conn in connections}
        return {("owner", owner), *(("source", *source) for source in sources)}

    def monitor_slot(self, owner, profile, connection_id):
        """Never hold the queue lock during I/O or wait on a busy coordinator."""
        return self.monitor_slots(owner,dict(profile,id=connection_id))

    @contextmanager
    def monitor_slots(self, owner, *connections):
        """Claim a set of related inputs together, without nested owner locks."""
        scopes = self.scopes(owner,*connections)
        with self.condition:
            acquired = not self.closing and scopes.isdisjoint(self.active_scopes)
            if acquired:
                self.active_scopes.update(scopes)
        try:
            yield acquired
        finally:
            if acquired:
                with self.condition:
                    self.active_scopes.difference_update(scopes)
                    self.condition.notify_all()

    @staticmethod
    def interrupt(db):
        db.execute("""
            UPDATE analysis_jobs SET status = 'interrupted', error = ?, updated_at = ?
            WHERE status IN ('queued', 'running')
        """, (INTERRUPTED, int(time.time())))

    @staticmethod
    def store_result(db, owner, text):
        checksum = digest(text)
        db.execute("""
            INSERT INTO calculation_results (user_id, digest, body) VALUES (?, ?, ?)
            ON CONFLICT (user_id, digest) DO NOTHING
        """, (owner, checksum, text))
        return checksum

    @classmethod
    def migrate_results(cls, db):
        db.execute("BEGIN IMMEDIATE")
        columns = {row[1] for row in db.execute("PRAGMA table_info(analysis_jobs)")}
        for column, definition in (
            ("result_digest", "TEXT"), ("input_key", "TEXT"), ("cached", "INTEGER NOT NULL DEFAULT 0"),
            ("queued_at_ms", "INTEGER"), ("started_at_ms", "INTEGER"), ("finished_at_ms", "INTEGER"),
        ):
            if column not in columns:
                db.execute(f"ALTER TABLE analysis_jobs ADD COLUMN {column} {definition}")
        db.execute("""
            CREATE INDEX IF NOT EXISTS analysis_results_by_input
            ON analysis_jobs (user_id, input_key, updated_at)
            WHERE status = 'succeeded' AND result_digest IS NOT NULL AND input_key IS NOT NULL
        """)
        row_id = 0
        while rows := db.execute("""
            SELECT rowid, user_id, result FROM analysis_jobs
            WHERE rowid > ? AND status = 'succeeded' AND result IS NOT NULL
            ORDER BY rowid LIMIT 100
        """, (row_id,)).fetchall():
            for row_id, owner, body in rows:
                try:
                    serialized = canonical_json(json.loads(body))
                except (ValueError, RecursionError):
                    continue
                checksum = cls.store_result(db, owner, serialized)
                db.execute("UPDATE analysis_jobs SET result_digest = ?, result = NULL WHERE rowid = ?",
                           (checksum, row_id))

    def timing(self, row):
        queued, started, finished = (row[key] for key in ("queued_at_ms", "started_at_ms", "finished_at_ms"))
        wait_until = started if started is not None else finished
        run_until = finished
        reason = None
        if row["status"] == "queued":
            wait_until = now_ms()
            _, scopes = self.pending.get(row["id"], (None, frozenset()))
            if ("owner", row["user_id"]) in self.active_scopes:
                reason = "account"
            elif not self.active_scopes.isdisjoint(scopes):
                reason = "source"
            else:
                reason = "worker"
        elif row["status"] == "running":
            run_until = now_ms()
        return {
            "queue_wait_ms": max(0, wait_until - queued) if wait_until is not None and queued is not None else None,
            "run_ms": max(0, run_until - started) if run_until is not None and started is not None else None,
            "wait_reason": reason,
        }

    def public(self, row, *, detail=False):
        result = {key: row[key] for key in (
            "id", "status", "connection_id", "connection_label", "created_at", "updated_at", "error", "version",
        )}
        result.update(json.loads(row["request"]))
        result["can_retry"] = row["status"] in RETRYABLE and row["connection_id"] is not None
        result["cached"] = bool(row["cached"])
        result["timing"] = self.timing(row)
        if detail:
            result["result"] = json.loads(row["saved_result"]) if row["saved_result"] is not None else None
        return result

    @staticmethod
    def require_job(db, owner, job_id):
        db.row_factory = sqlite3.Row
        row = db.execute("""
            SELECT j.*, COALESCE(r.body, j.result) AS saved_result
            FROM analysis_jobs j
            LEFT JOIN calculation_results r ON r.user_id = j.user_id AND r.digest = j.result_digest
            WHERE j.user_id = ? AND j.id = ?
        """, (owner, job_id)).fetchone()
        if row is None:
            raise AnalysisJobError(404, "Фоновый анализ не найден.")
        return row

    def list(self, owner):
        with self.condition, self.state.transaction() as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("""
                SELECT id, user_id, status, connection_id, connection_label, created_at, updated_at,
                       error, version, request, cached, queued_at_ms, started_at_ms, finished_at_ms
                FROM analysis_jobs WHERE user_id = ?
                ORDER BY CASE WHEN status IN ('queued', 'running') THEN 0 ELSE 1 END,
                         created_at DESC, rowid DESC LIMIT 30
            """, (owner,))
            return [self.public(row) for row in rows]

    def get(self, owner, job_id):
        with self.condition, self.state.transaction() as db:
            return self.public(self.require_job(db, owner, job_id), detail=True)

    def check_capacity(self, owner):
        if self.closing or len(self.pending) >= QUEUE_LIMIT:
            raise AnalysisJobError(503, "Очередь фонового анализа заполнена. Повтори запрос позже.")
        if sum(("owner", owner) in scopes for _, scopes in self.pending.values()) >= OWNER_QUEUE_LIMIT:
            raise AnalysisJobError(429, "В твоей очереди уже четыре заявки. Дождись начала одного из расчётов.")

    def cached_digest(self, db, owner, key, *, parquet=False):
        if key is None:
            return None
        row = db.execute("""
            SELECT j.result_digest, CASE WHEN ? THEN r.body END FROM analysis_jobs j
            JOIN calculation_results r ON r.user_id = j.user_id AND r.digest = j.result_digest
            WHERE j.user_id = ? AND j.input_key = ? AND j.status = 'succeeded'
              AND j.result_digest IS NOT NULL AND j.input_key IS NOT NULL
            ORDER BY j.updated_at DESC LIMIT 1
        """, (parquet, owner, key)).fetchone()
        if row is None:
            return None
        checksum, report = row
        if parquet and saved_parquet(report_folder(self.state.path, owner), json.loads(report).get("parquet")) is None:
            return None
        return checksum

    def submit(self, owner, connection, request_key, request, password, *, secondary=None):
        serialized = canonical_json(request)
        with self.condition, self.state.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            db.row_factory = sqlite3.Row
            for source in (connection, secondary):
                if source and source["engine"] == "duckdb" and not db.execute("""
                    SELECT 1 FROM connections WHERE id=? AND user_id=? AND json_extract(profile,'$._sandbox_key')=?
                """, (source["id"], owner, source["_sandbox_key"])).fetchone():
                    raise AnalysisJobError(409, "Файл изменился. Запусти расчёт заново.")
            prior = db.execute("""
                SELECT * FROM analysis_jobs WHERE user_id = ? AND request_key = ?
            """, (owner, request_key)).fetchone()
            if prior is not None:
                if prior["connection_id"] != connection["id"] or json.loads(prior["request"]) != request:
                    raise AnalysisJobError(409, "Идентификатор заявки уже используется для другого анализа.")
                return self.public(prior)
            key = input_key(connection, request)
            checksum = self.cached_digest(db, owner, key, parquet=request.get("parquet", False))
            if checksum is None:
                self.check_capacity(owner)
            job_id, queued_at = uuid4().hex, now_ms()
            now = queued_at // 1000
            db.execute("""
                INSERT INTO analysis_jobs (
                    id, user_id, connection_id, connection_label, request_key, request, version, status,
                    created_at, updated_at, input_key, result_digest, cached, queued_at_ms, finished_at_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (job_id, owner, connection["id"], connection["label"], request_key, serialized,
                  report_version(request), "succeeded" if checksum else "queued", now, now, key, checksum,
                  int(checksum is not None), queued_at, queued_at if checksum is not None else None))
            if checksum is None:
                connections = (connection, secondary) if secondary is not None else (connection,)
                self.pending[job_id] = (password, self.scopes(owner, *connections))
                self.condition.notify_all()
            return self.public(self.require_job(db, owner, job_id))

    def retry(self, owner, job_id, password):
        with self.condition, self.state.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self.require_job(db, owner, job_id)
            if row["status"] not in RETRYABLE or row["connection_id"] is None:
                raise AnalysisJobError(409, "Эту заявку нельзя повторить.")
            request = json.loads(row["request"])
            if row["version"] != report_version(request):
                raise AnalysisJobError(409, "Для этой версии анализа запусти новую заявку из витрины.")
            connection = self.state.connection(owner, row["connection_id"])
            if row["input_key"] and input_key(connection, request) != row["input_key"]:
                raise AnalysisJobError(409, "Файл изменился. Создай новую заявку.")
            parquet = request.get("parquet", False)
            if checksum := self.cached_digest(db, owner, row["input_key"], parquet=parquet):
                self.reuse_result(db, job_id, checksum, retry=True)
                return self.public(self.require_job(db, owner, job_id))
            self.check_capacity(owner)
            connections = (connection,)
            if request.get("kind") == "reconciliation":
                connections += (self.state.connection(owner, request["right"]["id"]),)
            queued_at = now_ms()
            db.execute("""
                UPDATE analysis_jobs SET status = 'queued', error = NULL, updated_at = ?,
                    queued_at_ms = ?, started_at_ms = NULL, finished_at_ms = NULL WHERE id = ?
            """, (queued_at // 1000, queued_at, job_id))
            self.pending[job_id] = (password, self.scopes(owner, *connections))
            self.condition.notify_all()
            return self.public(self.require_job(db, owner, job_id))

    @staticmethod
    def reuse_result(db, job_id, checksum, *, retry=False):
        finished_at = now_ms()
        db.execute("""
            UPDATE analysis_jobs SET status = 'succeeded', result_digest = ?, cached = 1, error = NULL,
                updated_at = ?, finished_at_ms = ?, queued_at_ms = COALESCE(?, queued_at_ms), started_at_ms = NULL
            WHERE id = ?
        """, (checksum, finished_at // 1000, finished_at, finished_at if retry else None, job_id))

    def cancel(self, owner, job_id):
        with self.condition, self.state.transaction() as db:
            row = self.require_job(db, owner, job_id)
            if row["status"] != "queued":
                raise AnalysisJobError(409, "Отмена доступна, пока анализ стоит в очереди.")
            finished_at = now_ms()
            db.execute("""
                UPDATE analysis_jobs SET status = 'cancelled', updated_at = ?, finished_at_ms = ? WHERE id = ?
            """, (finished_at // 1000, finished_at, job_id))
            self.pending.pop(job_id, None)
            return self.public(self.require_job(db, owner, job_id))

    def eligible(self):
        return next((job for job, (_, scopes) in self.pending.items()
                     if self.active_scopes.isdisjoint(scopes)), None)

    def run(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.closing or self.eligible() is not None)
                if self.closing:
                    return
                job_id = self.eligible()
                password, scopes = self.pending.pop(job_id)
                self.active_scopes.update(scopes)
                with self.state.transaction() as db:
                    row = db.execute("""
                        SELECT j.request, c.profile, j.user_id, j.input_key FROM analysis_jobs j
                        LEFT JOIN connections c ON c.id = j.connection_id AND c.user_id = j.user_id
                        WHERE j.id = ? AND j.status = 'queued'
                    """, (job_id,)).fetchone()
                    if row is not None:
                        request, profile, owner, key = row
                        checksum = None
                        if profile is not None:
                            checksum = self.cached_digest(db, owner, key, parquet=json.loads(request).get("parquet", False))
                        if checksum is not None:
                            self.reuse_result(db, job_id, checksum)
                            row = None
                        else:
                            started_at = now_ms()
                            db.execute("""
                                UPDATE analysis_jobs SET status = 'running', updated_at = ?, started_at_ms = ?
                                WHERE id = ?
                            """, (started_at // 1000, started_at, job_id))
            try:
                if row is not None:
                    self.finish(job_id, row, password)
            finally:
                del password
                with self.condition:
                    self.active_scopes.difference_update(scopes)
                    self.condition.notify_all()

    def finish(self, job_id, row, password):
        request, profile, owner, _ = row
        status, result, error = "failed", None, None
        comparison = False
        try:
            if profile is None:
                raise SourceInputError("Подключение было удалено до начала анализа.")
            request = json.loads(request)
            comparison = request.get("kind") == "reconciliation"
            options = {}
            if request.get("parquet"):
                options["parquet_folder"] = report_folder(self.state.path, owner)
            if comparison:
                options["owner"] = owner
            report = self.analyze(self.state.source_profile(owner, json.loads(profile)), password, request, **options)
            result = canonical_json(report)
            status = "succeeded"
        except (SourceError, SourceInputError) as failure:
            error = str(failure)
        except ImportError:
            error = "Драйвер источника не установлен. См. инструкции в README."
        except Exception:
            error = "Не удалось выполнить фоновый анализ."
        with self.state.transaction() as db:
            if comparison and result is not None:
                saved = self.state.investigations.store_report(db, owner, "reconciliation", report)
                result = canonical_json(saved)
            checksum = self.store_result(db, owner, result) if result is not None else None
            finished_at = now_ms()
            db.execute("""
                UPDATE analysis_jobs SET status = ?, result_digest = ?, error = ?, updated_at = ?, finished_at_ms = ?
                WHERE id = ? AND status = 'running'
            """, (status, checksum, error, finished_at // 1000, finished_at, job_id))

    def close(self):
        with self.condition:
            self.closing = True
            self.pending.clear()
            self.condition.notify_all()
        for worker in self.workers:
            worker.join()
        with self.state.transaction() as db:
            self.interrupt(db)
