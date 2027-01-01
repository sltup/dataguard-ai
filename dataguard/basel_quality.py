"""Operational evidence of SRP36. Local policy determines scope, cadence and tolerance.

A match only verifies the selected data property. A count or an attestation cannot
establish substantive compliance with qualitative supervisory principles.
"""
from collections import Counter
from dataclasses import dataclass
from datetime import date
from decimal import localcontext
from functools import lru_cache
import json
import re

from . import basel_edition, basel_evidence
from .basel_arithmetic import number, require
from .basel_metrics import flag, nonnegative
from .rule_graph import fingerprint

BASE = "entity_id object_id date perimeter version policy_id applicable complete".split()
PREFIX = "basel:bis_srp36:"
REVISION = "srp36-1"
TITLE = "SRP36 · Качество данных о рисках"
REVIEW = ("Локальная проверка данных по согласованной политике policy_id. Методы и сроки определяет организация. "
          "Одна строка на объект и дату. applicable=1 подтверждает применимость, complete=1 — полноту выгрузки. "
          "Используйте технические коды без персональных данных.")
REGISTRY = {}


@dataclass(frozen=True)
class Control:
    ref: str
    principle: int
    title: str
    test: str
    fields: tuple
    pins: tuple
    validate: object
    example: tuple
    change: tuple


def code(value):
    require(type(value) in (str,int) and re.fullmatch(r"[a-zA-Zа-яА-ЯёЁ0-9][a-zA-Zа-яА-ЯёЁ0-9.+_:/-]{0,119}",str(value)))
    return str(value)


def integer(value):
    v=nonnegative(value)
    require(v==int(v) and v<=10**12)
    return int(v)


def stamp(value):
    iso=str(value)
    result=date.fromisoformat(iso)
    require(iso==result.isoformat())
    return result


def identifiers(raw, *, required=False):
    require(type(raw) is str and 0<len(raw)<=65536 and raw.lstrip().startswith("[") and raw.count("[")==1)
    try:
        items=json.loads(raw)
    except (ValueError,TypeError,RecursionError):
        raise ValueError("Invalid identifier list") from None
    require(type(items) is list and len(items)<=3000 and (items or not required))
    # Do not silently drop duplicates, map case or remove leading zeros.
    require(all(type(s) is str for s in items))
    return [code(s) for s in items]


def population(required,observed, *, exact=False):
    expected=identifiers(required,required=True)
    require(len(set(expected))==len(expected))
    actual=identifiers(observed)
    return (len(actual)==len(set(actual)) and
            (set(expected)==set(actual) if exact else set(expected)<=set(actual)))


def approval(r):
    today=stamp(r["date"])
    board,management=stamp(r["board_on"]),stamp(r["management_on"])
    due=stamp(r["review_due"])
    require(max(board,management)<=today)
    return (max(board,management)<=due and today<=due and flag(r["resources_confirmed"])
            and code(r["approved_version"])==code(r["version"]))


def independent(r):
    completed,documented=flag(r["validated"]),flag(r["documented"])
    return completed and documented and code(r["validator_unit"])!=code(r["producer_unit"])


def incident(r):
    critical=integer(r["critical"])
    raised,plans=integer(r["raised"]),integer(r["with_plan"])
    require(raised<=critical and plans<=critical)
    return raised==critical==plans


def elapsed(r):
    require(r["mode"] in ("normal","stress"))
    normal,stress=integer(r["normal_minutes"]),integer(r["stress_minutes"])
    return integer(r["elapsed_minutes"])<=(stress if r["mode"]=="stress" else normal)


def deadlines(r):
    cutoff,today=stamp(r["due_on"]),stamp(r["date"])
    done=flag(r["closed"])
    if done:
        closed=stamp(r["closed_on"])
        require(closed<=today)
        return closed<=cutoff
    require(r["closed_on"] in ("open",None,""))
    return today<=cutoff


