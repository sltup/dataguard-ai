"""Owner-scoped schema discovery and explicit enrollment, one bounded read at a time."""

import hashlib
import hmac
import json
from time import time as now

from .monitoring import MAX_INTERVAL, MIN_INTERVAL
from .table_source import profile_table, source_reader, text_field

CATALOG_LIMIT = 5000
SAMPLE = 300
LIFETIME = 7200


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def describe(report):
    product = report["product"]
    unknown = product["id"] in {"unknown", "mixed"}
    accounting = report.get("accounting")
    complete = not accounting or accounting["complete"]
    return {
        "product": "Тип не определён" if unknown else product["label"],
        "checks": [] if unknown or not complete else [item["label"] for item in report["checks"]],
        "limited": report["sample"]["limited"] if not accounting else not complete,
        "columns_limited": report["columns_limited"],
    }


def schema_action(server, user, action, body, error, password, session):
    owner, username = user[:2]
    allowed = {"id", "password"}
    if action != "catalog":
        allowed.update(("table", "ticket"))
    if action == "apply":
        allowed.update(("mode", "plan", "interval_seconds"))
        interval = body.get("interval_seconds")
        if type(interval) is not int or not MIN_INTERVAL <= interval <= MAX_INTERVAL:
            raise ValueError("Проверь интервал мониторинга.")
        if body.get("mode") not in ("auto", "basic"):
            raise ValueError("Выбери набор проверок.")
    if body.keys() - allowed:
        raise ValueError("Недопустимый параметр обзора схемы.")
    state = server.state
    profile = state.connection(owner, body.get("id"))
    key = profile["id"]
    if profile.get("host") and not profile.get("tls"):
        raise ValueError("Для мониторинга схемы включи TLS в подключении.")
    if profile["engine"] == "sqlite":
        profile["_owner"] = username
    with state.transaction() as db:
        row = db.execute("SELECT profile FROM connections WHERE id=? AND user_id=?", (key, owner)).fetchone()
    if not row or state.source_profile(owner, json.loads(row[0])) != {
            k: v for k, v in profile.items() if k not in ("id", "_owner")}:
        raise error(409, "Подключение изменилось. Обнови обзор схемы.")
    stored = row[0]
    scope = digest([owner, session, key, stored, bool(password)])

    def sign(*parts):
        return hmac.digest(server.schema_key, digest([scope, *parts]).encode(), "sha256").hex()

    if action != "catalog":
        table = text_field(body, "table", 256, strip=False)
        ticket = body.get("ticket")
        expired = error(409, "Обнови обзор схемы. Срок подтверждения истёк или источник изменился.")
        if not isinstance(ticket, str) or not ticket.isascii() or len(ticket) > 90:
            raise expired
        expires, _, signature = ticket.partition(".")
        if (not expires.isdecimal() or int(expires) <= now()
                or not hmac.compare_digest(signature, sign("table", table, expires))):
            raise expired
        if action == "apply":
            plan = body.get("plan")
            if not isinstance(plan, str) or not plan.isascii() or len(plan) != 129:
                raise expired
            fingerprint, _, proof = plan.partition(".")
            if not hmac.compare_digest(proof, sign("plan", ticket, fingerprint)):
                raise expired

    with server.jobs.monitor_slot(owner, profile, key) as acquired:
        if not acquired:
            raise error(429, "Источник занят. Повтори обзор после текущего чтения.")
        if action == "catalog":
            if profile["engine"] == "duckdb":
                names = [item["table"] for item in profile["sheets"]]
            else:
                with source_reader(profile, password) as reader:
                    names = [item[0] for item in reader.tables(CATALOG_LIMIT + 1)]
            existing = {m["table"]: m for m in state.list_monitors(owner) if m["id"] == key}
            expires = str(int(now()) + LIFETIME)
            items = []
            for name in sorted(set(names[:CATALOG_LIMIT])):
                if name in existing:
                    item = {"existing": {k: existing[name][k] for k in (
                        "enabled", "interval_seconds", "status", "product", "mode", "checks", "revision")}}
                else:
                    item = {"ticket": expires + "." + sign("table", name, expires)}
                items.append({"table": name, **item})
            return {"items": items, "limited": len(names) > CATALOG_LIMIT, "interval_seconds": 3600}

        report = profile_table(profile, password, table, SAMPLE)
        description = describe(report)
        structure = [[field["name"], field["type"]] for field in report["columns"]]
        shape = digest([structure, report["product"]["id"], description, report.get("rule_columns")])
        if action == "preview":
            return {**description, "plan": shape + "." + sign("plan", ticket, shape)}
        if shape != fingerprint or int(expires) <= now():
            raise expired
        return state.observe_mart(owner, key, table, report, register=True, interval=interval, limit=SAMPLE,
                                  requires_secret=bool(password), schema_source=stored, watch_mode=body["mode"],
                                  schema_session=session)
