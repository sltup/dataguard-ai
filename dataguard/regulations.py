"""Deterministic screening of reported ratios in percentage points, independent of any LLM."""

import re
from statistics import median
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext

from .agent_memory import project_name
from .excel_source import open_sandbox, quoted
from . import cbr, cbr_notes
from .reporting_guides import CBR_GUIDES, normalize_numbers, references, relation_request, simple_request
from .regulatory_index import DOCUMENTS, search_pages
from .basel import REFERENCE, search_basel
from .basel_updates import update_facts
from .product_controls import PRODUCT_SCOPES, check_product

START = date(2026, 1, 1)
SNAPSHOT = date(2026, 12, 18)
SCOPES = {
    **PRODUCT_SCOPES,
    "basic": "Базовая лицензия",
    "universal": "Универсальная лицензия",
    "systemic": "СЗКО вне группы",
    "group": "Группа с банком во главе",
    "settlement_group": "Группа с головной РНКО · три специальных порога",
    "systemic_group": "Группа с головной СЗКО",
    "basel": "Ориентиры Basel",
}


def scope_label(scope):
    return SCOPES[scope] if scope == "basel" else "ЦБ РФ · " + SCOPES[scope]


@dataclass(frozen=True)
class Rule:
    code: str
    title: str
    bound: str
    source: str
    clause: str
    page: int

    def card(self):
        doc = DOCUMENTS[self.source]
        return dict(kind="regulation", code=self.code, title=self.code + " · " + self.title,
                    framework="basel" if self.source == "basel" else "cbr",
                    project="Ориентир Basel" if self.source == "basel" else "Банк России",
                    document=doc.title, clause=self.clause, page=self.page, url=doc.url + f"#page={self.page}",
                    snapshot=SNAPSHOT.isoformat(), operator=self.bound[0], limit_pct=self.bound[1:])


