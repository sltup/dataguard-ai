"""Approved, dated monitors over the built-in public rule catalogue.

A rule ID binds the exact authority, population and control. No document text, table
values, operating system paths or caller-provided expressions are executable policy.
"""
from collections import Counter
from datetime import date
import hashlib
import re

from . import basel, basel_edition, basel_monitor, basel_quality, budget_monitor, regulatory_policy
from . import basel_principles, basel_restrictions
from . import finance_controls as finance, product_controls as products
from . import regulations as ratios, reporting_rules, rule_graph
from .excel_source import MAX_ROWS, quoted
from .rule_graph import fingerprint

AUTHORITIES = {"cbr": "ЦБ РФ", "minfin": "Минфин России", "basel": "Ориентиры Basel"}
GROUPS = {**ratios.SCOPES, **basel_monitor.GROUPS, **{k: title for k, (_, title) in finance.FORMS.items()},
          "bis_srp36":basel_quality.TITLE, "bis_bcp40":basel_principles.TITLE, "budget": "Бюджетная классификация",
          "rsbu": "РСБУ", "ifrs_ru": "МСФО · введено в РФ"}
SIGNALS = ("cbr_threshold", "cbr_review", "basel_advisory", "regulatory_quality",
           "report_difference", "report_rounding")
REVISION = "monitor-1"


def _period(card):
    # Keep the original manual agent's period and the domestic source windows unchanged.
    if card and card["authority"] == "basel" and card["kind"] == "threshold":
        return dict(card, valid_to=basel_monitor.END)
    return card


def definitions():
    for key, card in rule_graph.catalog().items():
        if card["authority"] in AUTHORITIES:
            yield key, _period(card)
    yield from budget_monitor.definitions()
    yield from basel_monitor.catalogue()[0].items()
    yield from basel_quality.catalogue().items()
    yield from basel_restrictions.catalogue().items()
    yield from basel_principles.catalogue().items()


def definition(key):
    card = _period(rule_graph.catalog().get(key))
    if card is None and key.startswith(basel_quality.PREFIX):
        card = basel_quality.catalogue().get(key)
    if card is None and key.startswith(basel_restrictions.PREFIX):
        card = basel_restrictions.catalogue().get(key)
    if card is None and key.startswith(basel_principles.PREFIX):
        card = basel_principles.catalogue().get(key)
    if card is None and key.startswith("basel:bis_"):
        card = basel_monitor.catalogue()[0].get(key)
    if card is None:
        card = dict(budget_monitor.definitions()).get(key)
    if not card or card["authority"] not in AUTHORITIES:
        raise ValueError("Выберите доступную проверку и периметр из каталога.")
    return card


def expression(card):
    if card["kind"] == "threshold":
        return f"{card['code']} {card['bound']}%"
    if card["kind"] == "payment":
        return "0 ≤ дата предъявления − дата составления ≤ 10 календарных дней"
    return card.get("expression", card["method"])


def organizations(card):
    if card["kind"] in ("reporting", "formula"):
        return ["budget", "autonomous"] if card["scope"] == "f0503737" else ["commercial"]
    return []


def fields(card):
    if card["kind"] == "threshold":
        return ["entity_id", "date", "unit", card["code"]]
    if card["kind"] == "formula":
        return ["entity_id", "date", *("r"+k for k in card["fields"])]
    if card["kind"] == "reporting":
        return list(reporting_rules.example(card["link"]))
    if card["kind"] == "mpl" and not (card["scope"] == "mpl_universal" and card["code"] in ("cash", "card")):
        return [k for k in card["fields"] if k != "long_part"]
    return card["fields"]


def cards():
    items = []
    for key, card in definitions():
        public = {k: card[k] for k in ("kind","authority","scope","title","document","clause","url",
                                      "valid_from","valid_to","revision","review","report_dates") if k in card}
        if card["authority"]=="basel":
            public["edition_url"]=basel_monitor.dated_source(card,basel_edition.EDITION)[0]
        items.append(dict(public, key=key, group=GROUPS[card["scope"]], expression=expression(card),
                          fields=fields(card), organizations=organizations(card)))
    return items


