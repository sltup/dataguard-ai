"""Owner-visible conflict tickets. Operators grant the staff role locally, never via HTTP."""
import argparse
import json
import re
import sqlite3
from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from .rule_graph import fingerprint
from .rule_timeline import active, conflicts
from .consistency import related

DDL="""
CREATE TABLE IF NOT EXISTS support_staff(user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS conflict_tickets(
    id TEXT PRIMARY KEY, connection_id INTEGER NOT NULL REFERENCES connections(id) ON DELETE CASCADE,
    signature TEXT UNIQUE NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
    version INTEGER NOT NULL DEFAULT 1, updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS support_actions(
    ticket TEXT REFERENCES conflict_tickets(id) ON DELETE CASCADE,
    actor INTEGER REFERENCES users(id) ON DELETE SET NULL, status TEXT, stamp TEXT);
"""


class Change(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    id:str=Field(pattern="^[0-9a-f]{32}$")
    status:Literal["reviewing","check_scope","check_units","check_edition","compatible","escalated"]
    version:int=Field(ge=1,le=1_000_000)


def ticket(db,connection,identity,payload):
    now=datetime.now(timezone.utc).isoformat()
    db.execute("""INSERT OR IGNORE INTO conflict_tickets(id,connection_id,signature,payload,updated)
                  VALUES(?,?,?,?,?)""",(uuid4().hex,connection,fingerprint([connection,identity]),
                  json.dumps(payload,ensure_ascii=False),now))


def register(db,connection,table,rule_id,spec):
    rules=active(db,connection,table)
    for result in related(rules,rule_id):
        ids=sorted(result["core"])
        if len(ids)==2 and conflicts(*(rules[i] for i in ids)):
            continue
        variables={}
        def alias(name):
            return variables.setdefault(name,"X"+str(len(variables)+1))
        def explain(s):
            name="Строки" if s["kind"]=="rows" else alias(s["field"])
            if s["kind"]=="sum":
                name+=" + "+alias(s["second"])
            if s["kind"]=="null_share":
                name="NULL % · "+name
            rhs=s["limit"] if s["kind"] in ("rows","null_share") else "порог скрыт"
            return f"{name} {s['op']} {rhs}"
        ticket(db,connection,[fingerprint([i,rules[i]]) for i in ids],
               dict(kind="combined",day=spec.get("report_date") or spec.get("day"),rules=ids,
                    valid_from=max(rules[i].get("valid_from") or "" for i in ids),
                    valid_to=min(rules[i].get("valid_to") or "∞" for i in ids),
                    reason="joint_conflict" if result["status"]=="conflict" else "review",
                    conditions=[explain(rules[i]) for i in ids]))
    for i,other in rules.items():
        if i==rule_id or not conflicts(spec,other):
            continue
        def describe(s):
            # Arbitrary field values may identify clients. Only share counts or proportions.
            return s["op"]+" "+(s["limit"] if s["kind"]!="value" else "порог скрыт")
        ticket(db,connection,sorted([fingerprint([i,other]),fingerprint([rule_id,spec])]),
               dict(kind=spec["kind"],day=spec.get("report_date") or spec.get("day"),
                    conditions=[describe(spec),describe(other)],reason="incompatible_bounds",
                    valid_from=max(s.get("valid_from") or "" for s in (spec,other)),
                    valid_to=min(s.get("valid_to") or "∞" for s in (spec,other)),
                    rules=sorted([i,rule_id])))


def staff(db,user):
    return bool(db.execute("SELECT 1 FROM support_staff WHERE user_id=?",(user,)).fetchone())


def _operator_view(data):
    """Allow only the redacted expressions created by the conflict detector."""
    if not isinstance(data,dict):
        data={}
    def day(key):
        value = data.get(key)
        if isinstance(value,str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",value):
            try:
                return datetime.fromisoformat(value).date().isoformat()
            except ValueError:
                return None
        if key == "valid_to" and value == "∞":
            return value
        return None
    valid = ("rows","value","null_share","sum","combined")
    kind = data.get("kind") if data.get("kind") in valid else "unknown"
    reason = data.get("reason")
    if kind=="unknown" or reason not in ("joint_conflict","incompatible_bounds","review"):
        reason = "review"
    def safe(line):
        if not isinstance(line,str) or len(line)>96:
            return False
        op = r"(?:<=|>=|==|=|<|>|≤|≥|!=) "
        rows = r"[0-9]{1,18}"
        share = r"(?:[0-9]{1,2}(?:\.[0-9]{1,9})?|100(?:\.0{1,9})?)"
        if kind=="combined":
            return (re.fullmatch(r"X[0-9]{1,3}(?: \+ X[0-9]{1,3})? "+op+"порог скрыт",line)
                    or re.fullmatch("Строки "+op+rows,line)
                    or re.fullmatch(r"NULL % · X[0-9]{1,3} "+op+share,line))
        rhs = {"rows":rows,"null_share":share}.get(kind,"порог скрыт")
        return kind!="unknown" and re.fullmatch(op+rhs,line)
    lines = data.get("conditions")
    if not isinstance(lines,list):
        lines = []
    return dict(kind=kind,day=day("day"),valid_from=day("valid_from"),valid_to=day("valid_to"),
                reason=reason,conditions=[x if safe(x) else "Условие скрыто" for x in lines])


def install(app,state,owner,error):
    from . import support_atlas
    support_atlas.install(app,state,owner,error,staff)
    @app.get("/api/support/access")
    def access(request:Request):
        user=owner(request)
        with state.transaction() as db:
            return dict(staff=staff(db,user))

    def listing(request,backoffice):
        user=owner(request)
        with state.transaction() as db:
            if backoffice and not staff(db,user):
                raise error(403,"Нужна роль поддержки.")
            rows=db.execute("""SELECT t.id,t.status,t.version,t.updated,t.payload FROM conflict_tickets t
                JOIN connections c ON c.id=t.connection_id WHERE ? OR c.user_id=?
                ORDER BY t.status='open' DESC,t.updated DESC LIMIT 200""",(backoffice,user)).fetchall()
        items=[]
        for key,status,version,updated,raw in rows:
            try:
                payload=json.loads(raw)
            except (ValueError,TypeError,RecursionError):
                payload=None
            if backoffice:
                payload=_operator_view(payload)
            elif not isinstance(payload,dict) or not all(isinstance(payload.get(k),list) for k in ("conditions","rules")):
                payload=dict(_operator_view({}),rules=[])
            items.append(dict(id=key,status=status,version=version,updated=updated,**payload))
        if owner(request)!=user:
            raise error(403,"Доступ изменился.")
        if backoffice:
            with state.transaction() as db:
                if not staff(db,user):
                    raise error(403,"Доступ отозван.")
        return {"items":items}

    @app.get("/api/support/tickets")
    def queue(request:Request):
        return listing(request,True)

    @app.get("/api/rules/conflicts")
    def personal(request:Request):
        return listing(request,False)

    @app.post("/api/support/update")
    def update(request:Request,body:Change):
        user=owner(request)
        with state.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            if not staff(db,user):
                raise error(403,"Доступ отозван.")
            now=datetime.now(timezone.utc).isoformat()
            changed=db.execute("""UPDATE conflict_tickets SET status=?,version=version+1,updated=?
                WHERE id=? AND version=? AND status<>?""",(body.status,now,body.id,body.version,body.status))
            if not changed.rowcount:
                raise error(409,"Обновите список заявок.")
            db.execute("INSERT INTO support_actions VALUES(?,?,?,?)",(body.id,user,body.status,now))
        return {"status":body.status}


if __name__=="__main__":
    from pathlib import Path
    cli=argparse.ArgumentParser()
    cli.add_argument("database",type=Path)
    cli.add_argument("action",choices=("grant","revoke"))
    cli.add_argument("user_id",type=int)
    args=cli.parse_args()
    from contextlib import closing
    with closing(sqlite3.connect(args.database.resolve().as_uri()+"?mode=rw",uri=True)) as db,db:
        db.execute("PRAGMA foreign_keys=ON")
        if args.action=="grant":
            db.execute("INSERT OR IGNORE INTO support_staff VALUES(?)",(args.user_id,))
        else:
            db.execute("DELETE FROM support_staff WHERE user_id=?",(args.user_id,))