def totals(r):
    source,output=number(r["source_total"]),number(r["result_total"])
    require(re.fullmatch(r"[A-Z]{3}",str(r["currency"])) and r["unit"] in ("ones","thousands","millions","billions"))
    tolerance=nonnegative(r["approved_tolerance"])
    return abs(source-output)<=tolerance and integer(r["source_count"])==integer(r["result_count"])


def delivery(r):
    expected=identifiers(r["required_roles"],required=True)
    allowed=identifiers(r["authorised_roles"],required=True)
    actual=identifiers(r["delivered_roles"])
    require(len(expected)==len(set(expected)) and len(allowed)==len(set(allowed)))
    return set(expected)<=set(actual)<=set(allowed)


def add(name,clause,principle,title,test,fields,example,change,validate,pins=""):
    fields=tuple(fields.split())
    pins=tuple(pins.split())
    if (name in REGISTRY or len(fields)!=len(example) or change[0] not in fields or change[0] in pins or
            not set(pins)<=set(fields) or set(fields)&set(BASE)):
        raise ValueError("Bad evidence definition")
    REGISTRY[name]=Control("SRP36."+str(clause),principle,title,test,fields,pins,validate,example,change)


def cover(name,clause,principle,title,required,observed,items, *, exact=False):
    expr="совпадает с" if exact else "входит в"
    add(name,clause,principle,title,f"{required} {expr} {observed}. Коды в двух массивах JSON, без дублей.",
        required+" "+observed,(items,items),(observed,"[]"),
        lambda r:population(r[required],r[observed],exact=exact),required)


def attestations(row, *fields):
    """Malformed evidence must remain unknown even if another field has already failed."""
    return all([flag(row[k]) for k in fields])


def expert_judgment(r):
    review=attestations(r,"exceptional","rationale_recorded","transparent","review_possible")
    return not flag(r["material_impact"]) and review


def exception_log(r):
    omitted=identifiers(r["omitted_ids"])
    reasons=identifiers(r["explained_ids"])
    significant=identifiers(r["material_ids"])
    require(len(omitted)==len(set(omitted)) and len(significant)==len(set(significant)))
    return (len(reasons)==len(set(reasons)) and set(omitted)<=set(reasons)
            and not set(omitted).intersection(significant))


def authoritative(r):
    references=identifiers(r["published_sources"])
    approved=code(r["approved_source"])
    return references==[approved]


def compare_observations(r):
    from .basel_arithmetic import vector
    expected=vector(r["source_values"])
    actual=vector(r["reported_values"])
    tolerance=nonnegative(r["absolute_tolerance"])
    keys=identifiers(r["matched_ids"],required=True)
    require(len(expected)==len(actual)==len(keys)==len(set(keys)))
    return all(abs(a-b)<=tolerance for a,b in zip(expected,actual,strict=True))


cover("outsourcing",8,1,"Охват переданных подрядчикам процессов контроля",
      "outsourced_processes","covered_processes",'["external.scoring","cloud.archive"]')
add("judgment",15,1,"Документированное применение экспертного суждения",
    "Для разового исключения указаны мотивы, доступна независимая проверка и исключено существенное влияние. "
    "Только для случаев замены недостающих данных экспертным суждением.",
    "exceptional rationale_recorded transparent review_possible material_impact",
    (1,1,1,1,0),("material_impact",1),expert_judgment)
cover("service_levels",19,1,"Соглашения об уровне сервиса для внутренних и внешних процессов",
      "critical_processes","sla_approved",'["external.prices","internal.risk"]')
add("approval",20,1,"Согласование действующей версии правил агрегации",
    "Есть даты согласования советом и руководством, подтверждение ресурсов и актуальная версия.",
    "board_on management_on review_due resources_confirmed approved_version",
    ("2025-11-03","2025-11-04","2027-12-31",1,"v1"),("approved_version","v0"),approval,"review_due")
