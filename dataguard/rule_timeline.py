"""Half-open business windows and immutable approval / result history."""
import json
from datetime import date, datetime, timezone
from decimal import Decimal

from .rule_graph import fingerprint

DDL = """
CREATE TABLE IF NOT EXISTS rule_editions(
    id INTEGER PRIMARY KEY, connection_id INTEGER NOT NULL REFERENCES connections(id) ON DELETE CASCADE,
    rule_id INTEGER NOT NULL, recorded_at TEXT NOT NULL, superseded_at TEXT, revision TEXT NOT NULL,
    report_date TEXT, valid_from TEXT, valid_to TEXT, candidate TEXT, op TEXT, threshold TEXT, standard TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS active_edition ON rule_editions(connection_id,rule_id) WHERE superseded_at IS NULL;
CREATE TABLE IF NOT EXISTS rule_results(
    edition INTEGER NOT NULL REFERENCES rule_editions(id) ON DELETE CASCADE,
    checked_at TEXT NOT NULL, status TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS by_edition ON rule_results(edition,checked_at);
"""


def apply_window(spec,body):
    day=body.day or body.report_date
    if not any((body.candidate,body.replaces,body.report_date,body.valid_from,body.valid_to)):
        return
    start,end=body.valid_from,body.valid_to or None
    try:
        if not day or not start or (body.day and body.report_date and body.day!=body.report_date):
            raise ValueError
        if any(date.fromisoformat(d).isoformat()!=d for d in (start,day,end) if d):
            raise ValueError
        if day<start or (end and day>=end):
            raise ValueError
    except ValueError:
        raise ValueError("Срез должен входить в срок действия. Конечная дата не включается.") from None
    if not body.day and spec["engine"]!="duckdb":
        raise ValueError("Для внешней витрины требуется поле DATE и фиксированный срез.")
    spec.update(valid_from=start,valid_to=end,report_date=day)
    spec["scope"]+=f" · срез {day} · с {start}"+(f" до {end} исключительно" if end else " без даты окончания")


def conflicts(left,right):
    if left.get("kind") not in {"rows","value","null_share"}:
        return False
    if any(left.get(k)!=right.get(k) for k in ("kind","field","day_column","day","report_date")):
        return False
    if max(s.get("valid_from") or "" for s in (left,right))>=min(s.get("valid_to") or "9999-12-31" for s in (left,right)):
        return False
    lower,upper=[],[]
    for s in (left,right):
        value=Decimal(s["limit"])
        if s["op"] in ("=",">",">="):
            lower.append((value,s["op"]==">"))
        if s["op"] in ("=","<","<="):
            upper.append((value,s["op"]!="<"))
    if not lower or not upper:
        return False
    lo,strict=max(lower)
    hi,inclusive=min(upper)
    if left["kind"]=="rows":
        return int(lo)+strict>int(hi)-(not inclusive)
    return lo>hi or (lo==hi and (strict or not inclusive))


def active(db,connection,table):
    return {i:json.loads(raw) for i,raw in db.execute("""SELECT rowid,spec FROM custom_rules
        WHERE connection_id=? AND table_name=? AND enabled=1""",(connection,table))}


def conflict_text(spec,others):
    for other in others:
        if conflicts(spec,other):
            day=spec.get("report_date") or spec.get("day") or "вся витрина"
            start=max(s.get("valid_from") or "" for s in (other,spec))
            end=min(s.get("valid_to") or "∞" for s in (other,spec))
            window=f" Пересечение [{start}, {end})." if start else ""
            return (f"Конфликт условий · {day}. {other['summary']} и {spec['summary']}."
                    f"{window} Сверьте единицы, периметр и редакции. Уточните условие или замените прежнюю редакцию.")
    from .consistency import related
    group=dict(enumerate(others))
    group[-1]=spec
    issues=related(group,-1)
    if issues:
        result=issues[0]
        label="Несовместимы вместе" if result["status"]=="conflict" else "Нужна ручная проверка"
        return label+" · "+" / ".join(group[i]["summary"] for i in result["core"])
    return None


