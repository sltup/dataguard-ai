"""Shared 1C access controls and synthetic workspaces."""

import json
from typing import Literal
from uuid import uuid4

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from .one_c_demo import CLIENTS, SCENARIOS, replay


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Client(Start):
    client_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class Membership(Client):
    username: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{2,31}$")
    action: Literal["add", "remove"]


class Check(Client):
    case: str = Field(max_length=32)


def notify(db, accounts):
    db.executemany("""INSERT INTO one_c_demo_signals VALUES(?,1)
                      ON CONFLICT(user_id) DO UPDATE SET revision=revision+1""",
                   [(account,) for account in set(accounts)])


def change_access(db, state, error, user, body, *, demo):
    table = "one_c_demo_members" if demo else "one_c_members"
    name = body.username.casefold()
    target = db.execute("SELECT id FROM users WHERE username=?", (name,)).fetchone()
    if not target:
        raise error(404, "Проверь логин сотрудника в DataGuard.")
    if target[0] == user:
        raise error(400, "Владелец уже имеет доступ к клиенту.")
    if body.action == "add":
        change = db.execute(f"""INSERT INTO {table} VALUES(?,?,?)
                             ON CONFLICT(client_id, user_id) DO NOTHING""",
                            (body.client_id, target[0], uuid4().hex))
    else:
        change = db.execute(f"DELETE FROM {table} WHERE client_id=? AND user_id=?",
                            (body.client_id, target[0]))
    if change.rowcount:
        state.audit(db, user, "one_c_access" if demo else "one_c_file_access", body.action, f"{body.client_id}/{name}")
        notify(db, (user, target[0]))


def snapshot(client_id, client, report, previous=None):
    incident = previous["incident"] if previous else None
    if report["status"] == "mismatch":
        if not incident or incident["status"] == "resolved" or incident["case"] != report["case"]:
            incident = {"id": uuid4().hex, "case": report["case"], "status": "opened"}
    elif report["status"] == "matched" and incident and incident["status"] == "opened":
        incident = {**incident, "status": "resolved"}
    return {"id": client_id, "label": CLIENTS[client], "incident": incident, "report": report,
            "revision": previous["revision"] + 1 if previous else 1}


def install_one_c_demo(app, state, owner, error):
    with state.transaction() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS one_c_demo_clients (
                id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                client TEXT NOT NULL, UNIQUE(user_id, client)
            );
            CREATE TABLE IF NOT EXISTS one_c_demo_snapshots (
                client_id TEXT NOT NULL REFERENCES one_c_demo_clients(id) ON DELETE CASCADE,
                revision INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(client_id, revision)
            );
            CREATE TABLE IF NOT EXISTS one_c_demo_members (
                client_id TEXT NOT NULL REFERENCES one_c_demo_clients(id) ON DELETE CASCADE,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                grant_id TEXT NOT NULL, PRIMARY KEY(client_id, user_id)
            );
            CREATE INDEX IF NOT EXISTS one_c_by_member ON one_c_demo_members(user_id, client_id);
            CREATE TABLE IF NOT EXISTS one_c_demo_signals (
                user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                revision INTEGER NOT NULL
            );
        """)

    def latest(db, user, key=None):
        # Grant identity is part of the read version. Regranting never authorizes an old calculation.
        return db.execute("""
            SELECT c.client, s.payload, u.username, m.grant_id, c.user_id
            FROM one_c_demo_clients c
            JOIN users u ON u.id=c.user_id
            LEFT JOIN one_c_demo_members m ON m.client_id=c.id AND m.user_id=?
            JOIN one_c_demo_snapshots s ON s.client_id=c.id AND s.revision=(
                SELECT MAX(revision) FROM one_c_demo_snapshots WHERE client_id=c.id)
            WHERE (c.user_id=? OR m.grant_id IS NOT NULL) AND (? IS NULL OR c.id=?)
            ORDER BY (c.user_id=?) DESC, u.username, c.client
        """, (user, user, key, key, user)).fetchall()

    def present(db, user, row):
        code, raw, name, _, account = row
        item = json.loads(raw)
        item.update(owner=name, role="owner" if account == user else "member", can_change_case=code == "north")
        if account == user:
            item["members"] = [r[0] for r in db.execute("""
                SELECT u.username FROM one_c_demo_members m JOIN users u ON u.id=m.user_id
                WHERE m.client_id=? ORDER BY u.username
            """, (item["id"],))]
        return item

    def save(db, item):
        db.execute("INSERT INTO one_c_demo_snapshots VALUES(?,?,?)",
                   (item["id"], item["revision"], json.dumps(item, ensure_ascii=False)))
        db.execute("DELETE FROM one_c_demo_snapshots WHERE client_id=? AND revision<=?",
                   (item["id"], item["revision"] - 30))

    @app.post("/api/one-c/demo/start")
    def start(request: Request, body: Start):
        user = owner(request)
        with state.transaction() as db:
            exists = db.execute("SELECT 1 FROM one_c_demo_clients WHERE user_id=?", (user,)).fetchone()
        if not exists:
            reports = {code: replay(code, "lost" if code == "north" else "clean") for code in CLIENTS}
            with state.transaction() as db:
                db.execute("BEGIN IMMEDIATE")
                for code, report in reports.items():
                    key = uuid4().hex
                    added = db.execute("""INSERT INTO one_c_demo_clients VALUES(?,?,?)
                                         ON CONFLICT(user_id, client) DO NOTHING""", (key, user, code))
                    if added.rowcount:
                        save(db, snapshot(key, code, report))
        with state.transaction() as db:
            db.execute("BEGIN")
            signal = db.execute("SELECT revision FROM one_c_demo_signals WHERE user_id=?", (user,)).fetchone()
            return {"clients": [present(db, user, row) for row in latest(db, user)], "scenarios": SCENARIOS,
                    "revision": signal[0] if signal else 0}

    @app.post("/api/one-c/demo/members")
    def members(request: Request, body: Membership):
        user = owner(request)
        with state.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM one_c_demo_clients WHERE id=? AND user_id=?",
                              (body.client_id, user)).fetchone():
                raise error(404, "Учебный клиент не найден.")
            change_access(db, state, error, user, body, demo=True)
            return present(db, user, latest(db, user, body.client_id)[0])

    @app.post("/api/one-c/demo/check")
    def check(request: Request, body: Check):
        user = owner(request)
        with state.transaction() as db:
            rows = latest(db, user, body.client_id)
        if not rows:
            raise error(404, "Учебный клиент не найден.")
        code, raw, _, _, account = rows[0]
        if body.case not in SCENARIOS or (code != "north" and body.case != "clean"):
            raise error(400, "Менять сценарий можно только у учебного клиента «Север».")
        before = json.loads(raw)
        case = body.case
        # The offset fixture has a fourth payment. Keep it through outages and recovery.
        if case == "clean" and (before["incident"] or {}).get("case") == "offset":
            case = "offset_fixed"
        report = replay(code, case)
        with state.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            if owner(request) != user or latest(db, user, body.client_id) != rows:
                raise error(409, "Данные уже обновились. Открой демонстрацию заново.")
            if before["report"] == report:
                return present(db, user, rows[0])
            item = snapshot(body.client_id, code, report, before)
            save(db, item)
            members = db.execute("SELECT user_id FROM one_c_demo_members WHERE client_id=?", (body.client_id,))
            notify(db, [account, *(r[0] for r in members)])
            state.audit(db, user, "one_c_check", report["status"], f"{body.client_id}/{item['revision']}")
            return present(db, user, latest(db, user, body.client_id)[0])