add("independent",21,1,"Документация и независимая валидация",
    "Методика описана, валидация завершена, коды подразделений различаются. Независимость нужно подтвердить отдельно.",
    "producer_unit validator_unit validated documented",("risk","assurance",1,1),("validated",0),independent)
cover("initiatives",21,1,"Влияние изменений бизнеса и ИТ на агрегацию данных",
      "initiatives","assessed_initiatives",'["new.product","it.migration"]')
cover("limits_notice",23,1,"Раскрытие ограничений агрегации совету директоров",
      "known_limits","disclosed_limits",'["coverage.gap","legacy.manual"]')
cover("continuity",24,2,"Участие критичных процессов в анализе непрерывности",
      "critical_processes","impact_reviewed",'["aggregation","delivery"]')
cover("taxonomy",25,2,"Полнота единой идентификации объектов","expected_codes","mastered_codes",
      '["entity.a","counterparty.b"]',exact=True)
cover("metadata",25,2,"Метаданные для обязательных полей","required_fields","documented_fields",
      '["exposure","currency","as_of"]')
cover("ownership",26,2,"Роли владельцев данных со стороны бизнеса и ИТ",
      "required_roles","assigned_roles",'["business","it"]')
add("reconcile",27,3,"Сверка контрольной суммы и количества записей с источником",
    "Число записей совпадает, расхождение контрольной суммы в пределах утверждённого допуска. Только для связи 1 к 1.",
    "currency unit source_total result_total approved_tolerance source_count result_count",
    ("RUB","ones",250,250,"0.01",5,5),("result_total","249.98"),totals,"currency unit approved_tolerance")
add("authoritative",27,3,"Единый авторитетный источник по виду риска",
    "Код единственного источника в массиве JSON совпадает с согласованным кодом. Цель политики данных банка.",
    "approved_source published_sources",("credit.v1",'["credit.v1"]'),("published_sources",'["credit.v1","shadow"]'),
    authoritative,"approved_source")
cover("end_user_tools",27,3,"Контроль используемых таблиц и локальных приложений",
      "tools_in_use","controlled_tools",'["spreadsheet.1","desktop.db"]')
cover("dictionary",28,3,"Термины витрины в согласованном словаре","used_terms","dictionary_terms",
      '["exposure","default","loss"]')
cover("manual_steps",30,3,"Обоснование ручных этапов агрегации",
      "manual_steps","documented_steps",'["desk_override","rate_import"]')
cover("mitigation",30,3,"Оценка влияния ручных операций и план снижения риска",
      "manual_steps","assessed_with_plan",'["desk_override","rate_import"]')
add("escalation",31,3,"Эскалация существенных ошибок данных",
    "Для всех существенных ошибок зарегистрированы эскалация и план устранения.",
    "critical raised with_plan",(4,4,4),("with_plan",3),incident)
cover("scope",32,4,"Все существенные риски включены в агрегацию",
      "material_slices","aggregated_slices",'["entity1.market","entity2.credit"]')
cover("completeness",34,4,"Полнота контрольного набора источников",
      "expected_sources","received_sources",'["ledger","loans","deposits"]',exact=True)
add("exceptions",34,4,"Отсутствие существенных пропусков и объяснение исключений",
    "Все пропуски объяснены. Ни один существенный элемент не пропущен. Передайте три массива кодов JSON.",
    "material_ids omitted_ids explained_ids",('["material"]','["minor"]','["minor"]'),
    ("omitted_ids",'["material"]'),exception_log,"material_ids")
add("timely",35,5,"Своевременность агрегации в обычном режиме и при стрессе",
    "Время в минутах не превышает согласованного срока режима normal либо stress.",
    "mode normal_minutes stress_minutes elapsed_minutes",("stress",120,15,12),
    ("elapsed_minutes",16),elapsed,"normal_minutes stress_minutes")