def method_plan(db,connection,table,spec,version,*,confirming=False):
    """Match exactly one previously approved calculation on this ledger and date."""
    if not spec.get("method"):
        return []
    rows=db.execute("""SELECT r.rowid, r.spec, r.enabled, r.issues, r.interval_seconds, e.id, e.method
        FROM custom_rules r JOIN rule_editions e ON r.rowid=e.rule_id AND e.connection_id=r.connection_id
        WHERE r.connection_id=? AND r.table_name=? AND r.interval_seconds IS NOT NULL
          AND e.superseded_at IS NULL AND (r.enabled OR r.status='paused')
          AND json_extract(r.spec,'$.engine')='finance' AND json_extract(r.spec,'$.form')=?
          AND json_extract(r.spec,'$.link')=? AND e.report_date=?
          AND json_extract(r.spec,'$.organization') IS ?""",
        (connection,table,spec["form"],spec["link"],spec["day"],spec.get("organization"))).fetchall()
    if not rows:
        return []
    if len(rows)!=1:
        raise ValueError("Есть несколько расчётов на одну дату. Сверьте их по отдельности.")
    i,raw,enabled,issues,interval,eid,recorded=rows[0]
    previous=json.loads(raw)
    if not version or previous.get("method")!=(json.loads(recorded) if recorded else None):
        raise ValueError("Не удалось подтвердить версию книги или методики. Повторите предпросмотр.")
    if previous.get("method")==spec["method"]:
        if confirming:
            raise ValueError("Этот расчёт уже включён." if enabled else "Расчёт на паузе. Возобновите его в списке правил.")
        return []
    return [dict(id=i,day=spec["day"],revision=fingerprint(previous),edition=eid,paused=not enabled,
                 interval=interval,incidents=len(json.loads(issues)),issues=fingerprint(issues),
                 version=version,method=previous.get("method"))]


def replacement(db, connection, table, spec):
    rule_id = spec["replaces"]
    rules, versions = {}, {}
    for i, raw, enabled, version in db.execute("""SELECT r.rowid,r.spec,r.enabled,e.id
            FROM custom_rules r JOIN rule_editions e ON r.rowid=e.rule_id AND e.connection_id=r.connection_id
            WHERE r.connection_id=? AND r.table_name=? AND r.interval_seconds IS NOT NULL
            AND e.superseded_at IS NULL AND (r.enabled OR r.status='paused')""", (connection,table)):
        rules[i] = json.loads(raw)
        versions[i] = dict(paused=not enabled, edition=version)
    old=rules.get(rule_id)
    if not old or not old.get("report_date") or old["report_date"]!=spec["report_date"]:
        raise ValueError("Выберите действующее правило на ту же дату и витрину.")
    if any(old.get(k)!=spec.get(k) for k in ("day_column","kind","field","second")):
        raise ValueError("Для замены сохраните показатель и поле отчётной даты.")
    if old.get("evidence") and old["evidence"]["authority"] != spec.get("evidence", {}).get("authority"):
        raise ValueError("Для изменения нормативной проверки выберите источник того же ведомства.")
    def identity(s):
        return {k:s.get(k) for k in ("kind","field","second","day_column","op","limit","valid_from","valid_to","evidence")}
    affected=[]
    for i,previous in rules.items():
        day=previous.get("report_date")
        if not day or identity(previous)!=identity(old) or not spec["valid_from"]<=day:
            continue
        if spec["valid_to"] and day>=spec["valid_to"]:
            continue
        if not old.get("day_column") and i!=rule_id:
            continue
        affected.append(dict(id=i,day=day,revision=fingerprint(previous),**versions[i]))
    return sorted(affected,key=lambda x:(x["day"],x["id"]))


def for_slice(spec,day):
    item={k:v for k,v in spec.items() if k not in ("plan","replaces")}
    if item["day"]:
        item["scope"]=item["scope"].replace(item["report_date"],day,2)
        item["day"]=day
    item["report_date"]=day
    return item


