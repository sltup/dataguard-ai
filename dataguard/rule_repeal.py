"""An indexed public notice may end a cited, dated monitor only after owner review."""
import json
import re
import sqlite3
import time
from contextlib import closing
from datetime import date, datetime, timezone
from uuid import uuid4

from . import regulatory_corpus as corpus, rule_timeline as timeline
from .act_search import accepted
from .monitoring import transition
from .property_search import words
from .rule_graph import fingerprint

# Look for a passage to review. Never infer the effective date or issue a cancellation from text.
_TERMS = '("утративш"* OR "утратил"* OR "утрачива"* OR "отменить" OR "отменяется" OR "исключить" OR "repeal"* OR "withdrawn")'
_WORDING = re.compile(
    r"\b(?:(?:признать|считать)\b[^!?]{0,600}?\bутративш\w+\s+силу|"
    r"(?:утратил[аои]?|утрачива(?:ет|ют))\s+силу|"
    r"(?:отменить|отменяется)\s+(?:действие\s+)?(?:приказ|указани\w+|положени\w+|пункт|инструкци\w+|информационное письмо)|"
    r"(?:абзац|подпункт|пункт|раздел|приложение)\b[^;!?\n]{0,95}?\s+исключить|"
    r"(?:is|are)\s+(?:hereby\s+)?repealed|"
    r"(?:paragraphs?|sections?|articles?|standards?|regulations?|requirements?)\s+[\w.-]+\s+"
    r"(?:is|are)\s+(?:hereby\s+)?withdrawn)\b", re.I)
_NEGATED = re.compile(r"\b(?:не\s+(?:признать|считать|утративш\w+|утратил\w*|утрачива\w+|отмен\w+|исключить)|"
                      r"предлагается|проект\s+(?:приказа|указания|положения|закона)|not\s+(?:repealed|withdrawn)|"
                      r"draft|proposed)\b", re.I)
_SELECT = """SELECT s.rowid AS sid,p.authority,p.document,p.digest,p.url,p.locator,s.page,s.body AS text
    FROM passages s JOIN publications p ON p.ref=s.ref
    WHERE p.authority=? AND p.locator NOT IN ('annex','ocr','supplement','worksheet')
      AND s.quality='text' AND s.example=0 """


def notices(authority, *, query="", exact=None):
    """IDs in this namespace cannot become a rule candidate or be used as arbitrary SQL."""
    acts = list(dict.fromkeys(h.number for h in accepted(query)))[:4]
    tokens = list(dict.fromkeys(words(query)))[:6]
    search = _TERMS
    if tokens:
        search += " AND (" + " OR ".join('"' + word[:max(5, len(word)-2)] + '"*' for word in tokens) + ")"
    if exact:
        if not re.fullmatch(r"[1-9][0-9]{0,17}\.[a-f0-9]{64}", exact):
            return []
        sql, args = _SELECT + " AND s.rowid=?", (int(exact.split(".")[0]),)
    elif acts:
        # A split act number or an adjacent word must not be reduced to a bare numeric prefix.
        marks = ",".join("?" for _ in acts)
        sql = _SELECT + f""" AND s.rowid IN (SELECT section FROM act_links WHERE number IN ({marks}))
                           AND passages MATCH ? ORDER BY rank LIMIT 100"""
        args = (*acts, _TERMS)
    else:
        sql, args = _SELECT + " AND passages MATCH ? ORDER BY rank LIMIT 100", (search,)
    found = {}
    for uri in corpus.indexes(corpus.ROOT):
        with closing(sqlite3.connect(uri, uri=True)) as index:
            index.row_factory = sqlite3.Row
            for raw in index.execute(sql, (authority, *args)):
                row = dict(raw)
                sid = row.pop("sid")
                if (corpus.discovery.outside(row["digest"], row["page"]) or not _WORDING.search(row["text"])
                        or _NEGATED.search(row["text"])):
                    continue
                key = fingerprint(row)
                row["id"] = f"{sid}.{key}"
                if exact:
                    if row["id"] == exact:
                        return [row]
                    continue
                found[key] = row
                if len(found) >= 20:
                    return list(found.values())
    return list(found.values())


def anchor(db, user, rule_id, error):
    row = db.execute("""SELECT r.connection_id,r.table_name,r.spec FROM custom_rules r
        JOIN connections c ON r.connection_id=c.id
        WHERE r.rowid=? AND c.user_id=? AND r.interval_seconds IS NOT NULL AND r.status!='archived'""",
        (rule_id, user)).fetchone()
    if not row:
        raise error(404, "Действующая редакция не найдена.")
    spec = json.loads(row["spec"])
    if not spec.get("evidence") or not spec.get("report_date"):
        raise error(409, "Для отмены по акту нужна проверка с отчётной датой и привязанным источником.")
    return row["connection_id"], row["table_name"], spec