def method(key, card, day):
    source = dict(url=card["url"], locator=card["document"]+" · "+card["clause"])
    limits = [card["review"]]
    if card["kind"] == "threshold":
        rule = next(r for r in ratios.RULES[card["scope"]] if r.code == card["code"])
        source.update(digest=basel.PINNED if rule.source == "basel" else ratios.DOCUMENTS[rule.source].sha256)
        limits.append("Единица pct. Один отчётный контур на дату. Надбавки и индивидуальные исключения не учтены.")
        if card["authority"] == "basel":
            limits.append("Международный ориентир. Не устанавливает нарушение требования ЦБ РФ.")
    elif card["kind"] == "budget":
        source.update(digest=card["digest"])
    elif card["kind"] == "formula":
        source.update(digest=card["edition"])
    elif card.get("order"):
        limits.append(card["order"])
    if card["authority"]=="basel":
        source["url"],source["digest"]=basel_monitor.dated_source(card,day)
        source["edition"]=basel_edition.EDITION if day>=basel_edition.EDITION else "2026-12-19"
        limits.append("Срок настройки мониторинга не равен сроку действия нормы. Проверьте национальные условия.")
    return dict(key=key, authority=card["authority"], scope=card["scope"],
                summary=card["title"], revision=card["revision"], engine_revision=REVISION,
                source=source, limits=limits, formulas={"Условие": expression(card)}, fields=fields(card),
                valid_from=card["valid_from"], valid_to=card["valid_to"])


def plan(key, day, organization=None):
    card = definition(key)
    if (date.fromisoformat(day).isoformat() != day or not card["valid_from"] <= day < card["valid_to"]
            or card.get("report_dates") and day not in card["report_dates"]):
        raise ValueError("Дата не входит в проверенный период. Сверьте редакцию и дату отчёта.")
    if organization not in (organizations(card) or [None]):
        raise ValueError("Тип организации не соответствует выбранной проверке.")
    if card["kind"] == "formula":
        finance.perimeter(organization, card["scope"], day)
    if card["kind"] == "reporting":
        reporting_rules.select(card["standard"], organization, card["link"], day)
    label = AUTHORITIES[card["authority"]]
    group = GROUPS[card["scope"]]
    if organization:
        group += " · " + finance.ORGS[organization]
    summary = label + " · " + (expression(card) if card["kind"] in ("formula","threshold") else card["title"])
    column = {"payment": "submitted", "mpl": "report_date"}.get(card["kind"], "date")
    return dict(engine="finance", form="regulatory", link=key, day=day, day_column=column,
                organization=organization, standard=card.get("standard"), report_date=day,
                valid_from=card["valid_from"], valid_to=card["valid_to"], boundary_ok=True,
                summary=summary, scope=f"{group} · {day}", method=method(key, card, day))


def current(spec):
    """Check policy before reusing a result, even if the workbook has not changed."""
    try:
        if spec.get("public_policy") or spec["link"].startswith(regulatory_policy.PREFIX):
            return regulatory_policy.current(spec)
        card = definition(spec["link"])
        if spec.get("method") != method(spec["link"], card, spec["day"]):
            return False
        if card["kind"] in ("payment","mpl"):
            name = "payment_days.sql" if card["kind"] == "payment" else "mpl_limits.sql"
            return hashlib.sha256((products.SQL/name).read_bytes()).hexdigest() == card["edition"]
        return True
    except (KeyError, ValueError, StopIteration, OSError):
        return False


def unavailable(detail):
    return dict(status="unknown", incomplete=True, checks=[], signals=[], baseline="", detail=detail)