def migrate(db):
    """Snapshot only the approved condition and its public citation, never client cells."""
    columns = {r[1] for r in db.execute("PRAGMA table_info(rule_editions)")}
    for name in ("standard", "kind", "evidence", "archive_reason", "effective_on", "notice", "successor_id", "family","method"):
        if name not in columns:
            db.execute(f"ALTER TABLE rule_editions ADD COLUMN {name} " + ("INTEGER" if name == "successor_id" else "TEXT"))
    if "evidence" not in columns:
        # A previous release kept the full source only on the current rule. Never attribute
        # a newer source to an older approval, even when their thresholds happen to match.
        db.execute("""UPDATE rule_editions AS e SET evidence=json_extract(r.spec,'$.evidence'),
                      kind=json_extract(r.spec,'$.kind') FROM custom_rules AS r
                      WHERE r.rowid=e.rule_id AND r.connection_id=e.connection_id
                      AND e.superseded_at IS NULL AND e.candidate IS json_extract(r.spec,'$.evidence.id')""")
        db.execute("""UPDATE rule_editions AS e SET archive_reason='amended',
                      successor_id=n.id,effective_on=n.valid_from,notice=n.evidence
                      FROM rule_editions AS n WHERE e.connection_id=n.connection_id
                      AND e.rule_id=n.rule_id AND e.superseded_at=n.recorded_at""")
    if "family" not in columns:
        for eid, table, spec in db.execute("""SELECT e.id,r.table_name,r.spec FROM rule_editions e
                JOIN custom_rules r ON r.rowid=e.rule_id AND e.connection_id=r.connection_id
                WHERE e.candidate IS NOT NULL AND e.superseded_at IS NULL""").fetchall():
            db.execute("UPDATE rule_editions SET family=? WHERE id=?", (family(table, json.loads(spec)), eid))
    db.executescript("""
        CREATE TABLE IF NOT EXISTS repeal_previews(
            token TEXT PRIMARY KEY, connection_id INTEGER NOT NULL REFERENCES connections(id) ON DELETE CASCADE,
            rule_id INTEGER NOT NULL, notice_id TEXT NOT NULL, effective_on TEXT NOT NULL,
            plan_hash TEXT NOT NULL, expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS rule_repeals(
            id INTEGER PRIMARY KEY, connection_id INTEGER NOT NULL REFERENCES connections(id) ON DELETE CASCADE,
            family TEXT NOT NULL, rule_id INTEGER NOT NULL, effective_on TEXT NOT NULL, recorded_at TEXT NOT NULL,
            notice TEXT NOT NULL, affected INTEGER NOT NULL, incidents INTEGER NOT NULL,
            UNIQUE(connection_id,family,effective_on));
    """)


def family(table, spec):
    # Keep a scope for this condition on this mart, not for an entire act, issuer or client.
    ref = spec.get("evidence")
    if not ref:
        return None
    parts = {k: spec.get(k) for k in ("engine", "kind", "day_column", "field", "second", "op", "limit")}
    if parts["limit"] is not None:
        parts["limit"] = format(Decimal(parts["limit"]).normalize() or Decimal(0), "f")
    return fingerprint([table, ref["id"], parts])


def barred(db, connection, table, spec):
    key = family(table, spec)
    return bool(key and db.execute("""SELECT 1 FROM rule_repeals
        WHERE connection_id=:conn AND family=:key AND effective_on<=:day
        UNION ALL
        SELECT 1 FROM rule_editions old JOIN rule_editions replacement ON replacement.id=old.successor_id
        WHERE old.connection_id=:conn AND old.family=:key AND replacement.family<>old.family
        AND replacement.valid_from<=:day AND (replacement.valid_to IS NULL OR :day<replacement.valid_to)
        LIMIT 1""", dict(conn=connection, key=key, day=spec["report_date"])).fetchone())


def _reference(ref):
    return json.dumps(ref, ensure_ascii=False) if ref else None