UNIVERSAL = (
    Rule("Н1.0", "Достаточность капитала", "≥8", "cbr", "2.2", 12),
    Rule("Н1.1", "Базовый капитал", "≥4.5", "cbr", "2.2", 12),
    Rule("Н1.2", "Основной капитал", "≥6", "cbr", "2.2", 12),
    Rule("Н1.4", "Финансовый рычаг", "≥3", "cbr", "2.2", 12),
    Rule("Н2", "Мгновенная ликвидность", "≥15", "cbr", "4.2", 42),
    Rule("Н3", "Текущая ликвидность", "≥50", "cbr", "4.3", 43),
    Rule("Н4", "Долгосрочная ликвидность", "≤120", "cbr", "4.5", 44),
    Rule("Н6", "Риск на заёмщика или группу", "≤25", "cbr", "5.10", 49),
    Rule("Н7", "Крупные кредитные риски", "≤800", "cbr", "6.3", 50),
    Rule("Н25", "Риск на связанных с банком лиц", "≤20", "cbr", "7.4", 50),
    Rule("Н12", "Вложения в доли и акции", "≤25", "cbr", "8.3", 51),
)
BASIC = (
    Rule("Н1.0", "Достаточность капитала", "≥8", "basic", "2.2", 24),
    Rule("Н1.2", "Основной капитал", "≥6", "basic", "2.2", 24),
    Rule("Н3", "Текущая ликвидность", "≥50", "basic", "3.1", 39),
    Rule("Н6", "Риск на заёмщика или группу", "≤20", "basic", "3.2", 40),
    Rule("Н25", "Риск на связанных с банком лиц", "≤20", "basic", "3.3", 40),
)
GROUP = (
    Rule("Н20.0", "Достаточность капитала группы", "≥8", "group", "3.8", 47),
    Rule("Н20.1", "Базовый капитал группы", "≥4.5", "group", "3.8", 47),
    Rule("Н20.2", "Основной капитал группы", "≥6", "group", "3.8", 47),
    Rule("Н20.4", "Финансовый рычаг группы", "≥3", "group", "3.11", 48),
    Rule("Н21", "Риск на заёмщика или группу", "≤25", "group", "3.12.1", 48),
    Rule("Н22", "Крупные кредитные риски", "≤800", "group", "3.13", 49),
)
SINGLE_LIQUIDITY = (
    Rule("Н27", "Краткосрочная ликвидность", "≥100", "nkl", "1.5", 10),
    Rule("Н29", "Чистое стабильное фондирование", "≥100", "nsfr", "1.5", 50),
)
SETTLEMENT_GROUP = (
    Rule("Н20.0", "Достаточность капитала группы", "≥12", "group", "3.8", 47),
    Rule("Н21", "Риск на заёмщика или группу", "≤10", "group", "3.12.1", 48),
    Rule("Н22", "Крупные кредитные риски", "≤0", "group", "3.13", 49),
)
GROUP_LIQUIDITY = (
    Rule("Н26", "Краткосрочная ликвидность группы", "≥100", "nkl", "1.5", 10),
    Rule("Н28", "Чистое стабильное фондирование группы", "≥100", "nsfr", "1.5", 50),
)
BASEL = (
    Rule("CET1", "Базовый капитал к RWA", "≥4.5", "basel", "RBC20.1", 139),
    Rule("TIER1", "Капитал первого уровня к RWA", "≥6", "basel", "RBC20.1", 139),
    Rule("TOTAL_CAPITAL", "Совокупный капитал к RWA", "≥8", "basel", "RBC20.1", 139),
    Rule("LEVERAGE", "Финансовый рычаг", "≥3", "basel", "LEV20.7", 789),
    Rule("LCR", "Покрытие ликвидности вне стресса", "≥100", "basel", "LCR20.5", 823),
    Rule("NSFR", "Чистое стабильное фондирование", "≥100", "basel", "NSF20.2", 912),
    Rule("LEX", "Обычные экспозиции к Tier 1", "≤25", "basel", "LEX20.1", 943),
    Rule("LEX_GSIB", "Только G-SIB к другой G-SIB", "≤15", "basel", "LEX20.1", 943),
)
RULES = {"basic": BASIC, "universal": UNIVERSAL, "group": GROUP, "systemic": UNIVERSAL + SINGLE_LIQUIDITY,
         "systemic_group": GROUP + GROUP_LIQUIDITY, "settlement_group":SETTLEMENT_GROUP, "basel": BASEL}
PRIORITY = {"outside": 0, "suspect": 1, "review": 1, "invalid": 2, "within": 3, "missing": 4}


def canonical(value):
    code = re.sub(r"^[HN](?=\d)", "Н", value.strip().upper())
    # Explicit aliases in the CBR 805 DBF. Do not normalize arbitrary _N suffixes.
    return re.sub(r"^Н20_([24])(?=_\d+$|$)", r"Н20.\1", code)


BASEL_TOPICS = (
    (r"стабильн\w* фондирован", "NSF20.2"),
    (r"(?:одн\w+ |связанн\w+ )?контрагент|крупн\w+ (?:экспозиц|риск)", "LEX20.1"),
    (r"финансов\w+ рычаг|леверидж", "LEV20.7"),
    (r"минимальн\w+ требовани\w* к капитал|достаточност\w* капитал", "RBC20.1"),
    (r"высоколиквидн\w+ актив", "LCR30.1"),
    (r"покрыти\w+ ликвидност", "LCR20.5"),
    (r"буфер\w* консерваци", "RBC30.1"),
    (r"состав\w* капитал", "CAP10.1"),
)