cover("adaptability",41,6,"Доступность запрошенных разрезов для срочного отчёта",
      "requested_dimensions","available_dimensions",'["region","desk","currency"]')
cover("regulatory_changes",40,6,"Учёт применимых изменений нормативных требований",
      "approved_changes","implemented_changes",'["rbc.rev1","report.rev2"]')
add("drilldown",40,6,"Доступность детализации и оперативного сводного отчёта",
    "Для проверяемого запроса доступны согласованный разрез, детализация и сводка.",
    "customised drill_available summary_available",(1,1,1),("drill_available",0),
    lambda r:attestations(r,"customised","drill_available","summary_available"))
cover("rule_inventory",43,7,"Сверки и логические проверки в отчёте",
      "required_checks","executed_checks",'["reconcile","bounds","reasonableness"]')
add("line_reconciliation",43,7,"Построчная сверка значений отчёта",
    "Проверка каждой пары по общему ключу. Три выровненных массива JSON и согласованный абсолютный допуск.",
    "matched_ids source_values reported_values absolute_tolerance",
    ('["asset.a","asset.b"]','[100,200]','[100,200]',"0.01"),("reported_values","[99,201]"),
    compare_observations,"matched_ids absolute_tolerance")
cover("validation_notes",43,7,"Описание математических и логических связей в реестре",
      "validation_ids","documented_relations",'["quality.balance","quality.date"]')
cover("approximation",44,7,"Проверка надёжности приближённых оценок",
      "approximations","tested_against_policy",'["lgd","scenario"]')
cover("material_reports",47,8,"Существенные позиции и риски в отчёте",
      "required_positions","reported_positions",'["market.fx","credit.retail"]')
cover("followup",48,8,"Статус согласованных мер снижения риска",
      "agreed_actions","actions_with_status",'["limit.reduce","hedge"]')
cover("forward",50,8,"Наличие согласованных прогнозных сценариев",
      "required_scenarios","reported_scenarios",'["baseline","adverse"]')
cover("classification",57,9,"Классификация показателей и связь со словарём отчёта",
      "reported_items","classified_items",'["risk.grade","credit.limit"]')
cover("feedback",59,9,"Периодическое подтверждение получателями пригодности отчёта",
      "review_roles","confirmed_roles",'["committee","board"]')
cover("calendar",60,10,"Выпуск отчётов по утверждённому календарю",
      "expected_slots","delivered_slots",'["day.1","day.2","day.3"]')
cover("calendar_tests",60,10,"Испытания сроков выпуска отчёта в разных режимах",
      "scheduled_modes","tested_modes",'["ordinary","stress","crisis"]')
add("stress",61,10,"Доступность критического отчёта при стрессе",
    "Время выпуска в минутах не превышает утверждённого для стрессовой ситуации.",
    "limit_minutes elapsed_minutes",(15,10),("elapsed_minutes",16),
    lambda r:integer(r["elapsed_minutes"])<=integer(r["limit_minutes"]),"limit_minutes")
add("distribution",62,11,"Полнота и конфиденциальность рассылки",
    "Все обязательные роли получили отчёт, среди получателей нет посторонних. Три массива JSON с кодами ролей.",
    "required_roles authorised_roles delivered_roles",
    ('["risk"]','["risk","audit"]','["risk"]'),("delivered_roles",'["risk","other"]'),delivery,
    "required_roles authorised_roles")
cover("receipt",63,11,"Подтверждение своевременного получения отчёта",
      "required_roles","confirmed_in_time",'["treasury","risk"]')
cover("supervisor_tests",66,12,"Реестр надзорных тестов агрегации",
      "scheduled_tests","performed_tests",'["sample","crisis"]')
add("remediation",71,13,"Сроки устранения недостатков по согласованному плану",
    "Закрытие до согласованного срока включительно или действующий срок для открытого мероприятия. "
    "Для открытого мероприятия в closed_on укажите open.",
    "due_on closed closed_on",("2025-12-29",1,"2025-12-22"),("closed_on","2025-12-30"),deadlines,"due_on")
