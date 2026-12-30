"""A request-scoped LangGraph. Only owned, structured evidence reaches the answer."""

import re
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from .agent_memory import project_name
from .agent_history import intent, locate_sheet, recall, safe_question
from .agent_provider import external_selection, topics
from .agent_tables import read_sheet, sheet_plan
from .language_search import canonical
from .regulations import check_sheet, lookup_with_hint
from .reporting_guides import references
from .investigations import evidence_for, investigation_answer


class AgentState(TypedDict, total=False):
    owner: int
    query: dict
    facts: list[dict]
    examples: list[dict]
    discovery: dict
    revision: int
    retrieval: str
    status: str
    mode: str
    selected: list[int]
    result: dict
    hint: str
    import_id: str


def route(state):
    query = state["query"]
    if query.get("regulation") == "library":
        return "library"
    if query.get("incident_id") is not None:
        return "incident"
    if query.get("connection_id") is not None:
        return "sheet"
    if intent(query["question"]):
        return "history"
    if re.match(r"^(?:сумма по\b|сколько строк\b|число строк\b|най(?:ди|ти)\s+[«“\"]|"
                r"sum of\b|count rows\b|how many rows\b|find\s+[«“\"])", query["question"], re.I):
        return "sheet"
    if sheet_plan(query["question"]):
        return "sheet"
    if not query.get("project"):
        from .discovery import readings
        from .minfin_subjects import requested
        from .basel_catalogue import requested as requests_formula
        question=canonical(query["question"])
        if (requests_formula(question) or references(question) or any(readings(question)) or requested(question)
                or re.search(r"\b(?:basel|bcbs|bank of russia|cbr|minfin)\b",question,re.I)):
            return "library"
    return "projects"