def _reader_lookup(question):
    normalized = normalize_numbers(question)
    docs = references(normalized)
    if not docs:
        # Exact editorial questions only. Don't redirect other regulatory topics.
        titles = {title.casefold():key for key, (title,_) in CBR_GUIDES.items()}
        key = titles.get(question.casefold().strip().rstrip("?.!"))
        if not key:
            return None
    else:
        other_act = re.search(r"\b(?:\d+Н|ФСБУ\s*\d+/\d{4}|23-01-12/111739|ЕД-7-3/989)\b", normalized)
        if len(docs) != 1 or other_act:
            return [], "Укажи один номер акта, чтобы не смешать публикации."
        key, = docs
        if re.search(r"\b(?:ДЕЙСТВУЕТ|ДЕЙСТВУЮЩ|АКТУАЛЬН|В СИЛЕ|ОТМЕН[ЕЁ]Н ЛИ)",normalized):
            return [], "По заголовкам нельзя подтвердить действие акта. Проверь редакцию и дату вступления в силу."
        if relation_request(normalized):
            hits = cbr.search(normalized)
            if not hits and cbr_notes.point_filter(normalized) is not None:
                return [], ("Нет точного разбора с этими условиями. Попробуйте один пункт без даты, например "
                            "«Поправки к 590-П п. 3.21». Список разборов неполный.")
            return hits, None if hits else "В заголовках локального каталога совпадений нет. Это не подтверждает отсутствие изменений."
        if key not in CBR_GUIDES or not simple_request(normalized, key):
            return None
    originals = cbr.search(key)
    if len(originals) != 1:
        return [], "Для разбора нужен один исходный документ в локальном каталоге."
    title, summary = CBR_GUIDES[key]
    original, = originals
    return [dict(original, title=f"{key} · {title}", summary=summary, framework="cbr",
                 clause="Разбор DataGuard · " + original["clause"], guide=True, number=key)], None


def lookup_with_hint(question, *, examples=None):
    from .act_search import accepted
    from .discovery import readings
    if any(readings(question)) and not references(question):
        return [], "Номер документа распознан неоднозначно. Сверьте предложенные варианты с оригиналом."
    options = {"examples": examples} if examples is not None else {}
    requested = cbr.page_request(question, **options)
    if requested is not None:
        return requested
    guide = _reader_lookup(question)
    if guide is not None:
        return guide
    from .finance_library import lookup_finance
    finance = lookup_finance(question, **options)
    if finance is not None:
        return finance
    facts = _lookup(question, **options)
    if not facts and not re.search(r"\b(?:[НHN]\d|пункт|подпункт|п\.|ст\.|стр\.|глава|\d+\.\d+)",question,re.I):
        hits=list(accepted(question))
        if len(hits)==1 and question[hits[0].end:hits[0].end+1].isalpha():
            cards=_lookup(hits[0].number, **options)
            if cards:
                return cards, "Номер отделён от соседнего слова. Нашёл документ, точный фрагмент ещё нужно сверить."
    return facts, None if facts else "Проверь код норматива или ключевые слова и наличие локального индекса PDF."


def lookup(question):
    return lookup_with_hint(question)[0]


