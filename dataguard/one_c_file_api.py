"""Client-scoped manual imports. Only derived reports and file fingerprints survive the request."""

import base64
import csv
from datetime import date
from decimal import Decimal
import hashlib
import json
import sqlite3
import re
from uuid import uuid4
from typing import Literal

from fastapi import Request
from pydantic import Field, SecretStr, field_validator

from . import one_c_files, one_c_odata
from .one_c_api import Client, Membership, Start, change_access, notify

MAX_FILE = 1 << 20
ENCODED = 4 * ((MAX_FILE + 2) // 3)
MAX_PACKAGE = ENCODED * 3 + 1024


class NewClient(Start):
    label: str = Field(min_length=1, max_length=80)
    code: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,47}$")
    account: str = Field(pattern=r"^[0-9]{20}$")


class Inputs(Client):
    revision: int = Field(ge=0)
    bank: str = Field(min_length=1, max_length=ENCODED)
    dwh: str = Field(min_length=1, max_length=ENCODED)


class Package(Inputs):
    one_c: str = Field(min_length=1, max_length=ENCODED)


class Access(Start):
    publication: str = Field(pattern=r"^[a-f0-9]{64}$")
    username: str = Field(min_length=1, max_length=128)
    password: SecretStr

    @field_validator("username", "password")
    @classmethod
    def printable(cls, value):
        raw = value.get_secret_value() if isinstance(value, SecretStr) else value
        if not raw.isprintable() or not raw.strip() or len(raw)>1024 or (isinstance(value,str) and ":" in raw):
            raise ValueError("Проверь данные доступа.")
        return value


class Publication(Client):
    access: Access | None = None


class Day(Publication):
    day: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")


class Direct(Inputs):
    access: Access | None = None
    source: Literal["odata"]


def decode(value):
    try:
        raw = base64.b64decode(value, validate=True)
    except ValueError:
        raise ValueError("Не удалось прочитать файл.") from None
    if not 0 < len(raw) <= MAX_FILE:
        raise ValueError("Нужны три непустых файла до 1 МиБ каждый.")
    return raw


def account_tag(key, account):
    return hashlib.sha256((key + account).encode()).hexdigest()


def accessible(db, user, key=None):
    db.row_factory = sqlite3.Row
    return db.execute("""
        SELECT c.*, u.username, m.grant_id FROM one_c_clients c
        JOIN users u ON u.id=c.user_id
        LEFT JOIN one_c_members m ON m.client_id=c.id AND m.user_id=?
        WHERE (c.user_id=? OR m.grant_id IS NOT NULL) AND (? IS NULL OR c.id=?)
        ORDER BY c.label, u.username, c.code
    """, (user, user, key, key)).fetchall()


def present(db, user, row):
    key = row["id"]
    item = {field: row[field] for field in ("id", "code", "label", "revision", "suffix")}
    item.update(owner=row["username"], role="owner" if row["user_id"] == user else "member")
    item["odata_available"], item["publications"] = one_c_odata.options(key, item["role"] == "owner")
    if item["role"] == "owner":
        item["members"] = [r[0] for r in db.execute("""
            SELECT username FROM users u JOIN one_c_members m ON m.user_id=u.id
            WHERE m.client_id=? ORDER BY username""", (key,))]
    latest = db.execute("SELECT payload FROM one_c_reports WHERE client_id=? AND revision=?",
                        (key, row["revision"])).fetchone()
    item.update(json.loads(latest[0]) if latest else {"report": None, "incident": None})
    item["open_days"] = [r[0] for r in db.execute("""
        SELECT day FROM one_c_reports WHERE client_id=? AND current=1 AND unresolved=1 ORDER BY day DESC
    """, (key,))]
    return item


