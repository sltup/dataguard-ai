"""Local screening of prepared product reports in an owner's read-only sandbox."""

import re
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from .agent_memory import project_name
from .excel_source import open_sandbox, quoted

PRODUCT_SCOPES = {
    "payment_days": "Предъявление платежей",
    "mpl_universal": "МПЛ · универсальная лицензия",
    "mpl_mfo": "МПЛ · МФО",
}
SQL = Path(__file__).resolve().parents[1] / "warehouse" / "controls"
PAYMENT_URL = "https://www.cbr.ru/explan/Psystem/"
MPL_URL = "https://www.cbr.ru/rbr/dir_decisions/rsd_2026-07-24_35_01/"
PAYMENTS = {
    "org": ("организация",), "doc": ("документ", "document_id"),
    "kind": ("вид документа",), "issued": ("дата составления",),
    "attempt": ("попытка", "attempt_id"), "submitted": ("дата предъявления",),
}
BUCKETS = {
    "org": ("организация",), "segment": ("сегмент",), "scope": ("периметр",),
    "report_date": ("date", "отчетная дата"), "complete": ("срез полный",),
    "closed": ("квартал закрыт",), "total": ("общий объем",),
    "part1": ("объем группы 1",), "part2": ("объем группы 2",),
    "long_part": ("объем свыше 5 лет",),
}
SEGMENTS = {
    "card": "С лимитом", "cash": "Иные потребительские", "car": "Целевые автокредиты",
    "other_car": "Нецелевые автокредиты", "ddu": "ДДУ", "housing": "Жилищная ипотека",
    "house": "ИЖС", "other_mortgage": "Иная ипотека",
}


def projection(columns, roles):
    fields, errors = [], []
    for role, aliases in roles.items():
        matches = [c for c in columns
                   if re.sub(r"_\d+$", "", c.casefold().replace("ё", "е")) in (role, *aliases)]
        if not matches and role == "long_part":
            fields.append("NULL::VARCHAR AS long_part")
        elif len(matches) != 1:
            errors.append(f"{role} ({aliases[-1]})")
        else:
            fields.append(f"nullif(trim(cast({quoted(matches[0])} as varchar)), '') as {role}")
    return ", ".join(fields), errors


def iso_date(field):
    # Reject ambiguous local dates and non-midnight instants.
    return (f"case when regexp_full_match({field}, '[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}( 00:00:00)?') "
            f"then try_cast({field} as date) end")


def payment_checks(db, raw, day):
    query = (SQL / "payment_days.sql").read_text(encoding="utf-8")
    # Keep one row per attempt, including unassignable dates. Never send the full ledger to Python.
    rows = db.execute(f"""
        with raw as ({raw}), normalized as (
            select org, doc, attempt, {iso_date('issued')} as issued, {iso_date('submitted')} as submitted,
                case lower(replace(kind,'ё','е'))
                    when 'платежное поручение' then 'payment'
                    when 'инкассовое поручение' then 'collection'
                    when 'платежное требование' then 'demand'
                    else lower(kind) end as kind
            from raw
        ), known as (
            select *, count(*) over (partition by org, doc, attempt) as attempts
            from normalized where submitted <= cast(? as date) or submitted is null
        ), payment_orders as (
            select distinct org, doc, kind, issued from known
        ), presentations as (
            select org, doc, attempt, case when attempts = 1 then submitted end as submitted
            from known where submitted = cast(? as date) or submitted is null
        ), checked as ({query})
        select status, org, doc, attempt, elapsed_days, count(*) over (partition by status)
        from checked
        qualify row_number() over (partition by status order by elapsed_days desc, org, doc, attempt) <= 10
        order by status, elapsed_days desc, org, doc, attempt
    """, [day, day]).fetchall()
    groups = {}
    labels = {
        "review": ("review", "Позже 10 дней", "Сверь дату предъявления и результат приёма в банке."),
        "data_quality": ("data_quality", "Проблема данных", "Сверь даты, ключи попыток и версии реквизитов."),
        "unknown_scope": ("review", "Вид документа не определён", "Уточни вид документа и применимость 762-П."),
        "within": ("within", "В пределах 10 дней", "Проверен только срок предъявления."),
    }
    for status, org, doc, attempt, days, count in rows:
        signal, title, action = labels[status]
        fact = groups.setdefault(status, dict(
            signal=signal, control_status=status, count=count, title=title,
            document="762-П", clause="пп. 5.4, 7.7, 9.5", url=PAYMENT_URL,
            summary=f"Попыток — {count}.", next_step=action, records=[]))
        if status != "within":
            fact["records"].append({"Организация": (org or "")[:120],
                                    "Документ": (doc or "")[:120], "Попытка": (attempt or "")[:80],
                                    "Дней": days})
    return [groups[key] for key in labels if key in groups], None


def volume(name):
    return (f"case when regexp_full_match({name}, '[0-9]+([.,][0-9]{{1,4}})?') "
            f"then try_cast(replace({name}, ',', '.') as decimal(26,4)) end as {name}")


def flag(name):
    return (f"case when lower({name}) in ('1','true','да') then true "
            f"when lower({name}) in ('0','false','нет') then false end")