def _lookup(question, **options):
    domestic = bool(re.search(r"\b(?:ЦБР?|Банк(?:а|ом)? России)\b", question, re.I))
    international = bool(re.search(r"\b(?:BIS|BCBS|Basel|Базел\w*)\b", question, re.I))
    only_cbr = domestic and not international
    if (not only_cbr and re.search(r"\b2027\b",question) and
            (REFERENCE.search(question) or re.search(r"\b(?:Basel|Базел\w*)\b",question,re.I)
             and not re.search(r"\b(?:изменени|изменил|обнов)",question,re.I))):
        from . import basel_edition
        return basel_edition.search(question, **options)
    if re.fullmatch(r"(?:обновления|изменения) ЦБ(?: РФ)?[?]?", question.strip(), re.I):
        return cbr.search(question, **options)
    if re.search(r"\b(?:изменени|изменил|обновил|обновлен|обновлён)", question, re.I) and re.search(r"\b(?:BIS|Basel|Базел\w*)\b", question, re.I):
        return update_facts()
    if not domestic and not re.search(r"\b(?:текст|PDF|original)\b",question,re.I):
        from . import basel_catalogue
        if basel_catalogue.requested(question):
            return basel_catalogue.lookup(question,**options)
    if not only_cbr and REFERENCE.search(question) and re.search(r"\b(?:текст|PDF|BIS)\b", question, re.I):
        return search_basel(question, **options)
    codes = {canonical(x) for x in re.findall(r"\b(?:[НHN]\d+(?:\.\d+)?|[A-Z][A-Z_0-9]*)\b", question, re.I)}
    normalized = normalize_numbers(question)
    documents = set(cbr.CODE.findall(normalized))
    clauses = set(re.findall(r"\b[A-Z]{3}\d+\.\d+\b", question.upper()))
    sources = {"basic": "базов", "cbr": "универсальн"}
    cards = []
    for rule in UNIVERSAL + BASIC + GROUP + SETTLEMENT_GROUP + SINGLE_LIQUIDITY + GROUP_LIQUIDITY + BASEL:
        if only_cbr and rule.source == "basel":
            continue
        if rule.code not in codes and rule.clause not in clauses:
            continue
        if documents and DOCUMENTS[rule.source].title.split()[0] not in documents:
            continue
        if rule.source in sources and "лиценз" in question.casefold() and sources[rule.source] not in question.casefold():
            continue
        label = {"basic": "Базовая лицензия", "cbr": "Универсальная лицензия", "group": "Группа с банком во главе",
                 "basel": SCOPES["basel"], "nkl": "СЗКО", "nsfr": "СЗКО"}[rule.source]
        if rule in SETTLEMENT_GROUP:
            label = SCOPES["settlement_group"]
        cards.append(dict(**rule.card(), summary=f"{label} · {rule.code} {rule.bound}%. Базовый порог без надбавок и исключений."))
    if cards or any(re.fullmatch(r"Н\d+(\.\d+)?", code) for code in codes):
        return cards
    if not only_cbr and REFERENCE.search(question):
        return search_basel(question, **options)
    if len(documents) == 1 and (cbr.search_terms(normalized) or
                                not any(doc.title.split()[0] in documents for doc in DOCUMENTS.values())):
        return cbr.search(question, **options)
    if documents:
        matches = [doc for doc in DOCUMENTS.values() if doc.title.split()[0] in documents]
    elif question.casefold().strip() in {"базель", "basel", "basel framework"}:
        matches = [DOCUMENTS["basel"]]
    elif re.fullmatch(r"bcbs\s*239", question.strip(), re.I):
        matches = [DOCUMENTS["bcbs239"]]
    else:
        if re.search(r"\b(?:BIS|Basel|Базел\w*)\b", question, re.I) and re.search("[а-яё]", question, re.I):
            topics = [ref for pattern, ref in BASEL_TOPICS if re.search(pattern, question, re.I)]
            return search_basel(" ".join(topics), **options) if topics else []
        if international and not domestic:
            return search_basel(question, **options)
        # A miss in the domestic library is not evidence from a different jurisdiction.
        return cbr.search(question, **options) or [item for item in search_pages(question, **options)
                                       if item.get("url","").startswith(("https://www.cbr.ru/", "https://cbr.ru/"))]
    return [dict(kind="publication", project="Архив публикаций", title=doc.title, page=doc.first,
                 clause=f"PDF, с. {doc.first}", url=doc.url + f"#page={doc.first}",
                 summary=f"{doc.title} · страницы {doc.first}–{doc.last}. Проверь редакцию на отчётную дату.")
            for doc in matches]


def number(value):
    text = str(value).strip().replace(",", ".")
    if len(text) > 40 or not re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", text):
        raise ValueError("Invalid percentage")
    return Decimal(text)


