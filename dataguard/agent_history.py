"""Private activity recall. History locates a source, never proves its current values."""

import json
import re
import time

from .agent_memory import project_name

PAST_METRIC = re.compile(r'(?:где я считал[а]?|where did i calculate)\s+(?:«([^«»]+)»|"([^"]+)"|“([^“”]+)”)', re.I)


def setup_history(workspace):
    with workspace.transaction() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS agent_turns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                created_at INTEGER NOT NULL, project TEXT, project_key TEXT,
                question TEXT NOT NULL, route TEXT NOT NULL, decision TEXT NOT NULL,
                connection_id INTEGER REFERENCES connections(id) ON DELETE SET NULL,
                source_label TEXT, table_name TEXT, operation TEXT
            );
            CREATE INDEX IF NOT EXISTS agent_turns_owner ON agent_turns(owner, id DESC);
            CREATE INDEX IF NOT EXISTS agent_turns_project ON agent_turns(owner, project_key, id DESC);
        """)


def safe_question(question):
    if re.search(r"парол|токен|секрет|password|token|secret|api[ _-]?key|bearer\s|sk-|gh[pousr]_", question, re.I):
        return "[скрыто]"
    if re.match(r"\s*(?:най(?:ди|ти)|find)\b", question, re.I):
        return "Найди «[значение скрыто]»"
    return question


def remember(workspace, owner, query, result):
    if result["status"] != "ready":
        return
    facts = result["evidence"]
    source = facts[0] if facts and result["retrieval"] == "duckdb" else {}
    projects = {f["project"] for f in facts}
    project = next(iter(projects)) if len(projects) == 1 else query.get("project") or None
    question = safe_question(query["question"])
    if result["retrieval"] == "regulations":
        project = None
    if source.get("operation") == "regulations":
        from .regulations import scope_label
        project = source["project"]
        question = f'Проверка · {scope_label(source["scope"])} · {source["report_date"]}'
    with workspace.transaction() as db:
        db.execute("""
            INSERT INTO agent_turns (owner, created_at, project, project_key, question, route,
                                     decision, connection_id, source_label, table_name, operation)
            VALUES (?, ?, ?, ?, ?, ?, ?, (SELECT id FROM connections WHERE id=? AND user_id=?), ?, ?, ?)
        """, (owner, int(time.time()), project, project.casefold() if project else None,
              question, result["retrieval"], result["decision"],
              source.get("ref"), owner, source.get("title"), source.get("table"), source.get("operation")))


def intent(text):
    if PAST_METRIC.fullmatch(text.strip().rstrip("?.")):
        return "metric"
    text = text.strip().casefold().replace("ё", "е").rstrip("?.")
    if text in {"что я спрашивал", "что я спрашивала", "история вопросов", "мои вопросы",
                "what did i ask", "my questions", "question history"}:
        return "questions"
    if text in {"что я считал", "что я считала", "мои расчеты", "история расчетов",
                "what did i calculate", "my calculations", "calculation history"}:
        return "calculations"
    if text in {"мои проекты", "какие проекты я вел", "какие проекты я вела", "какие у меня проекты",
                "my projects", "what are my projects"}:
        return "projects"


def locate_sheet(workspace, owner, query, plan):
    project = (query.get("project") or "").casefold()
    if query.get("connection_id"):
        return query["connection_id"], query["table"]
    if plan.previous:
        with workspace.transaction() as db:
            row = db.execute("""
                SELECT connection_id, table_name FROM agent_turns
                WHERE owner=? AND route='duckdb' AND decision='select' AND (?='' OR project_key=?)
                ORDER BY id DESC LIMIT 1
            """, (owner, project, project)).fetchone()
        return row if row and row[0] else None
    candidates = []
    for profile in workspace.connections(owner):
        if profile["engine"] != "duckdb" or project and project_name(profile).casefold() != project:
            continue
        for sheet in profile["sheets"]:
            if (plan.operation == "sum" and "headers" in sheet
                    and not any(x.casefold() == plan.argument.casefold() for x in sheet["headers"])):
                continue
            candidates.append((profile["id"], sheet["table"]))
            if len(candidates) > 1:
                return None
    return candidates[0] if candidates else None


def recall(workspace, owner, query):
    kind = intent(query["question"])
    project = (query.get("project") or "").casefold()
    with workspace.transaction() as db:
        if kind == "projects":
            names = {project_name(item) for item in workspace.connections(owner)}
            names.update(row[0] for row in db.execute("""
                SELECT DISTINCT project FROM agent_turns WHERE owner=? AND project IS NOT NULL
                    AND route NOT IN ('history', 'sqlite') AND decision='select'
                UNION SELECT DISTINCT json_extract(data, '$.namespace') FROM lineage_events WHERE owner=?
            """, (owner, owner)) if row[0])
            return [{"kind": "history", "ref": name, "project": name, "title": "Проект", "summary": name}
                    for name in sorted(names) if not project or name.casefold() == project][:20]
        metric = PAST_METRIC.fullmatch(query["question"].strip().rstrip("?."))
        needle = (metric[1] or metric[2] or metric[3]).casefold() if metric else ""
        db.create_function("fold", 1, str.casefold)
        rows = db.execute("""
            SELECT id, project, question, created_at, source_label, connection_id, table_name FROM agent_turns
            WHERE owner=? AND (?='' OR project_key=?) AND route!='history'
              AND (?='questions' OR (operation IN ('sum', 'count', 'regulations') AND decision='select'))
              AND (?='' OR (operation='sum' AND instr(fold(question), ?) > 0))
            ORDER BY id DESC LIMIT 8
        """, (owner, project, project, kind, needle, needle)).fetchall()
        facts = [{"kind": "sheet" if connection else "history", "ref": connection or str(key),
                  "table": table, "project": name or "Все проекты",
                  "title": title or "Вопрос", "summary": f"{title} · {text}" if title else text,
                  "created_at": stamp} for key, name, text, stamp, title, connection, table in rows]
        if kind == "calculations":
            jobs = db.execute("""
                SELECT j.id, j.connection_label, j.request, j.status, j.created_at, c.profile
                FROM analysis_jobs j LEFT JOIN connections c ON c.id=j.connection_id AND c.user_id=j.user_id
                WHERE j.user_id=? ORDER BY j.created_at DESC LIMIT 300
            """, (owner,))
            for key, label, raw, status, stamp, profile in jobs:
                name = project_name(json.loads(profile)) if profile else label
                if project and name.casefold() != project:
                    continue
                request = json.loads(raw)
                facts.append({"kind": "job", "ref": key, "project": name, "title": label, "created_at": stamp,
                              "summary": f'{label} · {request.get("table", "")} · {request.get("kind", "monthly-cohort")} · {status}'})
    return sorted(facts, key=lambda fact: fact["created_at"], reverse=True)[:8]