def build_graph(server, error_type):
    workspace = server.state

    def projects(state):
        query = state["query"]
        if server.agent_memory is None:
            raise error_type(503, "Индекс проектов недоступен.")
        result = server.agent_memory.search(state["owner"], query["question"], query.get("project") or None)
        return {"facts": result["evidence"], "status": result["status"], "revision": result.get("revision"),
                "retrieval": result.get("retrieval", "lexical")}

    def incident(state):
        detail = workspace.monitor_incident_details(state["owner"], state["query"]["incident_id"])
        events = {str(event["id"]): event for event in detail["timeline"]}
        facts = []
        for item in evidence_for("monitor", detail):
            event = events[item["id"]]
            facts.append({
                "kind": "monitor_event", "ref": event["id"], "incident_id": detail["id"],
                "project": f'Инцидент №{detail["id"]}', "action": item["action"],
                "title": "Обнаружение" if event["status"] == "opened" else "Проверка восстановления",
                "observed_at": event["observed_at"], "summary": item["text"],
            })
        return {"facts": facts, "retrieval": "sqlite"}

    def history(state):
        return {"facts": recall(workspace, state["owner"], state["query"]), "retrieval": "history"}

    def library(state):
        from . import regulatory_corpus
        from .discovery import discover
        examples = []
        facts, hint = lookup_with_hint(canonical(state["query"]["question"]), examples=examples)
        if examples and not facts:
            hint = "Найдены только примеры. Подтверждения требования нет. Уточни документ и пункт."
        labelled = []
        for item in facts:
            url = item.get("url", "")
            if url.startswith(("https://www.cbr.ru/", "https://cbr.ru/")):
                item = dict(item, framework="cbr")
            elif url.startswith("https://www.bis.org/"):
                item = dict(item, framework="basel")
            labelled.append(item)
        if (facts or examples) and all(fact.get("formula_id") for fact in (*facts,*examples)):
            # A pinned calculation already has source, page and separate examples.
            # Searching unstructured notices here can introduce unrelated guidance.
            return {"facts":labelled,"retrieval":"regulations","hint":hint,"examples":examples}
        review=discover(regulatory_corpus.ROOT,state["query"]["question"],limit=5)
        if not facts and not examples and any(i["authority"]=="minfin" for i in review["items"]):
            hint="Нашёл материалы для сверки. Проверьте редакцию и условия в первоисточнике. Подтверждённого ответа пока нет."
        return {"facts": labelled, "retrieval": "regulations", "hint": hint, "examples": examples,
                "discovery":review}

    def sheet(state):
        query = state["query"]
        plan = sheet_plan(query["question"])
        address = locate_sheet(workspace, state["owner"], query, plan) if plan or query.get("connection_id") else None
        if not address:
            return {"facts": [], "retrieval": "duckdb", "hint": "Выбери один лист Excel или таблицу CSV в поле «Источник»."}
        key, table = address
        profile = workspace.connection(state["owner"], key)
        if (profile["engine"] != "duckdb"
                or table not in {row["table"] for row in profile["sheets"]}
                or query.get("project") and query["project"].casefold() != project_name(profile).casefold()):
            raise error_type(404, "Лист не найден.")
        if query.get("regulation"):
            facts, hint = check_sheet(profile, table, query["regulation"], query["report_date"])
            return {"facts": facts, "retrieval": "duckdb", "hint": hint,
                    "import_id": profile["_sandbox_key"] if facts else None}
        fact = read_sheet(profile, table, plan)
        if not fact:
            return {"facts": [], "retrieval": "duckdb",
                    "hint": "Проверь формат вопроса, название столбца, дату и заполненность суммы и валюты."}
        return {"facts": [fact], "retrieval": "duckdb", "import_id": profile["_sandbox_key"]}

    def compose(state):
        query, facts = state["query"], state["facts"]
        branch = route(state)
        if query.get("regulation") or branch == "library":
            return {"mode": "regulations", "selected": list(range(len(facts)))}
        if branch == "sheet":
            return {"mode": "duckdb", "selected": [0] if facts else []}
        if branch == "history":
            return {"mode": "history", "selected": list(range(len(facts)))}
        if branch == "projects" and query["provider"] in ("external","gemini") and facts:
            question = safe_question(query["question"])
            if not topics(question):
                return {"mode": "index", "selected": list(range(len(facts))),
                        "hint": "Тема не распознана. Поиск выполнен локально."}
            candidates = [{"id": str(i), "kind": fact["kind"], "project": fact["project"],
                           "text": fact["title"] + " · " + fact["summary"]}
                          for i, fact in enumerate(facts[:8])]
            choice = external_selection(question, candidates, provider=query["provider"], model=query.get("model"))
            valid = isinstance(choice, dict) and set(choice) == {"decision", "evidence_ids"}
            ids = choice["evidence_ids"] if valid else []
            if (valid and choice["decision"] == "select" and isinstance(ids, list) and 1 <= len(ids) <= 4
                    and all(isinstance(key, str) and key in {row["id"] for row in candidates} for key in ids)):
                return {"mode": query["provider"], "selected": [int(key) for key in dict.fromkeys(ids)]}
            return {"mode": query["provider"], "selected": [],
                    "hint": "Внешний API недоступен или не подтвердил факты. Попробуй локальный поиск."}
        if branch == "incident" or query["use_model"]:
            candidates = [{"id": str(i), "action": fact.get("action", "inspect_run"),
                           "text": fact["title"] + " · " + fact["summary"]} for i, fact in enumerate(facts)]
            choice = investigation_answer(query["question"], candidates, use_model=query["use_model"])
            if branch == "incident" or choice["mode"] == "ollama":
                return {"mode": choice["mode"], "selected": [int(item["id"]) for item in choice["evidence"]]}
        return {"mode": "index", "selected": list(range(len(facts)))}

    def verify(state):
        status = state.get("status", "ready")
        if state.get("import_id"):
            fact = state["facts"][0]
            profile = workspace.connection(state["owner"], fact["ref"])
            if (profile.get("_sandbox_key") != state["import_id"] or project_name(profile) != fact["project"]
                    or fact["table"] not in {row["table"] for row in profile["sheets"]}):
                raise error_type(404, "Импорт больше недоступен.")
        if state.get("revision") is not None:
            with workspace.transaction() as db:
                current = db.execute("SELECT revision, indexed FROM agent_revisions WHERE owner=?",
                                     (state["owner"],)).fetchone()
            if current != (state["revision"], state["revision"]):
                status = "indexing"
        evidence = []
        if status == "ready":
            for index in state["selected"]:
                fact = state["facts"][index]
                evidence.append({key: value for key, value in fact.items() if key != "action"})
        # The model can select evidence. Only the server renders figures and source references.
        answer = None
        if evidence:
            answer = evidence[0]["summary"]
            if state["mode"] in ("ollama", "external", "gemini") and len(evidence) > 1:
                answer = "\n".join(f'• {fact["title"]} — {fact["summary"]}' for fact in evidence)
        return {"result": {"status": status, "decision": "select" if evidence else "unknown",
                           "mode": state["mode"], "retrieval": state["retrieval"],
                           "answer": answer, "evidence": evidence, "hint": state.get("hint"),
                           **({"discovery": state["discovery"]} if "discovery" in state and status=="ready" else {}),
                           **({"examples": state["examples"]} if state.get("examples") and status=="ready" else {})}}

    graph = StateGraph(AgentState)
    graph.add_conditional_edges(START, route, ["projects", "incident", "sheet", "history", "library"])
    for retrieve in (projects, incident, sheet, history, library):
        graph.add_node(retrieve)
        graph.add_edge(retrieve.__name__, "compose")
    graph.add_node(compose)
    graph.add_node(verify)
    graph.add_edge("compose", "verify")
    graph.add_edge("verify", END)
    return graph.compile()
