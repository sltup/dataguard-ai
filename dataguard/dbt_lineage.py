"""Extract a read-only lineage snapshot from one dbt build or run."""

import math
from collections import deque
from datetime import datetime, timezone
from uuid import UUID


DBT_ENGINES = {"postgres", "greenplum", "impala"}
MAX_ARTIFACT_BYTES = 16 * 1024 * 1024
MAX_NODES = 10_000
MAX_VISIBLE = 80
HISTORY_LIMIT = 12
OUTPUT_TYPES = {"model", "seed", "snapshot"}
RELATION_TYPES = OUTPUT_TYPES | {"source"}
TEST_TYPES = {"test", "unit_test"}
RESULT_STATES = {"success", "pass", "fail", "warn", "error", "skipped", "partial success", "no-op", "runtime error"}
FAILURE_STATES = {"fail", "error", "runtime error"}


def object_value(value):
    if not isinstance(value, dict):
        raise ValueError("Ожидаются JSON-объекты из артефактов dbt.")
    return value


def safe_text(value):
    if isinstance(value, str) and 0 < len(value) <= 512 and value.isprintable():
        return value
    return None


def invocation_of(metadata):
    try:
        return str(UUID(metadata.get("invocation_id")))
    except (AttributeError, TypeError, ValueError) as error:
        raise ValueError("В артефакте dbt отсутствует корректный invocation_id.") from error


def generated_at(metadata):
    value = safe_text(metadata.get("generated_at"))
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            raise ValueError("A timezone is required.")
        return stamp.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError("В run_results.json отсутствует корректное время сборки dbt.") from error


def dependencies(node):
    values = object_value(node.get("depends_on", {})).get("nodes", [])
    if not isinstance(values, list) or len(values) > 512 or any(safe_text(value) is None for value in values):
        raise ValueError("В manifest.json указан некорректный список зависимостей dbt.")
    return list(dict.fromkeys(values))


def graph_nodes(manifest):
    groups = [object_value(manifest.get(field, {})) for field in ("nodes", "sources", "unit_tests")]
    if sum(map(len, groups)) > MAX_NODES:
        raise ValueError("Импорт поддерживает до 10 000 узлов dbt.")
    nodes = {}
    for group in groups:
        for key, raw in group.items():
            if safe_text(key) is None or key in nodes:
                raise ValueError("В manifest.json есть некорректный или повторный идентификатор узла.")
            entry = object_value(raw)
            kind = safe_text(entry.get("resource_type"))
            if kind not in RELATION_TYPES | TEST_TYPES:
                continue
            name = safe_text(entry.get("name")) or key
            node = {"id": key, "name": name, "kind": kind, "parents": dependencies(entry)}
            if kind in RELATION_TYPES:
                config = object_value(entry.get("config", {}))
                node.update(
                    database=safe_text(entry.get("database")), schema=safe_text(entry.get("schema")),
                    identifier=safe_text(entry.get("identifier" if kind == "source" else "alias")),
                    ephemeral=config.get("materialized") == "ephemeral",
                )
            elif kind in TEST_TYPES:
                node.update(attached=safe_text(entry.get("attached_node")), model=safe_text(entry.get("model")))
            nodes[key] = node
    return nodes


def import_artifacts(manifest, run_results, engine):
    manifest, run_results = object_value(manifest), object_value(run_results)
    declared = object_value(manifest.get("metadata"))
    executed = object_value(run_results.get("metadata"))
    invocation = invocation_of(executed)
    if invocation != invocation_of(declared):
        raise ValueError("Загрузи manifest.json и run_results.json из одного запуска dbt.")
    adapter = safe_text(declared.get("adapter_type"))
    if engine not in DBT_ENGINES or adapter != engine:
        raise ValueError("Адаптер dbt не совпадает с движком выбранного подключения.")
    command = safe_text(object_value(run_results.get("args", {})).get("which"))
    if command not in {"build", "run"}:
        raise ValueError("Загрузи результаты dbt build или dbt run.")
    stamp = generated_at(executed)
    nodes = graph_nodes(manifest)
    results = run_results.get("results")
    if not isinstance(results, list) or len(results) > MAX_NODES:
        raise ValueError("В run_results.json ожидается до 10 000 результатов dbt.")
    seen = set()
    for raw in results:
        row = object_value(raw)
        key, status = safe_text(row.get("unique_id")), safe_text(row.get("status"))
        if key is None or key in seen:
            raise ValueError("В run_results.json есть некорректный или повторный идентификатор узла.")
        seen.add(key)
        if key not in nodes:
            continue
        duration, failures = row.get("execution_time"), row.get("failures")
        nodes[key]["result"] = {
            "status": status if status in RESULT_STATES else "unknown",
            "seconds": duration if type(duration) in {int, float} and 0 <= duration <= 1e9 and math.isfinite(duration) else None,
            "failures": failures if type(failures) is int and 0 <= failures < 2 ** 63 else None,
        }
    return {"invocation_id": invocation, "generated_at": stamp, "adapter": adapter, "nodes": nodes}


def public_node(node, depth, engine):
    qualified = [node.get(part) for part in ("database", "schema", "identifier")
                 if engine != "impala" or part != "database"]
    relation = ".".join(part for part in qualified if part) if node.get("identifier") and not node["ephemeral"] else None
    return {"id": node["id"], "name": node["name"], "kind": node["kind"], "depth": depth,
            "relation": relation, "result": node.get("result")}