def impact(db, user, rule_id, effective, notice_id, error):
    connection, table, spec = anchor(db, user, rule_id, error)
    try:
        if date.fromisoformat(effective).isoformat() != effective:
            raise ValueError
    except ValueError:
        raise error(400, "Укажите первый день, когда требование больше не действует.") from None
    if spec.get("valid_to") and effective >= spec["valid_to"]:
        raise error(409, "Эта редакция заканчивается до указанной отмены.")
    basis = spec["evidence"]
    matches = notices(basis["authority"], exact=notice_id)
    if not matches or matches[0]["digest"] == basis["digest"]:
        raise error(409, "Нет подтверждённого фрагмента другого акта того же ведомства. Повторите поиск.")
    notice = matches[0]
    key = timeline.family(table, spec)
    if db.execute("""SELECT 1 FROM rule_repeals WHERE connection_id=? AND family=? AND effective_on<=?""",
                  (connection, key, effective)).fetchone():
        raise error(409, "Для этого периода отмена уже зарегистрирована.")
    selected = []
    for row in db.execute("""SELECT r.rowid AS rid,r.token,r.spec,r.issues,r.enabled,e.id AS edition
          FROM custom_rules r JOIN rule_editions e ON r.rowid=e.rule_id AND e.connection_id=r.connection_id
          WHERE r.connection_id=? AND r.table_name=? AND r.interval_seconds IS NOT NULL
            AND e.superseded_at IS NULL AND e.report_date>=? AND e.candidate=?
          ORDER BY e.report_date,r.rowid""", (connection, table, effective, basis["id"])):
        if timeline.family(table, json.loads(row["spec"])) == key:
            selected.append(row)
    result = dict(rule_id=rule_id, effective_on=effective, evidence=basis, notice=notice,
                  affected=[json.loads(r["spec"])["report_date"] for r in selected],
                  incidents=sum(len(json.loads(r["issues"])) for r in selected),
                  paused=sum(not r["enabled"] for r in selected))
    # Bind approval to the exact affected editions and current open incidents, including paused rules.
    state = []
    for r in selected:
        # An incident may have closed and reopened with the same code since preview.
        opening = db.execute("""SELECT max(id) FROM monitor_incidents WHERE user_id=? AND connection_id=?
            AND table_name=? AND status='opened' AND code IN (SELECT value FROM json_each(?))""",
            (user,connection,table,r["issues"])).fetchone()[0]
        state.append((r["rid"],r["edition"],r["enabled"],r["issues"],opening))
    snapshot = fingerprint([connection, key, spec, result, state])
    return connection, table, key, selected, result, snapshot


def preview(db, user, body, error):
    connection, _, _, _, plan, snapshot = impact(db, user, body.rule_id, body.effective_on, body.notice, error)
    now = time.time()
    db.execute("DELETE FROM repeal_previews WHERE expires<?", (now,))
    count = db.execute("""SELECT count(*) FROM repeal_previews p JOIN connections c ON p.connection_id=c.id
                          WHERE c.user_id=?""", (user,)).fetchone()[0]
    if count >= 50:
        raise error(429, "Слишком много предпросмотров. Повторите через 10 минут.")
    token = uuid4().hex
    db.execute("""INSERT INTO repeal_previews(token,connection_id,rule_id,notice_id,effective_on,plan_hash,expires)
                  VALUES (?,?,?,?,?,?,?)""",
               (token, connection, body.rule_id, body.notice, body.effective_on, snapshot, now + 600))
    return dict(plan, token=token)


def close_incidents(db, user, connection, table, rule_id, now, status, effective):
    row = db.execute("""SELECT token,issues FROM custom_rules WHERE connection_id=? AND rowid=?""",
                     (connection, rule_id)).fetchone()
    active = json.loads(row["issues"])
    if not active:
        return
    reason = "Основание утратило силу" if status == "withdrawn" else "Утверждена новая редакция"
    transition(db, user, connection, table, now, {"active_issues": active}, dict.fromkeys(active, False),
               dict(rule=f"Правило №{rule_id}", scope=f"С {effective}", detail=reason), closing_status=status)
    db.execute("UPDATE custom_rules SET issues='[]' WHERE connection_id=? AND rowid=?", (connection, rule_id))


def confirm(db, user, body, error):
    if not body.confirmed:
        raise error(400, "Нужно подтверждение отмены и её даты.")
    intent = db.execute("""SELECT p.* FROM repeal_previews p JOIN connections c ON c.id=p.connection_id
                           WHERE p.token=? AND c.user_id=?""", (body.token, user)).fetchone()
    if not intent:
        raise error(404, "Предпросмотр недоступен.")
    if intent["expires"] < time.time():
        raise error(409, "Срок подтверждения истёк. Повторите предпросмотр.")
    effective, anchor_id = intent["effective_on"], intent["rule_id"]
    connection, table, key, selected, plan, snapshot = impact(
        db, user, anchor_id, effective, intent["notice_id"], error)
    if snapshot != intent["plan_hash"]:
        raise error(409, "Изменились основание, редакция или затронутые проверки. Повторите предпросмотр.")
    now = datetime.now(timezone.utc).isoformat()
    # Store only a verified public reference. Never persist free text from the request or the source.
    reference = json.dumps({k: v for k, v in plan["notice"].items() if k != "text"}, ensure_ascii=False)
    db.execute("""INSERT INTO rule_repeals(connection_id,family,rule_id,effective_on,recorded_at,notice,affected,incidents)
                  VALUES(?,?,?,?,?,?,?,?)""",
               (connection, key, anchor_id, effective, now, reference, len(selected), plan["incidents"]))
    for row in selected:
        close_incidents(db, user, connection, table, row["rid"], now, "withdrawn", effective)
        db.execute("""UPDATE rule_editions SET superseded_at=?,archive_reason='repealed',effective_on=?,notice=?
                      WHERE id=? AND connection_id=? AND superseded_at IS NULL""",
                   (now, effective, reference, row["edition"], connection))
        db.execute("""UPDATE custom_rules SET enabled=0,status='archived',next_at=NULL,secret_key=NULL,
                      confirmed_input=NULL,detail='' WHERE rowid=? AND connection_id=?""",
                   (row["rid"], connection))
    db.execute("DELETE FROM repeal_previews WHERE token=?", (body.token,))
    return dict(affected=plan["affected"], incidents=plan["incidents"], effective_on=effective)
