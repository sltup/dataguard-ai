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


def replacement(spec,rule_id,rules):
    old=rules.get(rule_id)
    if not old or not old.get("report_date") or old["report_date"]!=spec["report_date"]:
        raise ValueError("Выберите действующее правило на ту же дату и витрину.")
    if any(old.get(k)!=spec.get(k) for k in ("day_column","kind","field","second")):
        raise ValueError("Для замены сохраните показатель и поле отчётной даты.")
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
        affected.append(dict(id=i,day=day,revision=fingerprint(previous)))
    return sorted(affected,key=lambda x:x["id"])


def for_slice(spec,day):
    item={k:v for k,v in spec.items() if k not in ("plan","replaces")}
    if item["day"]:
        item["scope"]=item["scope"].replace(item["report_date"],day,2)
        item["day"]=day
    item["report_date"]=day
    return item


def edition(db,connection,i,spec):
    now=datetime.now(timezone.utc).isoformat()
    db.execute("""UPDATE rule_editions SET superseded_at=? WHERE connection_id=? AND rule_id=?
                  AND superseded_at IS NULL""",(now,connection,i))
    db.execute("""INSERT INTO rule_editions(connection_id,rule_id,recorded_at,revision,report_date,
        valid_from,valid_to,candidate,op,threshold,standard) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (connection,i,now,fingerprint(spec),spec.get("report_date") or spec.get("day"),spec.get("valid_from"),
         spec.get("valid_to"),spec.get("evidence",{}).get("id"),spec.get("op"),spec.get("limit"),spec.get("standard")))
