"""An operator can inspect vetted built-in definitions, without client mappings or agent history."""

from collections import defaultdict
from functools import lru_cache

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from . import casebook, catalog_archive, rule_graph

VIEW = ("title", "kind", "property_id", "authority", "product", "scope", "scope_label", "standard",
        "period_kind", "valid_from", "valid_to", "report_dates", "edition", "code", "revision",
        "document", "clause", "url", "order", "order_url", "extra_urls", "fields", "mapping", "method",
        "basis", "expression", "bound", "operation", "review", "signals", "label", "codes")
OUTPUT_OPERATIONS = {"sum", "difference", "positive"}


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    key: str = Field(min_length=1, max_length=280)
    number: str = Field(pattern=r"^[0-9.]{1,14}$")
    revision: str = Field(pattern=r"^[0-9a-f]{64}$", repr=False)


@lru_cache(maxsize=1)
def _book():
    # Versioned with the source code. Never cache requests, staff identity or customer tickets.
    return casebook.explorer()


def _dependencies(rules):
    """Only explicit results of arithmetic recipes can feed downstream expressions."""
    outputs = defaultdict(list)
    def context(rule):
        return rule["authority"], rule["scope"], rule.get("standard")
    for key, rule in rules.items():
        if rule["kind"] == "formula" and rule.get("operation") in OUTPUT_OPERATIONS:
            outputs[context(rule),rule["fields"][0]].append(key)
    for key, rule in rules.items():
        if rule["kind"] != "formula":
            continue
        consumed = rule["fields"][1:] if rule["operation"] in OUTPUT_OPERATIONS else rule["fields"]
        for field in consumed:
            for prev in outputs.get((context(rule),field), ()):
                other = rules[prev]
                if prev == key or prev in rule["before"]:
                    continue
                if max(rule["valid_from"],other["valid_from"]) >= min(rule["valid_to"],other["valid_to"]):
                    continue
                if rule.get("report_dates") and other.get("report_dates"):
                    if set(rule["report_dates"]).isdisjoint(other["report_dates"]):
                        continue
                rule["before"].append(prev)
                other["after"].append(key)


def atlas(day=None):
    graph = rule_graph.graph(day=day)
    book = _book()
    eligible = {n["id"] for n in graph["nodes"] if n.get("property_id")}
    checks = defaultdict(list)
    for edge in graph["edges"]:
        if edge["type"] == "checked_by":
            checks[edge["from"]].append(edge["to"].removeprefix("check:"))
    rules, properties = {}, {}
    for key, spec in book["rules"].items():
        if key not in eligible:
            continue
        pid = spec["property_id"]
        properties[pid] = book["properties"][pid]
        view = {k:spec[k] for k in VIEW if k in spec}
        examples = [{k:sample[k] for k in ("number","day","unit")} for sample in spec["examples"]]
        rules[key] = dict(view, checks=checks[key], before=[], after=[], examples=examples)
    _dependencies(rules)
    return dict(day=day, properties=properties, rules=rules)


def probe(key, number):
    rule = _book()["rules"][key]
    case = next((e for e in rule["examples"] if e["number"] == number), None)
    if not case:
        raise ValueError("Выбери пример для этой проверки.")
    output = dict(synthetic=True, day=case["day"], unit=case["unit"], number=number, expected=case["expected"],
                  story=case["story"], reason=case["reason"], columns=[])
    rows = {"before":{}, "after":{}}
    for field in case["focus"]:
        before = case["normal"][field]
        after = case["after"] if field == case["column"] else before
        logical = field.removeprefix("r") if rule["kind"] == "formula" else field
        rows["before"][logical] = before
        rows["after"][logical] = after
        output["columns"].append(dict(field=field, label=case["labels"][field], before=before, after=after))
    for phase, values in rows.items():
        output[phase] = rule_graph.run(key, case["day"], "table", [values], organization=case["organization"])
    return output


def install(app, state, owner, error, staff):
    with state.transaction() as db:
        db.execute("BEGIN IMMEDIATE")
        catalog_archive.record(db, rule_graph.graph())

    def authorize(request):
        user = owner(request)
        with state.transaction() as db:
            if not staff(db,user):
                raise error(403,"Нужна роль поддержки.")
        return user

    def checked(request, user, result):
        if authorize(request) != user:
            raise error(403,"Доступ изменился.")
        return result

    @app.get("/api/support/atlas")
    def catalog(request: Request, day: str | None = None):
        user = authorize(request)
        return checked(request, user, atlas(day))

    @app.get("/api/support/atlas/archive")
    def previous(request: Request, key: str | None = None, day: str | None = None, before: int | None = None):
        user = authorize(request)
        with state.transaction() as db:
            result = catalog_archive.history(db,key,day,before)
        return checked(request,user,result)

    @app.post("/api/support/atlas/probe")
    def run_case(request: Request, body: Case):
        user = authorize(request)
        definition = rule_graph.catalog().get(body.key)
        if not definition:
            raise error(400,"Нет такого варианта проверки.")
        if definition["revision"] != body.revision:
            raise error(409,"Настройки проверки изменились. Обнови каталог.")
        return checked(request, user, probe(body.key, body.number))