cover("home_host",72,14,"Согласованные мероприятия надзорных органов разных юрисдикций",
      "agreed_steps","completed_steps",'["scope_review","findings_review"]')


@lru_cache(maxsize=1)
def catalogue():
    result={}
    for name,c in REGISTRY.items():
        chapter=basel_evidence.shipped()["chapters"]["SRP36"]
        supervisory=c.principle>=12
        fields=BASE+list(c.fields)
        if supervisory:
            fields.append("supervisory_process")
        note="Для надзорного процесса. Нужен supervisory_process=1. " if supervisory else ""
        item=dict(kind="basel_quality",authority="basel",code=name,scope="bis_srp36",
                  title=c.title,document="Basel Framework · SRP36",clause=c.ref,fields=fields,
                  expression=c.test,method=c.test,engine=REVISION,mode="quality",principle=c.principle,
                  url=chapter["url"]+"#"+c.ref[3:],valid_from=max("2026-01-01",chapter["effective"]),
                  valid_to="2028-01-01",review=note+REVIEW)
        basel_edition.locator(c.ref)
        result[PREFIX+name]=dict(item,revision=fingerprint(item))
    return result


def sample(card,day):
    item=REGISTRY[card["code"]]
    record=dict(entity_id="BANK_DEMO",object_id="DATA.1",date=day,perimeter="group",version="v1",
                policy_id="DQ.v1",applicable=1,complete=1)
    record.update(zip(item.fields,item.example,strict=True))
    if item.principle>=12:
        record["supervisory_process"]=1
    return record


def changed(card,row):
    key,value=REGISTRY[card["code"]].change
    return {**row,key:value}


def evaluate(card,rows,day,*,restriction=None):
    from .basel_monitor import missing
    rule=restriction or REGISTRY[card["code"]]
    seen,policies,context=set(),set(),set()
    counts=Counter()
    for row in rows:
        try:
            require(str(row["date"]) in (day,day+" 00:00:00"))
            context.add(tuple(code(row[k]) for k in ("entity_id","perimeter","version","policy_id")))
            identity=code(row["object_id"])
            if identity in seen or len(context)>1:
                return missing("Нужны уникальные объекты, одна версия, политика и периметр.")
            seen.add(identity)
            require(flag(row["applicable"]) and flag(row["complete"]))
            if rule.principle>=12:
                require(flag(row["supervisory_process"]))
            # A change in the approved SLA, population or tolerance requires another preview.
            pins=[]
            for field in rule.pins:
                value=str(row[field])
                if value.lstrip().startswith("["):
                    if restriction and field=="accounting_years":
                        from .basel_arithmetic import vector
                        value=[integer(year) for year in vector(value)]
                    else:
                        value=sorted(identifiers(value,required=True))
                pins.append(value)
            policies.add((identity,fingerprint(pins)))
            with localcontext() as precision:
                precision.prec=48
                counts["pass" if rule.validate(row) else "difference"]+=1
        except (ValueError,TypeError,KeyError,ArithmeticError,OverflowError):
            counts["unknown"]+=1
    if not counts["pass"] and not counts["difference"]:
        return missing("Нет полных данных для проверки "+rule.ref+". Проверьте согласованную политику.")
    failed,unknown=counts["difference"],counts["unknown"]
    state="breach" if failed else "unknown" if unknown else "pass"
    text=f"Без замечаний {counts['pass']}. Отклонений {failed}. Без оценки {unknown}."
    signal="basel_advisory" if restriction else "regulatory_quality"
    return dict(status=state,signals=[signal] if failed else [],incomplete=bool(unknown),differences=failed,
                baseline=fingerprint([sorted(context),sorted(seen),sorted(policies)]),detail=text,
                checks=[dict(formula=card["expression"],passed=counts["pass"],failed=failed,unknown=unknown,summary=text)])
