"""Owner-bound, short-lived rule proposals and explicit monitoring consent."""

import base64
import json
import os
import sqlite3
import time
from typing import Literal
from uuid import uuid4

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from .custom_rules import extract, interpret
from . import finance_controls as finance
from .table_source import MAX_DISTRIBUTED_FIELDS, read_columns, rule_columns, source_cursor
from .monitoring import MAX_INTERVAL, MIN_INTERVAL, credential_key


def setup_rules(state):
    with state.transaction() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS rule_schemas (
                connection_id INTEGER NOT NULL REFERENCES connections(id) ON DELETE CASCADE,
                table_name TEXT NOT NULL, columns_json TEXT NOT NULL, needs_secret INTEGER NOT NULL,
                PRIMARY KEY(connection_id, table_name)
            );
            CREATE TABLE IF NOT EXISTS custom_rules (
                token TEXT PRIMARY KEY, connection_id INTEGER NOT NULL REFERENCES connections(id) ON DELETE CASCADE,
                table_name TEXT NOT NULL, spec TEXT NOT NULL, expires REAL NOT NULL, secret_key TEXT,
                interval_seconds INTEGER, next_at REAL, enabled INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'pending', detail TEXT DEFAULT '', checked_at TEXT,
                failures INTEGER NOT NULL DEFAULT 0, issues TEXT NOT NULL DEFAULT '[]'
            );
            CREATE INDEX IF NOT EXISTS rules_due ON custom_rules(enabled, next_at);
        """)


        if "confirmed_input" not in {row[1] for row in db.execute("PRAGMA table_info(custom_rules)")}:
            db.execute("ALTER TABLE custom_rules ADD COLUMN confirmed_input TEXT")


def remember_schema(state, owner, profile, table, report, password):
    if not report.get("columns") or profile["engine"] not in ("duckdb", "postgres", "greenplum", "impala"):
        return
    columns = [[c["name"], c["type"]] for c in report.get("rule_columns", report["columns"])]
    with state.transaction() as db:
        db.execute("""INSERT INTO rule_schemas
                   SELECT id, ?, ?, ? FROM connections WHERE id=? AND user_id=?
                   AND json_extract(profile,'$._sandbox_key') IS ?
                   ON CONFLICT(connection_id,table_name) DO UPDATE SET
                   columns_json=excluded.columns_json, needs_secret=excluded.needs_secret""",
                   (table, json.dumps(columns), int(bool(password) and profile["engine"] != "duckdb"),
                    profile["id"], owner, profile.get("_sandbox_key")))


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Document(Body):
    format: Literal["docx", "txt", "pdf"]
    data: str = Field(max_length=1398104)


class Source(Body):
    id: int = Field(gt=0, lt=2**63)
    table: str = Field(min_length=1, max_length=256)


class FinancialReport(Source):
    organization: str = Field(max_length=32)
    form: str = Field(max_length=16)
    day: str = Field(max_length=10)


class SchemaRequest(Source):
    password: str = Field(default="", max_length=2048, repr=False)


class Preview(Source):
    text: str = Field(min_length=1, max_length=700)
    day_column: str = Field(default="", max_length=256)
    day: str = Field(default="", max_length=10)
    advise: bool = False


class Token(Body):
    token: str = Field(pattern=r"^[0-9a-f]{32}$")


class Confirmation(Token):
    confirmed: bool
    boundary_ok: bool
    interval_seconds: int = Field(ge=MIN_INTERVAL, le=MAX_INTERVAL)


def install_rule_routes(app, server, owner, error):
    state = server.state
    setup_rules(state)

    @app.post("/api/rules/schema")
    def schema(request: Request, body: SchemaRequest):
        user = owner(request)
        profile = state.connection(user, body.id)
        engine = profile["engine"]
        if engine not in ("impala", "greenplum") or not body.table.strip() or "\0" in body.table:
            raise error(400, "Выбери витрину Impala или Greenplum.")
        with server.jobs.monitor_slot(user, profile, body.id) as acquired:
            if not acquired:
                raise error(409, "Аккаунт или координатор занят расчётом. Повтори позже.")
            with source_cursor(profile, body.password) as cursor:
                metadata = read_columns(cursor, engine, profile["schema"], body.table)
        columns = rule_columns(metadata)
        if not columns:
            raise error(404, "Нет доступных полей. Проверь витрину и права чтения схемы.")
        report = {"columns": columns, "limited": len(metadata) >= MAX_DISTRIBUTED_FIELDS
                  or len(columns) != len(metadata)}
        remember_schema(state, user, profile, body.table, report, body.password)
        return report

    @app.post("/api/rules/document")
    def document(request: Request, body: Document):
        owner(request)
        try:
            data = base64.b64decode(body.data, validate=True)
        except ValueError:
            raise error(400, "Не удалось декодировать файл.") from None
        try:
            return {"text": extract(body.format, data)}
        except RuntimeError as exc:
            raise error(503, str(exc)) from None

    @app.post("/api/rules/preview")
    def preview(request: Request, body: Preview):
        user = owner(request)
        with state.transaction() as db:
            row = db.execute("""SELECT c.profile, s.columns_json, s.needs_secret FROM rule_schemas s
                JOIN connections c ON c.id=s.connection_id WHERE c.user_id=? AND c.id=? AND s.table_name=?""",
                (user, body.id, body.table)).fetchone()
        if not row:
            raise error(404, "Сначала открой профиль витрины в своём аккаунте.")
        profile = json.loads(row[0])
        spec = interpret(body.text, json.loads(row[1]), profile["engine"], body.day_column, body.day, body.advise)
        if spec["status"] != "ready":
            return spec
        key = credential_key(body.id, user, row[0]) if row[2] else None
        return create_draft(user, body, row[0], spec, key)

    def create_draft(user, body, stored, spec, key=None):
        profile = json.loads(stored)
        token = uuid4().hex
        with state.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM custom_rules WHERE interval_seconds IS NULL AND expires < ?", (time.time(),))
            n = db.execute("""SELECT count(*) FROM custom_rules r JOIN connections c ON c.id=r.connection_id
                              WHERE c.user_id=? AND interval_seconds IS NULL""", (user,)).fetchone()[0]
            if n >= 50:
                raise error(429, "Слишком много черновиков. Повтори через 10 минут.")
            saved = db.execute("""INSERT INTO custom_rules(token,connection_id,table_name,spec,expires,secret_key)
                SELECT ?,id,?,?,?,? FROM connections WHERE id=? AND user_id=? AND profile=?""",
                (token, body.table, json.dumps(spec, ensure_ascii=False), time.time()+600, key, body.id, user, stored))
            if not saved.rowcount:
                raise error(409, "Источник изменился. Открой профиль ещё раз.")
        return {**spec, "token": token, "source": f'{profile["label"]} · {profile["schema"]}.{body.table}',
                "credential_env": key if key and not os.getenv(key) else None}

    @app.post("/api/rules/finance")
    def finance_preview(request: Request, body: FinancialReport):
        user = owner(request)
        with state.transaction() as db:
            row = db.execute("SELECT profile FROM connections WHERE user_id=? AND id=?",
                             (user,body.id)).fetchone()
        if not row:
            raise error(404, "Подключение не найдено.")
        profile = state.source_profile(user, json.loads(row[0]))
        finance.perimeter(body.organization, body.form, body.day)
        doc_id, name = finance.FORMS[body.form]
        doc = finance.DOCUMENTS[doc_id]
        spec = {"engine":"finance", "day_column":"date", "day":body.day, "form":body.form,
                "organization":body.organization, "boundary_ok":True,
                "summary":f"{name} · {doc['title']} · ред. {doc['edition']}",
                "scope":f"{finance.ORGS[body.organization]} · {body.day} · отдельно по entity_id"}
        with server.jobs.monitor_slot(user, profile, body.id) as acquired:
            if not acquired:
                raise error(409,"Подключение занято. Повтори проверку позже.")
            result = finance.run(profile, body.table, spec)
        spec["baseline"] = result.pop("baseline")
        draft = {}
        if result["checks"] and not result["incomplete"]:
            draft = create_draft(user, body, row[0], spec)
        return {"result":result, "reference":doc["url"], "summary":spec["summary"], "scope":spec["scope"],
                "token":draft.get("token")}

    def update(request, body, action):
        user = owner(request)
        with state.transaction() as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            rule = db.execute("""SELECT r.*, c.profile FROM custom_rules r JOIN connections c ON c.id=r.connection_id
                              WHERE r.token=? AND c.user_id=?""", (body.token, user)).fetchone()
            if not rule:
                raise error(404, "Правило не найдено.")
            spec = json.loads(rule["spec"])
            interval = rule["interval_seconds"]
            if action == "confirm":
                if interval is not None or rule["expires"] < time.time():
                    raise error(409, "Черновик уже использован или истёк. Разбери условие заново.")
                if not body.confirmed or body.boundary_ok != spec["boundary_ok"]:
                    raise error(400, "Ответ на границе не совпадает с условием. Проверь знак и уточни формулировку.")
                interval = body.interval_seconds
            elif interval is None or rule["enabled"] != (action == "pause"):
                raise error(409, "Состояние правила изменилось. Обнови список.")
            enabled = action != "pause"
            if enabled:
                key = rule["secret_key"]
                if key and not os.getenv(key):
                    raise error(409, "Для фоновой проверки задай переменную сервера " + key)
                count = db.execute("""SELECT count(*) FROM custom_rules r JOIN connections c ON c.id=r.connection_id
                                    WHERE c.user_id=? AND r.enabled=1""", (user,)).fetchone()[0]
                if count >= 32:
                    raise error(409, "Уже запущено 32 проверки. Приостанови одну из них.")
                duplicate = db.execute("""SELECT 1 FROM custom_rules WHERE connection_id=? AND table_name=?
                                        AND enabled=1 AND spec=?""", (rule["connection_id"], rule["table_name"],
                                                                     rule["spec"])).fetchone()
                if duplicate:
                    raise error(409, "Такое правило уже включено.")
            db.execute("""UPDATE custom_rules SET enabled=?, interval_seconds=?, next_at=?, status=?,
                        failures=0,detail='',confirmed_input=NULL WHERE token=?""",
                       (enabled, interval, time.time(), "pending" if enabled else "paused", body.token))
        return {"enabled": enabled}

    @app.post("/api/rules/confirm")
    def confirm(request: Request, body: Confirmation):
        return update(request, body, "confirm")

    @app.post("/api/rules/pause")
    def pause(request: Request, body: Token):
        return update(request, body, "pause")

    @app.post("/api/rules/resume")
    def resume(request: Request, body: Token):
        return update(request, body, "resume")

    @app.get("/api/rules")
    def listing(request: Request):
        user = owner(request)
        with state.transaction() as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("""SELECT token, connection_id AS id, table_name AS 'table',
                    json_extract(profile,'$.label') AS label, json_extract(spec,'$.summary') AS summary,
                    json_extract(spec,'$.scope') AS scope, status, detail, checked_at, failures, interval_seconds,
                    CASE WHEN enabled THEN next_at END AS next_at FROM custom_rules r
                    JOIN connections c ON c.id=r.connection_id
                    WHERE c.user_id=? AND interval_seconds IS NOT NULL ORDER BY enabled DESC, r.rowid DESC""", (user,))
            return [dict(row) for row in rows]
