"""Retain the public checks shipped with each build, separately from client approvals."""
from collections import defaultdict
from datetime import date, datetime, timezone
import json

from . import rule_graph

# Only public graph nodes from the compiler. A workspace graph also has candidate,
# mart and monitor nodes and cannot be used to update or export this catalogue.
_PUBLIC = {"authority","check","clause","document","field","layout","order","product",
           "property","report_date","role","scope","standard"}
_CHECKS = {"formula","mpl","payment","reporting","threshold"}
_COLUMNS = ("id,rule_key,revision,recorded_at,archived_at,reason,successor,definition,links")


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS catalog_versions(
        id INTEGER PRIMARY KEY, rule_key TEXT NOT NULL, revision TEXT NOT NULL,
        recorded_at TEXT, archived_at TEXT, reason TEXT CHECK(reason IN ('revised','absent')),
        successor TEXT, definition TEXT NOT NULL, links TEXT NOT NULL)""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS catalog_active
                  ON catalog_versions(rule_key) WHERE archived_at IS NULL""")
    db.execute("CREATE INDEX IF NOT EXISTS catalog_history ON catalog_versions(rule_key,id)")


def _definitions(data):
    nodes = {n["id"]:n for n in data["nodes"]}
    if len(nodes) != len(data["nodes"]) or any(n["kind"] not in _PUBLIC | _CHECKS for n in nodes.values()):
        raise ValueError("Ожидается полный публичный граф без подключений и пользовательских проверок.")
    linked = defaultdict(list)
    for edge in data["edges"]:
        if set(edge) != {"from","type","to"} or edge["from"] not in nodes or edge["to"] not in nodes:
            raise ValueError("Проверьте связи каталога.")
        for k in ("from","to"):
            linked[edge[k]].append(edge)
    definitions = {}
    for key, node in nodes.items():
        if node["kind"] not in _CHECKS:
            continue
        spec = {k:v for k,v in node.items() if k not in ("id","revision")}
        prop = nodes.get("property:" + spec["property_id"])
        spec["property"] = prop
        if (not prop or rule_graph.fingerprint(spec) != node["revision"]
                or key != ":".join(spec[k] for k in ("authority","scope","code"))
                or not any(e["type"]=="tested_by" and e["from"]==prop["id"] for e in linked[key])):
            raise ValueError("Определение не совпадает с версией проверки.")
        spec["revision"] = node["revision"]
        links = sorted(linked[key],key=lambda e:(e["from"],e["type"],e["to"]))
        definitions[key] = (spec,links)
    if not definitions:
        raise ValueError("Нельзя заменить каталог пустым графом.")
    return definitions


def record(db, data, *, legacy=False):
    """Call under the writer lock with the entire compiled graph, never a date-filtered view."""
    incoming = _definitions(data)
    _schema(db)
    live = {k:(i,v) for i,k,v in db.execute(
        "SELECT id,rule_key,revision FROM catalog_versions WHERE archived_at IS NULL")}
    now = datetime.now(timezone.utc).isoformat()
    for key, (row, old) in live.items():
        current = incoming[key][0]["revision"] if key in incoming else None
        if current == old:
            continue
        db.execute("""UPDATE catalog_versions SET archived_at=?,reason=?,successor=?
                      WHERE id=? AND archived_at IS NULL""",
                   (now, "revised" if current else "absent", current, row))
    for key, (spec,links) in incoming.items():
        if key in live and live[key][1] == spec["revision"]:
            continue
        db.execute("""INSERT INTO catalog_versions(rule_key,revision,recorded_at,definition,links)
                      VALUES(?,?,?,?,?)""",
                   (key,spec["revision"],None if legacy else now,
                    json.dumps(spec,ensure_ascii=False),json.dumps(links,ensure_ascii=False)))


def _verified(row):
    _, name, revision, _, _, _, _, definition, edges = row
    try:
        spec = json.loads(definition)
        links = json.loads(edges)
        if (spec.pop("revision") != revision or rule_graph.fingerprint(spec) != revision
                or name != ":".join(spec[k] for k in ("authority","scope","code"))
                or spec["kind"] not in _CHECKS or not isinstance(links,list) or not links
                or any(set(edge) != {"from","type","to"} or name not in (edge["from"],edge["to"])
                       or any(not isinstance(x,str) or x.startswith(("mart:","candidate:","monitor:"))
                              for x in edge.values()) for edge in links)):
            raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError, AttributeError):
        raise ValueError("Не удалось подтвердить архивную версию проверки.") from None
    return spec, links


def previous(db, source):
    """Import earlier public versions into the temporary file before atomic replacement."""
    import sqlite3
    from contextlib import closing
    if not source.exists():
        return
    if source.is_symlink() or not source.is_file():
        raise ValueError("Проверьте путь к локальному графу.")
    _schema(db)
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as old:
        old.execute("PRAGMA trusted_schema=OFF")
        old.execute("BEGIN")
        tables = {r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"nodes","edges"} <= tables or tables - {"nodes","edges","catalog_versions"}:
            raise ValueError("Неизвестный формат имеющегося графа. Существующий файл сохранён.")
        if "catalog_versions" in tables:
            active = {}
            for row in old.execute(f"SELECT {_COLUMNS} FROM catalog_versions ORDER BY id"):
                _verified(row)
                if row[4] is None:
                    active[row[1]] = row[2]
                db.execute(f"INSERT INTO catalog_versions({_COLUMNS}) VALUES(?,?,?,?,?,?,?,?,?)",row)
            graph = {k:json.loads(p)["revision"] for k,kind,p in old.execute("SELECT id,kind,payload FROM nodes")
                     if kind in _CHECKS}
            if not active or graph != active:
                raise ValueError("Версии графа и архива не совпадают. Существующий файл сохранён.")
        else:
            # The original export did not track when a version was first installed.
            nodes = [json.loads(r[0]) for r in old.execute("SELECT payload FROM nodes")]
            links = [dict(zip(("from","type","to"),r)) for r in old.execute("SELECT origin,relation,target FROM edges")]
            record(db, dict(nodes=nodes,edges=links), legacy=True)


def history(db, key=None, day=None, before=None):
    """Archived public definitions only. A build difference never constitutes legal repeal."""
    if day is not None:
        try:
            if date.fromisoformat(day).isoformat() != day:
                raise ValueError
        except ValueError:
            raise ValueError("Проверьте дату отчёта.") from None
    if (key is not None and not 0 < len(key) <= 280) or (before is not None and not 0 < before < 2**63):
        raise ValueError("Проверьте идентификатор проверки и страницу архива.")
    items = []
    for row in db.execute(f"""SELECT {_COLUMNS} FROM catalog_versions WHERE archived_at IS NOT NULL
            AND (? IS NULL OR rule_key=?) AND (? IS NULL OR id<?) ORDER BY id DESC""", (key,key,before,before)):
        i, name, revision, start, end, why, successor, _, _ = row
        spec, links = _verified(row)
        if day and (not spec["valid_from"] <= day < spec["valid_to"]
                    or spec.get("report_dates") and day not in spec["report_dates"]):
            continue
        fields = ("authority","title","scope","code","product","property_id","valid_from","valid_to","report_dates",
                  "document","clause","url","fields","mapping","expression","method","bound","standard","basis")
        result = {k:spec[k] for k in fields if k in spec}
        checks = [e["to"].removeprefix("check:") for e in links if e["type"]=="checked_by"]
        items.append(dict(result, id=i, key=name, revision=revision, reason=why, successor=successor,
                          recorded_at=start, archived_at=end, checks=checks, statement=spec["property"]["statement"]))
        if len(items) == 51:
            break
    return {"items":items[:50],"before":items[49]["id"] if len(items)>50 else None}