def compare(rule, fields):
    card = rule.card()
    candidates = [v for k, v in fields.items() if re.sub(r"_\d+$", "", canonical(k)) == rule.code]
    if not candidates or len(candidates) == 1 and candidates[0] in (None, ""):
        return dict(**card, status="missing", signal="data_quality", summary="Нет оценки · нет значения на дату",
                    next_step="Сверь колонку и срез с источником. Не заменяй пропуск нулём без подтверждения.")
    try:
        if len(candidates) != 1 or not any(canonical(k) == rule.code for k in fields):
            return dict(**card, status="invalid", signal="data_quality", summary="Неоднозначный столбец · возможен дубль.",
                        next_step="Сверь дубли названий и выбери один исходный столбец для показателя.")
        value = number(candidates[0])
    except ValueError:
        return dict(**card, status="invalid", signal="data_quality", summary="Неверный формат · ожидается число в процентах",
                    next_step="Проверь формат числа и разделитель дробной части в исходном отчёте.")
    with localcontext() as context:
        context.prec = 48
        margin = value - Decimal(card["limit_pct"])
        if card["operator"] == "≤":
            margin = -margin
    if not margin:
        margin = Decimal(0)
    status = "within" if margin >= 0 else "outside"
    if rule.code == "LCR" and margin < 0:
        status = "review"
    label = {"outside": "Отклонение", "within": "В пределах порога", "review": "Уточни условия стресса"}[status]
    signal = ("benchmark" if rule.source == "basel" else "regulatory_threshold") if status == "outside" else status
    if status == "outside":
        card["next_step"] = ("Проверь применимость ориентира Basel в своей юрисдикции."
                             if rule.source == "basel" else
                             "Проверь применимость пункта, надбавки и исключения на отчётную дату.")
    elif status == "review":
        card["next_step"] = "Уточни, действовали ли особые условия стресса на отчётную дату."
    return dict(**card, status=status, signal=signal, value_pct=str(value), margin_pp=str(margin),
                summary=f"{label} · факт {value:f}% · порог {rule.bound}% · запас {margin:+f} п.п.")


def historical_warning(rule, current, history):
    if "value_pct" not in current:
        return None
    values = []
    for fields in history:
        prior = compare(rule, fields)
        if "value_pct" in prior:
            values.append(Decimal(prior["value_pct"]))
    if len(values) < 6:
        return None
    value = Decimal(current["value_pct"])
    center = median(values)
    mad = median(abs(v - center) for v in values)
    # A relative floor keeps small rounding changes quiet even if MAD is zero.
    if abs(value - center) <= max(9 * mad, abs(center) / 2, Decimal("0.5")):
        return None
    reason, action = "Резкий сдвиг", "Сверь исходные суммы и полноту загрузки."
    if value == 0:
        reason, action = "Обнуление", "Проверь замену пропусков нулями."
    elif center and (95 <= value / center <= 105 or 95 <= center / value <= 105):
        reason, action = "Масштаб изменился примерно в 100 раз", "Сверь проценты и доли."
    return dict(**rule.card(), status="suspect", next_step=action, signal="data_quality", history_count=len(values),
                value_pct=current["value_pct"], median_pct=str(center), mad_pp=str(mad),
                summary=f"Возможная ошибка данных · {value:f}% при медиане {center:f}% за {len(values)} срезов. {reason}.")


def prioritize(checks, scope):
    for check in checks:
        check["framework"] = "basel" if scope == "basel" else "cbr"
        signal = check["signal"]
        if signal == "data_quality":
            level = "data_quality"
        elif signal == "within":
            level = "info"
        elif scope == "basel":
            level = "advisory"
        elif signal == "regulatory_threshold":
            level = "critical"
        else:
            level = "review"
        check["severity"] = level
    return sorted(checks, key=lambda f: (f["severity"] != "critical", PRIORITY[f["status"]]))


def assess(scope, day, fields, *, history=()):
    if scope not in RULES or not START <= date.fromisoformat(day) <= SNAPSHOT:
        raise ValueError("Unsupported scope or date")
    checks = []
    for rule in RULES[scope]:
        result = compare(rule, fields)
        warning = historical_warning(rule, result, history)
        if not warning or result["status"] != "within":
            if warning:
                result["summary"] += " Подтверди исходные данные."
            checks.append(result)
        if warning:
            checks.append(warning)
    return prioritize(checks, scope)