def install_file_routes(app, state, owner, error):
    with state.transaction() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS one_c_clients (
                id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                label TEXT NOT NULL, code TEXT NOT NULL, account_tag TEXT NOT NULL, suffix TEXT NOT NULL,
                revision INTEGER NOT NULL DEFAULT 0, UNIQUE(user_id, code)
            );
            CREATE TABLE IF NOT EXISTS one_c_members (
                client_id TEXT NOT NULL REFERENCES one_c_clients(id) ON DELETE CASCADE,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                grant_id TEXT NOT NULL, PRIMARY KEY(client_id, user_id)
            );
            CREATE INDEX IF NOT EXISTS one_c_file_member ON one_c_members(user_id, client_id);
            CREATE TABLE IF NOT EXISTS one_c_reports (
                client_id TEXT NOT NULL REFERENCES one_c_clients(id) ON DELETE CASCADE,
                revision INTEGER NOT NULL, day TEXT NOT NULL, current INTEGER NOT NULL,
                unresolved INTEGER NOT NULL, manifest TEXT NOT NULL, payload TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(client_id, revision)
            );
            CREATE UNIQUE INDEX IF NOT EXISTS one_c_current ON one_c_reports(client_id,day) WHERE current=1;
        """)

    @app.get("/api/one-c/clients")
    def clients(request: Request):
        user = owner(request)
        with state.transaction() as db:
            db.execute("BEGIN")
            signal = db.execute("SELECT revision FROM one_c_demo_signals WHERE user_id=?", (user,)).fetchone()
            return {"revision": signal[0] if signal else 0,
                    "clients": [present(db, user, row) for row in accessible(db, user)]}

    @app.get("/api/one-c/clients/{key}/overview")
    def overview(request: Request, key: str, month: str = ""):
        user = owner(request)
        if month and not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[012])", month):
            raise error(400, "Укажи месяц в формате ГГГГ-ММ.")
        with state.transaction() as db:
            db.execute("BEGIN")
            rows = accessible(db, user, key)
            if not rows:
                raise error(404, "Клиент не найден.")
            months = [r[0] for r in db.execute("""
                SELECT DISTINCT substr(day,1,7) FROM one_c_reports
                WHERE client_id=? AND current=1 ORDER BY 1 DESC
            """, (key,))]
            days = []
            for record in db.execute("""
                SELECT day, payload, unresolved FROM one_c_reports
                WHERE client_id=? AND current=1 AND day BETWEEN ? AND ?
                ORDER BY day DESC LIMIT 31
            """, (key, month + "-01" if month else "", month + "-31" if month else "9999-12-31")):
                report = json.loads(record["payload"])["report"]
                source = report["sources"]["one_c"]
                days.append(dict(date=record["day"], **source, unresolved=bool(record["unresolved"]),
                                 differences=report["difference_count"], delta=report["delta"]))
        days.reverse()
        summary = {k: sum(row[k] for row in days)
                   for k in ("incoming", "outgoing", "count", "unresolved", "differences")}
        summary.update(net=summary["incoming"] - summary["outgoing"],
                       closing=days[-1]["closing"] if days else None)
        if any(abs(v) > 2**53 - 1 for v in summary.values() if v is not None):
            raise error(400, "Итоги превышают точный диапазон отображения. Выбери отдельный месяц.")
        return {"days": days, "months": months, "summary": summary, "revision": rows[0]["revision"]}

    @app.get("/api/one-c/clients/{key}/days/{day}")
    def on_day(request: Request, key: str, day: str):
        user = owner(request)
        with state.transaction() as db:
            db.execute("BEGIN")
            rows = accessible(db, user, key)
            if not rows:
                raise error(404, "Клиент не найден.")
            prior = db.execute("""
                SELECT payload FROM one_c_reports WHERE client_id=? AND day=? AND current=1
            """, (key, day)).fetchone()
            if not prior:
                raise error(404, "Сверка за этот день не найдена.")
            return {**present(db, user, rows[0]), **json.loads(prior["payload"])}

    @app.post("/api/one-c/clients")
    def create(request: Request, body: NewClient):
        user, key = owner(request), uuid4().hex
        if not body.label.strip() or not body.label.isprintable():
            raise error(400, "Укажи название клиента.")
        with state.transaction() as db:
            added = db.execute("""
                INSERT INTO one_c_clients(id,user_id,label,code,account_tag,suffix) VALUES(?,?,?,?,?,?)
                ON CONFLICT(user_id,code) DO NOTHING
            """, (key, user, body.label.strip(), body.code, account_tag(key, body.account), body.account[-4:]))
            if not added.rowcount:
                raise error(409, "У тебя уже есть клиент с таким кодом.")
            state.audit(db, user, "one_c_client", "created", key)
            notify(db, [user])
            return present(db, user, accessible(db, user, key)[0])

    @app.post("/api/one-c/members")
    def members(request: Request, body: Membership):
        user = owner(request)
        with state.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = accessible(db, user, body.client_id)
            if not rows or rows[0]["user_id"] != user:
                raise error(404, "Клиент не найден.")
            change_access(db, state, error, user, body, demo=False)
            return present(db, user, rows[0])

    def read_publication(request, user, rows, access, day=None):
        key = rows[0]["id"]
        if access is not None:
            if rows[0]["user_id"] != user:
                raise error(404, "Публикация не найдена.")
            if one_c_odata.profile(key, access) is None:
                raise error(409, "Публикация изменилась. Открой клиента заново.")

        def authorize():
            with state.transaction() as db:
                if owner(request) != user or accessible(db, user, key) != rows:
                    raise error(409, "Доступ или данные изменились. Открой клиента заново.")

        try:
            return one_c_odata.read(key, authorize, day=day, access=access)
        except one_c_odata.Unavailable as exc:
            raise error(502, str(exc)) from None

    @app.post("/api/one-c/odata/check")
    def check_schema(request: Request, body: Publication):
        user = owner(request)
        with state.transaction() as db:
            rows = accessible(db, user, body.client_id)
        if not rows:
            raise error(404, "Клиент не найден.")
        read_publication(request, user, rows, body.access)
        return {"status": "schema_ready"}

    @app.post("/api/one-c/odata/day")
    def movements(request: Request, body: Day):
        user, key = owner(request), body.client_id
        try:
            if date.fromisoformat(body.day) == date.max:
                raise ValueError
        except ValueError:
            raise error(400, "Проверь дату движений.") from None
        with state.transaction() as db:
            rows = accessible(db, user, key)
        if not rows:
            raise error(404, "Клиент не найден.")
        posted, pending, _ = read_publication(request, user, rows, body.access, body.day)
        totals = one_c_files.totals(posted, 0)
        with state.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            if owner(request) != user or accessible(db, user, key) != rows:
                raise error(409, "Доступ изменился. Открой клиента заново.")
            state.audit(db, user, "one_c_odata_day", "read", key)

        def amount(field):
            return format(Decimal(totals[field]).scaleb(-2), ".2f")

        return {"day":body.day, "currency":"RUB", "posted":len(posted), "pending":len(pending),
                "incoming":amount("incoming"), "outgoing":amount("outgoing"), "net":amount("closing")}

    @app.post("/api/one-c/import")
    def process(request: Request, body: Package | Direct):
        user, key = owner(request), body.client_id
        with state.transaction() as db:
            rows = accessible(db, user, key)
        if not rows:
            raise error(404, "Клиент не найден.")
        client = rows[0]
        if client["revision"] != body.revision:
            raise error(409, "Клиент уже обновлён. Проверь актуальную версию.")
        bank, dwh = decode(body.bank), decode(body.dwh)
        if isinstance(body, Direct):
            statement = one_c_files.parse_statement(bank)
            account, day = statement["account"], statement["day"]
            if account_tag(key, account) != client["account_tag"]:
                raise error(400, "Счёт в выписке не принадлежит выбранному клиенту.")
            try:
                mart, _ = one_c_files.read_csv(dwh, account, client["code"], day, mart=True)
            except (UnicodeError, csv.Error):
                raise error(400, "Проверь CSV витрины DWH.") from None
            posted, pending, fingerprint = read_publication(request, user, rows, body.access, day)
            report = one_c_files.reconcile_rows(statement, posted, pending, mart)
            report["one_c_source"] = "odata"
        else:
            ledger = decode(body.one_c)
            account, report = one_c_files.reconcile(client["code"], bank, ledger, dwh)
            if account_tag(key, account) != client["account_tag"]:
                raise error(400, "Счёт в выписке не принадлежит выбранному клиенту.")
            fingerprint = hashlib.sha256(ledger).hexdigest()
        manifest = json.dumps([hashlib.sha256(bank).hexdigest(), fingerprint, hashlib.sha256(dwh).hexdigest()])
        day = report["date"]
        report["difference_count"] = len(report["differences"])
        report["differences"] = report["differences"][:20]
        for diff in report["differences"]:
            diff["number"] = "…" + diff["number"][-4:]
        with state.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            if owner(request) != user or accessible(db, user, key) != rows:
                raise error(409, "Доступ или данные изменились. Открой клиента заново.")
            prior = db.execute("""
                SELECT payload,manifest FROM one_c_reports WHERE client_id=? AND day=? AND current=1
            """, (key, day)).fetchone()
            if prior and prior["manifest"] == manifest:
                return {**present(db, user, client), **json.loads(prior["payload"]), "repeated": True}
            incident = json.loads(prior["payload"])["incident"] if prior else None
            mismatch = report["status"] == "mismatch"
            if mismatch and (not incident or incident["status"] == "resolved"):
                incident = {"id": uuid4().hex, "status": "opened"}
            elif not mismatch and incident:
                incident["status"] = "resolved"
            revision = body.revision + 1
            payload = json.dumps({"report": report, "incident": incident, "report_revision": revision}, ensure_ascii=False)
            db.execute("UPDATE one_c_reports SET current=0 WHERE client_id=? AND day=? AND current=1", (key, day))
            db.execute("""INSERT INTO one_c_reports(client_id,revision,day,current,unresolved,manifest,payload)
                          VALUES(?,?,?,1,?,?,?)""", (key, revision, day, mismatch, manifest, payload))
            db.execute("UPDATE one_c_clients SET revision=? WHERE id=?", (revision, key))
            members = db.execute("SELECT user_id FROM one_c_members WHERE client_id=?", (key,))
            notify(db, [client["user_id"], *(r[0] for r in members)])
            event = "one_c_odata_import" if isinstance(body, Direct) else "one_c_import"
            state.audit(db, user, event, report["status"], f"{key}/{revision}")
            return present(db, user, accessible(db, user, key)[0])
