"""A closed review format for executable, admin-approved public conditions.

Only the analyst's connected workbook supplies observations. Public text, links and
administrator notes are evidence, never SQL. All comparison values are decimals.
"""
from datetime import date
from decimal import Decimal
import operator
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import product_controls
from .excel_source import quoted
from .rule_graph import fingerprint

PREFIX = "publication:"
UNITS = {"pct": "%", "days": "дней", "count": "ед.", "rub": "руб.", "ratio": "доли"}
OPS = {"≥": operator.ge, "≤": operator.le, ">": operator.gt, "<": operator.lt, "=": operator.eq}
DIMENSIONS = ("entity_id", "date", "scope", "unit")
NUMBER = r"-?(?:0|[1-9][0-9]{0,15})(?:\.[0-9]{1,10})?"
FIELD = r"[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё0-9_.]{0,62}"
SCOPE = r"[a-z][a-z0-9_]{0,47}"
ENGINE = "public-comparison-1"


class Condition(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    title: str = Field(min_length=3, max_length=160)
    scope: str = Field(pattern="^" + SCOPE + "$")
    field: str = Field(pattern="^" + FIELD + "$")
    unit: Literal["pct", "days", "count", "rub", "ratio"]
    op: Literal["≥", "≤", ">", "<", "="]
    value: str = Field(pattern="^" + NUMBER + "$")
    valid_from: str = Field(min_length=10, max_length=10)
    valid_to: str = Field(min_length=10, max_length=10)
    review: str = Field(min_length=5, max_length=600)

    @model_validator(mode="after")
    def consistent(self):
        if (self.field.casefold() in DIMENSIONS or self.field.endswith(".") or ".." in self.field
                or any(not s.isprintable() for s in (self.title, self.review))):
            raise ValueError("Проверьте показатель, название и область применения.")
        if (self.valid_from >= self.valid_to
                or any(date.fromisoformat(d).isoformat() != d for d in (self.valid_from, self.valid_to))):
            raise ValueError("Укажите начало и исключённую верхнюю границу периода.")
        if self.unit in ("count", "days") and Decimal(self.value) % 1:
            raise ValueError("Количество и срок требуют целого порога.")
        return self

    def series(self, authority):
        direction = "min" if self.op in ("≥", ">") else "max" if self.op in ("≤", "<") else "equal"
        return PREFIX + fingerprint([authority, self.scope, self.field.casefold(), self.unit, direction])

    def expression(self):
        return f"{self.field} {self.op} {self.value} {UNITS[self.unit]}"


def policy(source, condition):
    rule = Condition.model_validate(condition)
    public = {k: source[k] for k in ("authority", "document", "clause", "url", "digest", "version")}
    body = dict(source=public, condition=rule.model_dump(), series=rule.series(public["authority"]))
    return dict(body, revision=fingerprint(body))


def card(item):
    source, data = item["source"], item["condition"]
    rule = Condition.model_validate(data)
    if policy(source, data) != item:
        raise ValueError("Редакция правила не совпадает с утверждённой.")
    return dict(key=item["series"] + ":" + item["revision"], kind="publication", authority=source["authority"],
                title=rule.title, group="Утверждено · " + rule.scope, scope="public_" + rule.scope,
                fields=[*DIMENSIONS, rule.field], expression=rule.expression(), review=rule.review,
                valid_from=rule.valid_from, valid_to=rule.valid_to, document=source["document"],
                clause=source["clause"], url=source["url"], revision=item["revision"], organizations=[],
                unit=rule.unit, perimeter=rule.scope)


def plan(item, day):
    public = card(item)
    if date.fromisoformat(day).isoformat() != day or not public["valid_from"] <= day < public["valid_to"]:
        raise ValueError("Отчётная дата вне утверждённого периода.")
    source = item["source"]
    summary = public["title"] + " · " + public["expression"]
    limits = [public["review"], f"Один объект на дату. scope = {public['perimeter']}, unit = {public['unit']}."]
    if public["authority"] == "basel":
        limits.append("Ориентир Basel. Национальная применимость проверяется отдельно.")
    method = dict(key=public["key"], authority=public["authority"], scope=public["scope"], summary=summary,
                  revision=item["revision"], engine_revision=ENGINE, fields=public["fields"],
                  valid_from=public["valid_from"], valid_to=public["valid_to"], limits=limits,
                  formulas={"Условие": public["expression"]},
                  source=dict(url=public["url"], digest=source["digest"], version=source["version"],
                              locator=source["document"] + " · " + source["clause"]))
    return dict(engine="finance", form="regulatory", link=item["series"], public_policy=item, method=method,
                day=day, day_column="date", organization=None, standard=None, report_date=day,
                valid_from=public["valid_from"], valid_to=public["valid_to"], boundary_ok=True,
                summary=summary, scope=public["perimeter"] + " · " + day)


def current(spec):
    expected = plan(spec["public_policy"], spec["day"])
    return all(k in spec and spec[k] == v for k, v in expected.items())


def run(db, table, columns, item, day):
    from .regulatory_monitor import unavailable
    rule = Condition.model_validate(item["condition"])
    required = {k.casefold() for k in (*DIMENSIONS, rule.field)}
    actual = [c.casefold() for c in columns]
    if (any(actual.count(k) != 1 for k in required)
            or any(c not in required and re.sub(r"_\d+$", "", c) in required for c in actual)):
        return unavailable("Проверьте названия и уникальность колонок утверждённого условия.")
    name = next(c for c in columns if c.casefold() == rule.field.casefold())
    stamp = product_controls.iso_date('trim(cast("date" as varchar))')
    rows = db.execute(f"""SELECT entity_id, scope, unit, CAST({quoted(name)} AS VARCHAR), {stamp}
                          FROM {quoted(table)} WHERE {stamp}=CAST(? AS DATE) OR {stamp} IS NULL LIMIT 2""",
                      [day]).fetchall()
    if len(rows) != 1 or str(rows[0][4]) != day:
        return unavailable("Нужна единственная строка на дату и корректные даты во всём источнике.")
    entity, scope, unit, value, _ = rows[0]
    if entity is None or not str(entity).strip() or scope != rule.scope or unit != rule.unit:
        return unavailable("Проверьте объект, периметр и единицу измерения.")
    if value is None or not re.fullmatch(NUMBER, value.strip()):
        return unavailable("Нужно число с точкой без разделителей тысяч.")
    number = Decimal(value.strip())
    if rule.unit in ("days", "count") and (number < 0 or number % 1):
        return unavailable("Количество или срок должны быть целыми и неотрицательными.")
    passed = OPS[rule.op](number, Decimal(rule.value))
    status = "pass" if passed else "breach"
    signal = {"basel": "basel_advisory", "cbr": "cbr_threshold", "minfin": "regulatory_quality"}[item["source"]["authority"]]
    message = "Условие выполнено." if passed else "Отклонение от утверждённого условия."
    return dict(status=status, signals=[] if passed else [signal], incomplete=False,
                baseline=fingerprint([str(entity), scope, unit, name]), detail=message,
                checks=[dict(formula=rule.expression(), status=status, summary=message)])