def _threshold(db, table, columns, card, day):
    lower = {n.lower() for n in columns}
    code = card["code"]
    rule = next(r for r in ratios.RULES[card["scope"]] if r.code == code)
    dates = [c for c in columns if re.fullmatch(r"(?:date|report_date|отч[её]тная дата|дата)(?:_\d+)?", c, re.I)]
    metrics = [c for c in columns if re.sub(r"_\d+$", "", ratios.canonical(c)) == code]
    context = ["entity_id", "unit", *(c for c in ("scope", "version", "perimeter") if c in lower)]
    if (len(dates) != 1 or len(metrics) != 1 or ratios.canonical(metrics[0]) != code
            or not set(context) <= lower or any(re.fullmatch(r"(entity_id|unit|scope|version|perimeter)_\d+", c)
                                                for c in lower)):
        return unavailable("Нужны entity_id, одна отчётная дата, unit = pct и один столбец "+code+".")
    # Reject ambiguous local dates and non-midnight instants. Count duplicates before selecting history.
    stamp = products.iso_date(f"trim(cast({quoted(dates[0])} as varchar))")
    projection = ", ".join(quoted(c) for c in [metrics[0], *context])
    rows = db.execute(f"""WITH slices AS (SELECT {stamp} AS stamp, {projection} FROM {quoted(table)})
        SELECT *, count(*) over (partition by stamp) AS copies FROM slices
        WHERE stamp <= CAST(? AS DATE) OR stamp IS NULL
        QUALIFY copies=1 OR stamp=CAST(? AS DATE) OR stamp IS NULL
        ORDER BY stamp DESC NULLS FIRST LIMIT 13""", [day, day]).fetchall()
    if not rows or str(rows[0][0]) != day or rows[0][-1] != 1:
        return unavailable("На дату нужна одна строка. Проверьте даты, полноту и дубли.")
    identity = rows[0][2:-1]
    ctx = dict(zip(context, identity, strict=True))
    if (not all(v is not None and str(v).strip() for v in identity)
            or ctx["unit"] != "pct" or ctx.get("scope", card["scope"]) != card["scope"]):
        return unavailable("Проверьте отчётный контур, периметр и единицу pct. Доли не пересчитываются.")
    checked = ratios.compare(rule, {code: rows[0][1]})
    if checked["status"] in ("missing","invalid"):
        return unavailable(checked["summary"]+". "+checked["next_step"])
    history = [{code: row[1]} for row in rows[1:] if row[2:-1] == identity]
    warning = ratios.historical_warning(rule, checked, history)
    signals = []
    if checked["status"] in ("outside","review"):
        signals.append("basel_advisory" if card["authority"] == "basel" else "cbr_threshold")
    if warning:
        signals.append("regulatory_quality")
    detail = {"outside":"Вне порога.", "within":"В пределах порога.",
              "review":"Уточните особые условия стресса."}[checked["status"]]
    if warning:
        detail += " Возможен сдвиг масштаба или значения. " + warning["next_step"]
    return dict(status="breach" if checked["status"] == "outside" else "review" if signals else "pass",
                signals=signals, incomplete=False, baseline=fingerprint([context, list(map(str,identity)),dates,metrics]),
                checks=[dict(formula=expression(card), status=checked["status"], value_pct=checked["value_pct"],
                             margin_pp=checked["margin_pp"])], detail=detail)