def mpl_checks(db, raw, day, scope):
    selected = f"with raw as ({raw}) select *, {iso_date('report_date')} as stamp from raw"
    bad_date, orgs, missing, mismatch = db.execute(f"""
        select count(*) filter (where stamp is null), count(distinct org),
               count(*) filter (where org is null),
               count(*) filter (where lower(scope) is distinct from ?)
        from ({selected}) r where stamp is null or stamp = cast(? as date)
    """, [scope, day]).fetchone()
    if bad_date or orgs > 1 or missing or mismatch:
        return [], ("Сверь отчётные даты, организацию и периметр. На дату нужна одна организация "
                    f"и значение scope = {scope}.")
    query = (SQL / "mpl_limits.sql").read_text(encoding="utf-8")
    rows = db.execute(f"""
        with mpl_buckets as (
            select org, lower(segment) as segment, lower(scope) as scope, date '2026-10-01' as quarter_start,
                {flag('complete')} as complete,
                case when stamp < date '2026-12-31' and {flag('closed')} then null
                     else {flag('closed')} end as closed,
                {', '.join(volume(n) for n in ('total','part1','part2','long_part'))}
            from ({selected}) r where stamp = cast(? as date)
        ), checked as ({query})
        select distinct segment, rule,
               case when status <> 'data_quality' then part end,
               case when status <> 'data_quality' then total end, cap, status
        from checked order by segment, rule limit 19
    """, [day]).fetchall()
    # At most 18 checks across eight supported segments. A 19th row cannot be valid.
    if len(rows) > 18 or any(row[-1] == "unknown_scope" for row in rows):
        return [], "Проверь код сегмента и применимость решения для выбранного периметра."
    checks = []
    for segment, rule, part, total, cap, status in rows:
        group = {"first": "ПДН > 50%", "second": "ПДН > 80%", "term": "Срок > 5 лет"}
        if segment in ("ddu", "housing"):
            ratio = "взнос ≤ 20%" if segment == "ddu" else "LTV > 80%"
            group = {"first": "ПДН > 80% или " + ratio, "second": "ПДН > 50% и " + ratio}
        if status == "data_quality":
            signal = "data_quality"
            summary = "Без оценки. Проверь полноту, закрытие квартала, повтор сегмента и объёмы групп."
            if segment in ("card","cash") and scope == "universal":
                summary += " Нужен long_part."
        else:
            provisional = status.startswith("provisional")
            above = status.endswith("above") or status == "above_limit"
            signal = "review" if provisional else "regulatory_threshold" if above else "within"
            pct = format(Decimal(100) * part / total, ".4f").rstrip("0").rstrip(".")
            summary = ("Предварительно. " if provisional else "") + (
                f"Доля ≈ {pct}% при лимите {cap}%. " + ("Выше порога." if above else "В пределах порога."))
        checks.append(dict(signal=signal, segment=segment, control_status=status, title=SEGMENTS[segment]+" · "+group[rule],
                           summary=summary, document="Решение ЦБ от 24.07.2026", clause="п. 1",
                           url=MPL_URL, next_step="Сверь состав группы и объёмы по 6993-У."))
    return checks, None


def check_product(profile, table, scope, day):
    import duckdb

    payment = scope == "payment_days"
    if not ("2026-01-01" if payment else "2026-10-01") <= day <= "2026-12-31":
        return [], "Для платежей доступен 2026 год." if payment else "Это решение относится к IV кварталу 2026 года."
    try:
        with closing(open_sandbox(profile["_sandbox_path"], read_only=True)) as db:
            cols = [row[0] for row in db.execute(f"describe main.{quoted(table)}").fetchall()]
            projection_sql, errors = projection(cols, PAYMENTS if payment else BUCKETS)
            if errors:
                return [], "Нужен ровно один столбец для каждого поля — " + ", ".join(errors) + "."
            raw = f"select {projection_sql} from main.{quoted(table)}"
            if payment:
                checks, hint = payment_checks(db, raw, day)
            else:
                checks, hint = mpl_checks(db, raw, day, scope.removeprefix("mpl_"))
    except (duckdb.Error, OSError):
        return [], "Не удалось прочитать лист или шаблон проверки. Сверь доступность источника."
    if not checks:
        return [], hint or "Нет строк на выбранную дату. Проверь период и полноту загрузки."
    for fact in checks:
        fact.update(kind="regulation", project="Банк России", status={
            "data_quality":"invalid", "regulatory_threshold":"outside"}.get(fact["signal"],fact["signal"]))
    summary = f"{PRODUCT_SCOPES[scope]} · {day}\n"
    if payment:
        summary += "Проверены предъявления за день. Нераспознанные даты учитываются отдельно как ошибки."
    else:
        summary += "Доли за IV квартал 2026 года по состоянию на выбранную дату."
    source = dict(kind="sheet", ref=profile["id"], table=table, project=project_name(profile),
                  title=f'{profile["label"]} · {table}', operation="regulations", scope=scope,
                  report_date=day, summary=summary+" Сверка для разбора, без заключения о соответствии.")
    return [source, *checks], None
