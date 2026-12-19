"""Owned synthetic workspaces. No access to real bank or 1C connections."""

import json
from uuid import uuid4

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from .one_c_demo import CLIENTS, SCENARIOS, replay


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Check(Start):
    client_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    case: str = Field(max_length=32)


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
        """)

    def latest(db, user, key=None):
        return db.execute("""
            SELECT c.client, s.payload FROM one_c_demo_clients c
            JOIN one_c_demo_snapshots s ON s.client_id=c.id AND s.revision=(
                SELECT MAX(revision) FROM one_c_demo_snapshots WHERE client_id=c.id)
            WHERE c.user_id=? AND (? IS NULL OR c.id=?) ORDER BY c.client
        """, (user, key, key)).fetchall()

    def save(db, item):
        db.execute("INSERT INTO one_c_demo_snapshots VALUES(?,?,?)",
                   (item["id"], item["revision"], json.dumps(item, ensure_ascii=False)))
        db.execute("DELETE FROM one_c_demo_snapshots WHERE client_id=? AND revision<=?",
                   (item["id"], item["revision"] - 30))

    @app.post("/api/one-c/demo/start")
    def start(request: Request, body: Start):
        user = owner(request)
        with state.transaction() as db:
            rows = latest(db, user)
        if not rows:
            reports = {code: replay(code, "lost" if code == "north" else "clean") for code in CLIENTS}
            with state.transaction() as db:
                db.execute("BEGIN IMMEDIATE")
                if not latest(db, user):
                    for code, report in reports.items():
                        key = uuid4().hex
                        db.execute("INSERT INTO one_c_demo_clients VALUES(?,?,?)", (key, user, code))
                        save(db, snapshot(key, code, report))
                rows = latest(db, user)
        return {"clients": [json.loads(payload) for _, payload in rows], "scenarios": SCENARIOS}

    @app.post("/api/one-c/demo/check")
    def check(request: Request, body: Check):
        user = owner(request)
        with state.transaction() as db:
            rows = latest(db, user, body.client_id)
        if not rows:
            raise error(404, "Учебный клиент не найден.")
        code, raw = rows[0]
        if body.case not in SCENARIOS or code != "north":
            raise error(400, "Менять сценарий можно только у учебного клиента «Север».")
        before = json.loads(raw)
        case = body.case
        # The offset fixture has a fourth payment. Keep it through outages and recovery.
        if case == "clean" and (before["incident"] or {}).get("case") == "offset":
            case = "offset_fixed"
        report = replay(code, case)
        with state.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            if latest(db, user, body.client_id) != rows:
                raise error(409, "Данные уже обновились. Открой демонстрацию заново.")
            if before["report"] == report:
                return before
            item = snapshot(body.client_id, code, report, before)
            save(db, item)
        return item