def edition(db, connection, i, spec, now=None):
    now = now or datetime.now(timezone.utc).isoformat()
    source = _reference(spec.get("evidence"))
    table = db.execute("SELECT table_name FROM custom_rules WHERE connection_id=? AND rowid=?", (connection,i)).fetchone()[0]
    prior = db.execute("""UPDATE rule_editions SET superseded_at=?,archive_reason='amended',
        effective_on=?,notice=? WHERE connection_id=? AND rule_id=? AND superseded_at IS NULL
        RETURNING id""", (now, spec.get("valid_from"), source, connection, i)).fetchone()
    new_id = db.execute("""INSERT INTO rule_editions(connection_id,rule_id,recorded_at,revision,report_date,
        valid_from,valid_to,candidate,op,threshold,standard,kind,evidence,family,method) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (connection, i, now, fingerprint(spec), spec.get("report_date") or spec.get("day"),
         spec.get("valid_from"), spec.get("valid_to"), spec.get("evidence", {}).get("id"),
         spec.get("op"), spec.get("limit"), spec.get("standard"), spec.get("kind"), source, family(table,spec),
         _reference(spec.get("method")))).lastrowid
    if prior:
        db.execute("UPDATE rule_editions SET successor_id=? WHERE id=?", (new_id, prior[0]))


def history(db, user, day=None, known_at=None, archived=False, cursor=None):
    """Business day and timestamp of knowledge are independent. Limit is per page, not retention."""
    try:
        if day is not None and date.fromisoformat(day).isoformat() != day:
            raise ValueError
        if known_at is not None:
            instant = datetime.fromisoformat(known_at)
            if instant.tzinfo is None:
                raise ValueError
            known_at = instant.astimezone(timezone.utc).isoformat()
        before, check = (2**63 - 1,) * 2
        if cursor is not None:
            before, check = map(int, cursor.split("."))
            if not (0 < before < 2**63 and 0 <= check < 2**63):
                raise ValueError
    except (ValueError, OverflowError):
        raise ValueError("Проверьте отчётную дату, время с часовым поясом и страницу истории.") from None
    rows = db.execute("""SELECT e.id AS edition_id, e.rule_id, e.report_date, e.valid_from, e.valid_to,
        e.recorded_at, e.superseded_at, e.revision, e.op, e.threshold, e.standard, e.kind, e.candidate,
        e.evidence, e.archive_reason, e.effective_on, e.notice, e.successor_id, e.method,
        x.status, x.checked_at, coalesce(x.rowid,0) AS result_id,
        (SELECT json_object('effective_on',r.effective_on,'recorded_at',r.recorded_at,'notice',json(r.notice))
         FROM rule_repeals r WHERE r.connection_id=e.connection_id AND r.family=e.family
         AND (:at IS NULL OR r.recorded_at<=:at) AND (e.superseded_at IS NULL OR r.recorded_at<=e.superseded_at)
         ORDER BY r.effective_on LIMIT 1) AS repeal
        FROM rule_editions e JOIN connections c ON c.id=e.connection_id
        LEFT JOIN rule_results x ON x.edition=e.id AND (:at IS NULL OR x.checked_at<=:at)
        WHERE c.user_id=:user AND (:day IS NULL OR e.report_date=:day)
         AND (:at IS NULL OR e.recorded_at<=:at)
         AND (NOT :archive OR (e.superseded_at IS NOT NULL AND (:at IS NULL OR e.superseded_at<=:at)))
         AND (e.id<:before OR (e.id=:before AND coalesce(x.rowid,0)<:check))
        ORDER BY e.id DESC,x.rowid DESC LIMIT 201""",
        dict(user=user, at=known_at, day=day, archive=archived, before=before, check=check)).fetchall()
    items = []
    for row in rows[:200]:
        item = dict(row)
        if known_at and (item["superseded_at"] or "") > known_at:
            for field in ("superseded_at", "archive_reason", "effective_on", "notice", "successor_id"):
                item[field] = None
        for field in ("evidence", "notice", "repeal", "method"):
            if item[field]:
                item[field] = json.loads(item[field])
        items.append(item)
    following = f'{items[-1]["edition_id"]}.{items[-1]["result_id"]}' if len(rows) > 200 else None
    return {"items": items, "next_cursor": following}