def check_sheet(profile, table, scope, day):
    import duckdb

    if scope in PRODUCT_SCOPES:
        facts, hint = check_product(profile, table, scope, day)
        if not facts:
            return [], hint
        checks = prioritize(facts[1:], scope)
        critical = sum(f["severity"] == "critical" for f in checks)
        source = facts[0]
        source["framework"] = "cbr"
        source["summary"] = "ЦБ РФ · " + source["summary"]
        if critical:
            source["summary"] += f" Критических отклонений — {critical}."
        return [source, *checks], None
    if not START <= date.fromisoformat(day) <= SNAPSHOT:
        return [], "Набор правил ограничен датами 01.01–18.12.2026."
    try:
        with closing(open_sandbox(profile["_sandbox_path"], read_only=True)) as db:
            cols = [row[0] for row in db.execute("SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema='main' AND table_name=?", [table]).fetchall()]
            dates = [c for c in cols if re.fullmatch(r"(?:date|report_date|отчетная дата|отчётная дата|дата)(?:_\d+)?", c, re.I)]
            if len(dates) != 1:
                return [], "Качество данных · нужен один столбец отчётной даты, например date."
            codes = {rule.code for rule in RULES[scope]}
            metrics = [c for c in cols if re.sub(r"_\d+$", "", canonical(c)) in codes]
            if not metrics:
                return [], "В этой таблице нет показателей выбранного периметра."
            fields = ", ".join(quoted(c) for c in metrics)
            rows = db.execute(f"SELECT {fields} FROM {quoted(table)} WHERE TRY_CAST({quoted(dates[0])} AS DATE)=CAST(? AS DATE) LIMIT 2",
                              [day]).fetchall()
            previous = []
            if len(rows) == 1:
                stamp = quoted(dates[0])
                # Keep at most one observation per strictly earlier business date.
                previous = db.execute(f"""
                    SELECT {fields} FROM {quoted(table)}
                    WHERE TRY_CAST({stamp} AS DATE) < CAST(? AS DATE)
                    QUALIFY count(*) OVER (PARTITION BY TRY_CAST({stamp} AS DATE)) = 1
                    ORDER BY TRY_CAST({stamp} AS DATE) DESC LIMIT 12
                """, [day]).fetchall()
    except duckdb.Error:
        return [], "Не удалось прочитать отчёт."
    if len(rows) != 1:
        if rows:
            return [], f"Качество данных · дубли отчётной даты {day}. Сверь версии отчёта и периметр. Нужна одна строка."
        return [], f"Качество данных · нет строки на выбранную дату {day}. Проверь дату и завершение загрузки."
    checks = assess(scope, day, dict(zip(metrics, rows[0], strict=True)),
                    history=[dict(zip(metrics, row, strict=True)) for row in previous])
    states = [f["status"] for f in checks]
    gaps = states.count("missing") + states.count("invalid")
    outside_label = "Вне ориентира" if scope == "basel" else "Критических отклонений"
    note = ("Сравнение с Basel не устанавливает нарушение требований ЦБ РФ." if scope == "basel" else
            "Сверка готовых коэффициентов без надбавок и исключений. Не заключение о соответствии.")
    summary = (f"{scope_label(scope)} · {day}\n{outside_label} — {states.count('outside')} · уточнить — {states.count('review')} · "
               f"в пределах — {states.count('within')}.\n"
               f"Качество данных · без оценки — {gaps}, подозрительных сдвигов — {states.count('suspect')}.\n{note}")
    source = dict(kind="sheet", ref=profile["id"], table=table, project=project_name(profile),
                  title=f'{profile["label"]} · {table}', operation="regulations", scope=scope,
                  report_date=day, summary=summary, framework="basel" if scope == "basel" else "cbr")
    return [source, *checks], None
