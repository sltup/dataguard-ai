"""Administrative decisions for the public catalogue, independent of user schedules."""
import argparse
from contextlib import closing
from functools import lru_cache
import json
from pathlib import Path
import re
import sqlite3
from typing import Literal

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from . import regulatory_archive as archive, regulatory_policy as policy
from .rule_graph import fingerprint


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: int = Field(ge=1, lt=2**63)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")


class Preparation(Selection):
    condition: policy.Condition


class Decision(Selection):
    decision: Literal["approve", "reject", "acknowledge"]
    reviewed: bool
    note: str = Field(default="", max_length=400)


class Search(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    query: str = Field(min_length=2, max_length=160)
    authority: Literal["basel", "cbr", "minfin"] | None = None


def is_admin(db, user):
    return db.execute("SELECT 1 FROM regulatory_admins WHERE user_id=?", (user,)).fetchone() is not None


def active(db, series=None):
    """Truncate the selectable period of a superseded method, never rewrite its audit record."""
    query = """SELECT r.policy FROM archive_reviews r JOIN archive_actions a ON a.review_id=r.id
               WHERE r.status='approved' AND a.action='approve'"""
    params = ()
    if series:
        query += " AND r.series=?"
        params = (series,)
    latest = {}
    for raw, in db.execute(query + " ORDER BY a.id DESC", params):
        item = json.loads(raw)
        card = policy.card(item)
        key = item["series"]
        card["valid_to"] = min(card["valid_to"], latest.get(key, card["valid_to"]))
        latest[key] = card["valid_from"]
        if card["valid_from"] < card["valid_to"]:
            yield card, item


def lookup(db, key, day):
    if not re.fullmatch(r"publication:[a-f0-9]{64}:[a-f0-9]{64}", key):
        return None
    for card, item in active(db, key.rsplit(":", 1)[0]):
        if card["key"] == key and card["valid_from"] <= day < card["valid_to"]:
            return item
    return None


def current(db, spec):
    if not spec.get("public_policy"):
        return not str(spec.get("link", "")).startswith(policy.PREFIX)
    return lookup(db, spec["method"]["key"], spec["day"]) == spec["public_policy"]


def prior_rule(db, item):
    previous = next(active(db, item["series"]), None)
    if previous:
        return previous[0]
    return None


def overview(state, user):
    with state.transaction() as db:
        db.row_factory = sqlite3.Row
        admin = is_admin(db, user)
        feeds = {r["authority"]: dict(r) for r in db.execute("""SELECT f.authority, f.checked, f.state,
                    f.last_ok,f.size,f.sampled,f.indexed,f.errors,
                    (SELECT count(*) FROM archive_links l WHERE l.authority=f.authority
                     AND l.indexed_metadata IS NOT l.metadata) AS backlog
                    FROM archive_feeds f""")}
        row = db.execute("SELECT state FROM archive_queue").fetchone()
        pending = db.execute("SELECT count(*) FROM archive_reviews WHERE status='pending'").fetchone()[0] if admin else None
        return dict(admin=admin, pending=pending, state=(row[0] if row else "idle") if state.archive_online else "offline",
                    feeds=[feeds.get(a, dict(authority=a, state="idle")) for a in archive.ORDER])


def entry(row):
    return dict(id=row["id"], revision=row["revision"], source=json.loads(row["source"]),
                suggestion=json.loads(row["suggestion"]), draft=json.loads(row["draft"]) if row["draft"] else None,
                status=row["status"], created=row["created"], updated=row["updated"],
                previous=row["previous"], stamp=row["stamp"], blocked=bool(row["blocked"]))


@lru_cache(maxsize=1)
def references():
    """Public titles and method IDs only. Never enumerate customer workspaces or alerts."""
    from . import basel_lineage, regulatory_monitor
    direct, related = basel_lineage.mapping()
    methods = {}
    for key, card in regulatory_monitor.definitions():
        methods[key] = (card["authority"],card["title"],card["clause"],card.get("code"),card["url"])
    return direct, related, methods


def affected(item, approved):
    """Bounded cross-references for an administrator, not an applicability verdict."""
    direct, related, methods = references()
    source = item["source"]
    field = item["suggestion"].get("field")
    clause = source["clause"]
    agency = source["authority"]
    reference = clause.partition(archive.FRAGMENT)[0] if agency=="basel" else clause
    results = {}
    for key, (authority,title,place,code,url) in methods.items():
        if agency!=authority:
            continue
        if agency=="basel" and key in direct.get(reference, ()):
            cause="clause"
        elif agency=="basel" and key in related.get(reference, ()):
            cause="dependency"
        elif url.split("#")[0]==source["url"].split("#")[0]:
            cause="document"
        elif field and field==code:
            cause="metric"
        else:
            continue
        results[key]=dict(key=key,title=title,clause=place,match=cause)
    for card in approved:
        if (card["authority"]==agency and card["document"]==source["document"] and card["clause"]==clause):
            results[card["key"]]=dict(key=card["key"],title=card["title"],clause=clause,match="approved")
    ordered = sorted(results.values(),key=lambda r:(("approved","clause","dependency","metric","document")
                                                   .index(r["match"]),r["key"]))
    return dict(total=len(ordered), rules=ordered[:12])


def matches_excerpt(db,item):
    source = item["source"]
    if not source.get("quote") or source.get("advisory"):
        return False
    matches = db.execute("""SELECT t.body FROM archive_text t JOIN archive_versions v ON v.version=t.version
                            JOIN archive_reviews r ON r.version=v.version
                            WHERE r.id=? AND v.version=? AND v.authority=? AND t.document=?
                            AND t.clause=? AND t.url=? AND t.digest=? LIMIT 2""",
                         (item["id"],source["version"],source["authority"],source["document"],
                          source["clause"],source["url"],source["digest"])).fetchall()
    return len(matches)==1 and source["quote"] in " ".join(matches[0][0].split())


JOIN = """SELECT r.*,v.stamp,h.previous,
          (l.head IS NOT r.version OR h.version IS NOT r.version OR l.indexed_metadata IS NOT l.metadata
           OR f.state='unavailable'
           OR l.issue IS NOT NULL OR json_extract(r.source,'$.version') IS NOT r.version) AS blocked
          FROM archive_reviews r JOIN archive_versions v ON v.version=r.version
          JOIN archive_links l ON l.authority=v.authority AND l.ref=v.ref
          LEFT JOIN archive_feeds f ON f.authority=v.authority
          JOIN archive_history h ON h.id=r.event """


def install(app, state, owner, error):
    def authorize(db, request):
        user = owner(request)
        if not is_admin(db, user):
            raise error(403, "Требуются права администратора нормативных правил.")
        return user

    @app.get("/api/rules/updates")
    def updates(request: Request):
        return overview(state, owner(request))

    @app.post("/api/rules/updates/search")
    def search(request: Request, body: Search):
        owner(request)
        words = re.findall(r"\w+", body.query)[:8]
        if not words:
            return []
        query = " AND ".join('"' + word + '"' for word in words)
        with state.transaction() as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute("""SELECT v.authority, t.document, t.clause,
                    t.url, t.digest, v.version, snippet(archive_text,0,'','',' … ',36) AS excerpt
                    FROM archive_text t JOIN archive_versions v ON v.version=t.version
                    JOIN archive_links l ON l.head=v.version
                    WHERE archive_text MATCH ? AND (? IS NULL OR v.authority=?) ORDER BY rank LIMIT 25""",
                    (query, body.authority, body.authority))]

    @app.get("/api/rules/approvals")
    def listing(request: Request, status: Literal["pending", "approved", "rejected", "superseded", "acknowledged"]="pending",
                before: int | None=None, authority: Literal["basel", "cbr", "minfin"] | None=None):
        with state.transaction() as db:
            db.row_factory = sqlite3.Row
            authorize(db, request)
            if before is not None and not 0 < before < 2**63:
                raise error(400, "Проверьте номер страницы.")
            rows = db.execute(JOIN + """WHERE r.status=? AND (? IS NULL OR r.id<?)
                              AND (? IS NULL OR v.authority=?) ORDER BY r.id DESC LIMIT 21""",
                              (status, before, before, authority, authority)).fetchall()
            items = [entry(row) for row in rows[:20]]
            approved = [card for card,_ in active(db)] if items else []
            for item in items:
                item["affected"] = affected(item,approved)
                item["actions"] = [dict(r) for r in db.execute("""SELECT admin_id,action,revision,recorded,note
                                   FROM archive_actions WHERE review_id=? ORDER BY id DESC LIMIT 8""", (item["id"],))]
            return dict(items=items, before=items[-1]["id"] if len(rows)>20 else None)

    def select(db, body):
        row = db.execute(JOIN + "WHERE r.id=?", (body.id,)).fetchone()
        if not row:
            raise error(404, "Предложение не найдено.")
        if row["status"] != "pending" or row["revision"] != body.revision:
            raise error(409, "Предложение изменилось или уже рассмотрено. Обновите очередь.")
        return entry(row)

    @app.post("/api/rules/approvals/prepare")
    def prepare(request: Request, body: Preparation):
        with state.transaction() as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            admin = authorize(db, request)
            item = select(db, body)
            if item["blocked"] or item["source"].get("advisory"):
                raise error(409, "Нужна повторная сверка публикации.")
            proposal = policy.policy(item["source"], body.condition.model_dump())
            previous = prior_rule(db, proposal)
            if previous and body.condition.valid_from < previous["valid_from"]:
                raise error(409, "У этого показателя уже есть более поздняя редакция.")
            if previous and previous["revision"] == proposal["revision"]:
                raise error(409, "Эта редакция уже утверждена.")
            draft = dict(condition=body.condition.model_dump(), previous=previous, expression=body.condition.expression())
            revision = fingerprint([body.id, body.revision, draft, admin])
            stamp = archive.now()
            db.execute("UPDATE archive_reviews SET revision=?,draft=?,updated=? WHERE id=?",
                       (revision, json.dumps(draft), stamp, item["id"]))
            db.execute("""INSERT INTO archive_actions(review_id,admin_id,action,revision,recorded,draft,note)
                          VALUES(?,?,'prepare',?,?,?,'')""", (body.id, admin, revision, stamp, json.dumps(draft)))
            return dict(revision=revision, draft=draft, id=body.id)

    @app.post("/api/rules/approvals/decide")
    def decide(request: Request, body: Decision):
        # Hash large evidence files outside the writer transaction. Recheck permissions and head below.
        approve = body.decision == "approve"
        with state.transaction() as db:
            db.row_factory = sqlite3.Row
            admin = authorize(db, request)
            check = select(db, body)
            if not body.reviewed or body.note and not body.note.isprintable():
                raise error(400, "Подтвердите проверку публикации.")
            if bool(check["source"].get("advisory")) != (body.decision=="acknowledge"):
                raise error(409, "Выберите решение, допустимое для этого типа изменения.")
            if approve:
                if not check["draft"] or check["blocked"] or not matches_excerpt(db,check):
                    raise error(409, "Требуется полное условие и актуальный источник.")
                manifest = db.execute("SELECT manifest FROM archive_versions WHERE version=?",
                                      (check["source"]["version"],)).fetchone()[0]
        if approve:
            try:
                verified = archive.verify_objects(archive.folder(state), json.loads(manifest))
            except (OSError, ValueError):
                verified = False
            if not verified:
                raise error(409, "Не удалось подтвердить целостность архива.")
        with state.transaction() as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            if authorize(db, request) != admin:
                raise error(403, "Права администратора изменились.")
            item = select(db, body)
            if item != check:
                raise error(409, "Публикация изменилась во время проверки.")
            published = series = None
            if approve:
                if not matches_excerpt(db,item):
                    raise error(409, "Фрагмент не совпадает с архивом.")
                proposal = policy.policy(item["source"], item["draft"]["condition"])
                if prior_rule(db, proposal) != item["draft"]["previous"]:
                    raise error(409, "Действующая редакция изменилась. Подготовьте условие заново.")
                published, series = json.dumps(proposal), proposal["series"]
            stamp = archive.now()
            status = {"approve":"approved","reject":"rejected","acknowledge":"acknowledged"}[body.decision]
            db.execute("""UPDATE archive_reviews SET status=?,updated=?,actor=?,policy=?,series=?
                          WHERE id=? AND status='pending' AND revision=?""",
                       (status, stamp, admin, published, series, body.id, body.revision))
            db.execute("""INSERT INTO archive_actions(review_id,admin_id,action,revision,recorded,note)
                          VALUES(?,?,?,?,?,?)""", (body.id, admin, body.decision, body.revision, stamp, body.note))
            return dict(id=body.id, status=status)


def role(database, action, user_id):
    """No web grant, no automatic privileges for the first signup or support staff."""
    if action not in ("grant", "revoke"):
        raise ValueError("Invalid role action")
    with closing(sqlite3.connect(Path(database).resolve().as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone():
            raise ValueError("Пользователь не найден.")
        if action == "grant":
            db.execute("INSERT OR IGNORE INTO regulatory_admins VALUES(?)", (user_id,))
        else:
            db.execute("DELETE FROM regulatory_admins WHERE user_id=?", (user_id,))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("database", type=Path)
    cli.add_argument("action", choices=("grant", "revoke"))
    cli.add_argument("user_id", type=int)
    args = cli.parse_args()
    role(args.database, args.action, args.user_id)