def _product(db, table, columns, card, day):
    payment = card["kind"] == "payment"
    projection, errors = products.projection(columns, products.PAYMENTS if payment else products.BUCKETS)
    if errors:
        return unavailable("Проверьте обязательные поля и дубли — " + ", ".join(errors)+".")
    raw = f"SELECT {projection} FROM {quoted(table)}"
    if payment:
        facts, hint = products.payment_checks(db, raw, day)
        identities = db.execute(f"SELECT org, doc, attempt FROM ({raw}) WHERE "
                                f"{products.iso_date('submitted')} = CAST(? AS DATE) ORDER BY ALL LIMIT {MAX_ROWS+1}",
                                [day]).fetchall()
    else:
        scope = card["scope"].removeprefix("mpl_")
        facts, hint = products.mpl_checks(db, raw, day, scope)
        facts = [fact for fact in facts if fact["segment"] == card["code"]]
        identities = db.execute(f"SELECT org, segment, scope FROM ({raw}) WHERE "
                                f"{products.iso_date('report_date')} = CAST(? AS DATE) AND lower(segment)=? LIMIT 2",
                                [day, card["code"]]).fetchall()
    if not facts or not identities or len(identities)>MAX_ROWS:
        return unavailable(hint or "Нет сопоставимых данных выбранного периметра на эту дату.")
    counts = Counter()
    for fact in facts:
        counts[fact["signal"]] += fact.get("count",1)
    bad = bool(counts["data_quality"])
    signals = [name for key, name in (("regulatory_threshold","cbr_threshold"), ("review","cbr_review"))
               if counts[key]]
    checks = [dict(title=f["title"], status=f["control_status"], summary=f["summary"]) for f in facts]
    detail = " ".join(f"{fact['title']} — {fact.get('count',1)}." for fact in facts) if payment else (
        f"Пороговых отклонений {counts['regulatory_threshold']}. На сверку {counts['review']}. "
        f"Ошибок данных {counts['data_quality']}.")
    return dict(status="breach" if counts["regulatory_threshold"] else "unknown" if bad else "review" if signals else "pass",
                signals=signals, incomplete=bad, checks=checks, detail=detail,
                baseline=fingerprint(identities))


def _financial(profile, table, spec, card):
    args = dict(day=spec["day"], organization=spec["organization"], standard=card.get("standard"))
    if card["kind"] == "formula":
        code, *parts = card["fields"]
        args.update(form=card["scope"], selected=(code, card["operation"], parts))
    else:
        args.update(form="reporting", link=card["link"])
    result = finance.run(profile,table,args)
    result["baseline"] = fingerprint([result["baseline"], result.get("binding")])
    result["signals"] = []
    if result.get("rounding"):
        result["signals"].append("report_rounding")
    if result.get("differences",result.get("breaches")):
        result["signals"].append("report_difference")
    return result


def _budget(db, table, columns, card, day):
    names = card["fields"]
    if not set(names) <= columns or any(re.sub(r"_\d+$","",c) in names and c not in names for c in columns):
        return unavailable("Проверьте наличие и уникальность колонок — "+", ".join(names)+".")
    projection = ", ".join(quoted(k) for k in names)
    stamp = products.iso_date('trim(cast("date" as varchar))')
    rows = db.execute(f"SELECT {projection} FROM {quoted(table)} WHERE {stamp}=CAST(? AS DATE) "
                      f"OR {stamp} IS NULL LIMIT {MAX_ROWS+1}", [day]).fetchall()
    if not rows or len(rows) > MAX_ROWS or any(str(row[1]) not in (day,day+" 00:00:00") for row in rows):
        return unavailable("Проверьте отчётную дату и состав выгрузки.")
    return budget_monitor.evaluate(card, (dict(zip(names,row)) for row in rows), day)


def run(profile, table, spec):
    if not current(spec):
        return unavailable("Редакция или методика изменилась. Сравните условия и подтвердите замену.")
    if "public_policy" in spec:
        with finance._sandbox(profile,table) as (db,names):
            result = regulatory_policy.run(db,table,names,spec["public_policy"],spec["day"])
        if "baseline" in spec and result["baseline"] and spec["baseline"] != result["baseline"]:
            return unavailable("Изменились объект или показатель. Повторите проверку исходного среза.")
        return result
    card = definition(spec["link"])
    kind = card["kind"]
    if kind in ("reporting","formula"):
        result = _financial(profile,table,spec,card)
    else:
        with finance._sandbox(profile,table) as (db,names):
            columns = set(names) if kind != "budget" else {n.lower() for n in names}
            calculate = {"threshold": _threshold, "payment": _product, "mpl": _product, "budget": _budget,
                         "basel_math":basel_monitor.run,"basel_quality":basel_monitor.run,
                         "basel_restriction":basel_monitor.run,"basel_principle":basel_monitor.run}[kind]
            result = calculate(db,table,columns,card,spec["day"])
    if "baseline" in spec and result["baseline"] and spec["baseline"] != result["baseline"]:
        return unavailable("Изменились состав объектов, единицы, периметр или версия. Сверьте исходный срез.")
    return result