def matching_outputs(snapshot, profile):
    for node in snapshot["nodes"].values():
        if (node["kind"] in OUTPUT_TYPES and not node["ephemeral"] and node["identifier"]
                and node["schema"] == profile["schema"]
                and (profile["engine"] == "impala" or node["database"] == profile["database"])):
            yield node


def failed(node):
    return node.get("result", {}).get("status") in FAILURE_STATES


def build_incident(root_id, nodes, engine, downstream, test_subjects):
    def finding(key, subject):
        node = nodes[key]
        path = []
        while subject is not None:
            relation = public_node(nodes[subject], 0, engine)
            path.append(relation["relation"] or relation["name"])
            subject = downstream.get(subject)
        return {
            "id": key, "name": node["name"], "kind": node["kind"], "status": node["result"]["status"],
            "failures": node["result"]["failures"], "path": path,
        }

    root = nodes[root_id]
    root_status = root.get("result", {}).get("status")
    if root_status in FAILURE_STATES:
        return {"status": "failed", "findings": [finding(root_id, root_id)]}
    if root_status is None or root_status == "unknown":
        return {"status": "not_run", "findings": []}

    failed_tests = [(key, subject) for key, subject in test_subjects.items() if failed(nodes[key])]
    if root_status == "skipped":
        upstream_failures = [finding(key, key) for key in downstream if failed(nodes[key])]
        potential_blockers = [
            finding(key, subject) for key, subject in failed_tests
            if nodes[key]["kind"] == "unit_test"
            or (subject != root_id and root_id not in nodes[key]["parents"]
                and all(parent in downstream for parent in nodes[key]["parents"]))
        ]
        findings = upstream_failures + potential_blockers
        return {"status": "blocked" if findings else "skipped", "findings": findings[:MAX_VISIBLE]}
    if failed_tests:
        return {
            "status": "quality_failed",
            "findings": [finding(key, subject) for key, subject in failed_tests[:MAX_VISIBLE]],
        }
    return None


def mart_lineage(snapshot, profile, table):
    engine, nodes = profile["engine"], snapshot["nodes"]
    matches = [node for node in matching_outputs(snapshot, profile) if node["identifier"] == table]
    if not matches:
        return None
    if len(matches) > 1:
        return {"status": "ambiguous"}

    root = matches[0]
    distance = {root["id"]: 0}
    downstream = {}
    queue = deque(distance)
    edges = []
    truncated = False
    while queue:
        child = queue.popleft()
        for parent in nodes[child]["parents"]:
            if parent not in nodes or nodes[parent]["kind"] not in RELATION_TYPES:
                continue
            if parent not in distance:
                if len(distance) >= MAX_VISIBLE:
                    truncated = True
                    continue
                distance[parent] = distance[child] + 1
                downstream[parent] = child
                queue.append(parent)
            edges.append([parent, child])

    tests = []
    subjects = {}
    for node in nodes.values():
        if node["kind"] not in TEST_TYPES:
            continue
        attached = node["attached"]
        targets = [attached] if attached else node["parents"]
        eligible = (key for key in targets if key in distance
                    and (node["kind"] != "unit_test" or node["model"] in (None, nodes[key]["name"])))
        subject = min(eligible, key=distance.get, default=None)
        if subject is not None:
            subjects[node["id"]] = subject
            tests.append({
                "id": node["id"], "name": node["name"], "depth": distance[subject], "kind": node["kind"],
                "result": node.get("result"),
            })
    tests.sort(key=lambda test: (test["depth"], test["name"], test["id"]))
    return {
        "status": "available", "invocation_id": snapshot["invocation_id"], "generated_at": snapshot["generated_at"],
        "target": public_node(root, 0, engine),
        "upstream": [public_node(nodes[key], depth, engine) for key, depth in distance.items() if depth],
        "edges": edges, "tests": tests[:MAX_VISIBLE], "truncated": truncated or len(tests) > MAX_VISIBLE,
        "incident": build_incident(root["id"], nodes, engine, downstream, subjects),
    }


def build_history(lineages):
    history = []
    required = {}
    first_issue = None
    incomplete = False
    for report in reversed(lineages):
        if not report or report["status"] != "available":
            continue
        incident = report["incident"]
        result = report["target"]["result"] or {}
        status = incident["status"] if incident else result.get("status", "not_run")
        findings = incident["findings"] if incident else []
        entry = {
            "invocation_id": report["invocation_id"], "generated_at": report["generated_at"],
            "status": status, "finding": findings[0]["name"] if findings else None,
        }
        if findings:
            if first_issue is None:
                first_issue = entry
            required.update((item["id"], "pass" if item["kind"] in TEST_TYPES else "success") for item in findings)
            incomplete |= report["truncated"]
        elif status == "success" and first_issue is not None:
            outcomes = {item["id"]: (item["result"] or {}).get("status")
                        for item in [report["target"], *report["upstream"], *report["tests"]]}
            entry["finding"] = first_issue["finding"]
            if incomplete or report["truncated"] or any(outcomes.get(key) != value for key, value in required.items()):
                entry["status"] = "awaiting_checks"
            else:
                elapsed = datetime.fromisoformat(entry["generated_at"]) - datetime.fromisoformat(first_issue["generated_at"])
                entry.update(status="restored", recovered_from=first_issue["invocation_id"],
                             recovery_seconds=int(elapsed.total_seconds()))
                first_issue = None
                required.clear()
        history.append(entry)
    return list(reversed(history))
