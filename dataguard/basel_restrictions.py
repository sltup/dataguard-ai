"""Conditional eligibility and data restrictions in Basel. No legal inference from free text."""
from decimal import Decimal
from functools import lru_cache
import json
import re

from . import basel_edition, basel_evidence, basel_quality as dq
from .basel_arithmetic import number, require, vector
from .basel_metrics import flag, nonnegative, positive
from .rule_graph import fingerprint

PREFIX = "basel:bis_controls:"
REVISION = "basel-restrictions-1"
REGISTRY = {}
BASE = dq.BASE
REVIEW = ("Ориентир Basel. Подтвердите периметр и применимость через applicable=1, полноту через complete=1. "
          "Одна строка на объект и дату. policy_id — версия согласованных условий. ")
METHODS = {
    "credit": {"SA", "IRB", "F-IRB", "A-IRB"},
    "funds": {"LTA", "MBA", "FBA"},
    "securitisation": {"SEC-IRBA", "SEC-IAA", "SEC-ERBA", "SEC-SA", "RW1250"},
    "ccr": {"IMM", "VAR", "SA-CCR", "COMPREHENSIVE"},
    "market": {"IMA", "SA", "SSA"},
    "cva": {"SA-CVA", "BA-CVA", "BA-CVA-REDUCED", "SIMPLIFIED"},
    "operational": {"SMA"},
}
PROHIBITED = {"credit": {"IRB", "F-IRB", "A-IRB"}, "securitisation": {"SEC-IRBA", "SEC-IAA"},
              "ccr": {"IMM", "VAR"}, "market": {"IMA"}}


def floor_method(r):
    bucket = r["risk_type"]
    require(bucket in METHODS)
    nominated, used = r["nominated"], r["applied"]
    require(nominated in METHODS[bucket] and used in METHODS[bucket])
    if bucket == "credit":
        return used == "SA"
    if bucket == "market" and nominated == "IMA":
        return used == "SA"
    if bucket == "securitisation" and nominated in PROHIBITED[bucket]:
        require(r["hierarchy_choice"] in {"SEC-ERBA", "SEC-SA", "RW1250"})
        return used == r["hierarchy_choice"]
    if bucket == "ccr" and nominated in PROHIBITED[bucket]:
        return used in {"SA-CCR", "COMPREHENSIVE"}
    return used == nominated


def cross_references(r):
    methods = dq.identifiers(r["method_path"], required=True)
    for entry in methods:
        risk, _, method = entry.partition(".")
        require(risk in METHODS and method in METHODS[risk])
    if any(entry in methods for entry in ("funds.LTA", "funds.MBA")):
        if "credit.SA" not in methods:
            return False
    return not any(f"{risk}.{method}" in methods for risk, methods_for_risk in PROHIBITED.items()
                   for method in methods_for_risk)


def loss_threshold(r):
    """LC eligibility before any separately approved exclusions. Calendar year-end only."""
    losses = vector(r["losses_eur"])
    recoveries = vector(r["received_eur"])
    final = dq.stamp(str(r["date"])[:10])
    require(final.month == 12 and final.day == 31 and len(losses) == len(recoveries) == 10)
    require(min(losses) >= 0 and min(recoveries) >= 0)
    require(dq.integer(r["window_first_year"]) == final.year-9)
    higher = flag(r["threshold_100k"])
    bi = positive(r["bi_eur"])
    require(not higher or bi > 1_000_000_000)
    selected = flag(r["eligible_before_exclusions"])
    return selected == (sum(losses)-sum(recoveries) >= (100_000 if higher else 20_000))


def recovery(r):
    gross, paid, other, receivable, taxes = (nonnegative(r[k]) for k in (
        "gross", "insurance_paid", "other_paid", "receivables", "tax_effect"))
    net = number(r["net_loss"])
    require(r["unit"] in {"ones","thousands","millions","billions"} and len(dq.code(r["currency"])) == 3)
    # Neither a receivable nor a lower tax bill is a third-party cash recovery.
    return gross-paid-other == net


def losses_by_type(r):
    category = r["event_type"]
    require(category in ("credit", "market", "other"))
    credit_rwa, included = flag(r["in_credit_rwa"]), flag(r["operational_event"])
    require(category == "credit" or not credit_rwa)
    return included != (category == "credit" and credit_rwa)


def loss_date(r):
    recognition = dq.stamp(r["accounting_on"])
    actual = dq.stamp(r["dataset_on"])
    legal = flag(r["legal_case"])
    require(recognition <= dq.stamp(str(r["date"])[:10]))
    return (not legal or recognition == dq.stamp(r["provision_on"])) and actual == recognition


def event_record(r):
    discovery = dq.stamp(r["discovered_on"])
    accounting = dq.stamp(r["accounting_on"])
    known = flag(r["occurrence_known"])
    if known:
        require(dq.stamp(r["occurred_on"]) <= discovery)
    require(max(discovery, accounting) <= dq.stamp(str(r["date"])[:10]))
    return dq.attestations(r,"gross_recorded","recoveries_recorded","causes_recorded")


def allocation(r):
    years, posted, allocated = (vector(r[k]) for k in ("accounting_years","posted","allocated"))
    require(len(years) == len(posted) == len(allocated) and 1 <= len(years) <= 10)
    end = int(str(r["date"])[:4])
    require(all(y == int(y) and 1900 <= y <= end for y in years) and years == sorted(set(years)))
    return posted == allocated


def exclude_event(r):
    divested = flag(r["divested"])
    decision = flag(r["authorised"])
    material = flag(r["materiality_met"])
    justification = flag(r["documented"])
    reform = flag(r["benchmark_reform"])
    day = dq.stamp(str(r["date"])[:10])
    permitted = decision and dq.stamp(r["authorised_on"]) <= day
    retained = divested or dq.stamp(r["retention_until"]) <= day
    return permitted and material and justification and retained and not reform


def included_history(r):
    losses = dq.identifiers(r["loss_years"], required=True)
    bi = dq.identifiers(r["bi_years"], required=True)
    year = dq.integer(r["last_financial_year"])
    require(1909 <= year <= int(str(r["date"])[:4]))
    require(all(y.isascii() and len(y)==4 and y.isdigit() for y in losses + bi))
    return (len(losses)==len(set(losses)) and len(bi)==len(set(bi))
            and set(map(str,range(year-9,year+1))) <= set(losses)
            and set(map(str,range(year-2,year+1))) <= set(bi))


def large_exposure(r):
    before, after = nonnegative(r["before_crm"]), nonnegative(r["after_crm"])
    tier = positive(r["tier1"])
    exempt = flag(r["exempt"])
    place = dq.integer(r["rank_in_scope"])
    require((exempt and place == 0) or (not exempt and place >= 1))
    submitted = dq.attestations(r, "before_reported", "after_reported")
    # Extra voluntary reporting is allowed. Rank must already be determined under LEX30.
    return submitted or (max(before, after)*10 < tier and (exempt or place > 20))


def liquidity_caps(r):
    first, a, b = [nonnegative(r[k]) for k in ("adjusted_l1","admitted_l2a","admitted_l2b")]
    allowed = flag(r["national_l2b"])
    require(dq.attestations(r,"after_haircuts","after_unwind_30d") and first+a+b>0)
    return (allowed or b == 0) and 3*(a+b) <= 2*first and 85*b <= 15*(first+a) and 4*b <= first


def magnitudes(r):
    signed, observed = vector(r["annual_net"]), vector(r["annual_absolute"])
    require(len(signed)==len(observed)==3)
    return list(map(abs,signed))==list(observed)


def year_codes(raw,last,window):
    values=dq.identifiers(raw)
    require(all(re.fullmatch(r"[0-9]{4}",s) and last-window<int(s)<=last for s in values))
    return values


def last_year(r):
    year=dq.integer(r["last_financial_year"])
    require(1909<=year<=int(str(r["date"])[:4]))
    return year


def eligible_history(r):
    last=last_year(r)
    eligible=year_codes(r["available_years"],last,10)
    actual=year_codes(r["used_years"],last,10)
    require(len(set(eligible))==len(eligible) and len(eligible)>=5)
    # Short history on first adoption is exceptional. A shorter data series
    # outside this context calls for an individual supervisory assessment.
    initial=flag(r["initial_transition"])
    exceptional=flag(r["exception_confirmed"])
    require(len(eligible)==10 or initial and exceptional)
    return len(set(actual))==len(actual) and set(eligible)==set(actual)


def pre_use(r):
    validation, use, now = dq.stamp(r["validated_on"]),dq.stamp(r["first_use"]),dq.stamp(str(r["date"])[:10])
    require(max(validation,use)<=now and validation!=use)
    return validation<use and dq.attestations(r,"procedure_documented","independent_audit")


EVENT_TYPES={"internal_fraud","external_fraud","employment_safety","clients_products","physical_damage",
             "disruption","execution_process"}


def supervisory_mapping(r):
    require(flag(r["requested"]) and r["approved_type"] in EVENT_TYPES)
    observed=dq.code(r["reported_type"])
    return observed==r["approved_type"] and dq.attestations(r,"documented","submitted")


def loss_fx(r):
    require(r["source_ccy"]!=r["report_ccy"] and all(
        re.fullmatch(r"[A-Z]{3}",dq.code(r[k])) for k in ("source_ccy","report_ccy")))
    statement,applied=positive(r["statement_rate"]),positive(r["applied_rate"])
    period,conversion=dq.code(r["accounting_period"]),dq.code(r["rate_period"])
    return statement==applied and period==conversion


def independent_review(r):
    collector,reviewer=dq.code(r["collector_unit"]),dq.code(r["review_unit"])
    reviewed=dq.attestations(r,"completeness_checked","accuracy_checked")
    return collector!=reviewer and reviewed


def provision(r):
    reserve,settled=positive(r["provision"]),nonnegative(r["settled_amount"])
    first,final=nonnegative(r["loss_at_provision"]),number(r["increment_at_settlement"])
    require(dq.stamp(r["provision_on"])<dq.stamp(r["settled_on"])<=dq.stamp(str(r["date"])[:10]))
    require(settled>=reserve and flag(r["single_settlement"]))
    return first==reserve and final==settled-reserve


def damage(r):
    method=r["treatment"]
    require(method in ("none","partial","full"))
    before=positive(r["book_before"])
    after,cost,cleanup,actual=(nonnegative(r[k]) for k in (
        "book_after","repair_or_replace","cleanup_disposal","asset_loss"))
    if method=="full":
        expected=cost
    else:
        require(after<=before and (method!="partial" or after<before))
        require(method!="none" or cost==0)
        expected=before-after+cost
    return expected+cleanup==actual


def refund(r):
    billed,returned=dq.stamp(r["billing_period_end"]),dq.stamp(r["refund_period_end"])
    require(billed<=returned<=dq.stamp(str(r["date"])[:10]) and flag(r["full_refund"]))
    distortion=flag(r["accounts_distorted"])
    require(billed!=returned or not distortion)
    timing,netting=flag(r["timing_loss"]),flag(r["overbilling_recovery"])
    return timing==(returned>billed) and not netting


def gross(r):
    require(dq.attestations(r,"impacts_disjoint","inclusion_reviewed"))
    values=[nonnegative(r[k]) for k in ("direct","event_costs","provisions","pending","timing")]
    return sum(values)==nonnegative(r["gross"])


def grouped(r):
    impact=dq.identifiers(r["impact_ids"],required=True)
    events=dq.identifiers(r["event_ids"],required=True)
    require(len(impact)==len(events) and len(set(impact))==len(impact))
    return len(set(events))==1 and flag(r["grouping_policy"])


def exclusion_date(r):
    approved=dq.stamp(r["approved_on"])
    first=dq.stamp(r["first_rwa_update"])
    now=dq.stamp(str(r["date"])[:10])
    require(approved<=first<=now and flag(r["permission_verified"]))
    return approved==dq.stamp(r["applied_on"]) and first==dq.stamp(r["reported_on"])


def disclosure_window(r):
    year=last_year(r)
    bi=nonnegative(r["bi_eur"])
    internal=flag(r["internal_losses_used"])
    before,after=(year_codes(r[k],year,10) for k in ("before_years","after_years"))
    components=year_codes(r["complete_bi_years"],year,3)
    require(bi>1_000_000_000 or internal)
    after_recovery=flag(r["net_recoveries"])
    return (len(before)==len(after)==len(set(before))==len(set(after))==10
            and len(components)==len(set(components))==3 and after_recovery)


def add(name, ref, title, test, fields, example, change, validate, pins=""):
    fields, pins = tuple(fields.split()), tuple(pins.split())
    require(name not in REGISTRY and len(set(fields)) == len(fields) == len(example))
    require(change[0] in fields and change[0] not in pins and set(pins)<=set(fields) and not set(fields)&set(BASE))
    REGISTRY[name] = dq.Control(ref, 0, title, test, fields, pins, validate, example, change)


add("floor_method","RBC20.11","Метод расчёта базы нижней границы RWA",
    "Сопоставление исходного подхода и метода в базе. При SEC-IRBA и SEC-IAA нужен результат иерархии "
    "SEC-ERBA, SEC-SA или RW1250. Перечень кодов приведён в документации.",
    "risk_type nominated applied hierarchy_choice",("securitisation","SEC-IAA","SEC-SA","SEC-SA"),
    ("applied","SEC-IRBA"),floor_method,"risk_type nominated hierarchy_choice")
add("floor_paths","RBC20.12","Запрещённые методы в цепочке расчёта базы RWA",
    "Проверка прямых и косвенных зависимостей. method_path — полный массив JSON пар риск.метод, "
    "в том числе для CCP, вложений в фонды и секьюритизации.",
    "method_path",('["funds.LTA","credit.SA"]',),("method_path",'["funds.LTA","credit.A-IRB"]'),cross_references)
add("absolute_first","OPE25.5","Абсолютные значения до усреднения",
    "Для нетто-позиции BI сверяются три годовые разности и их модули до усреднения. Два массива JSON в одном порядке.",
    "annual_net annual_absolute",("[-25,15,-5]","[25,15,5]"),("annual_absolute","[15,15,15]"),magnitudes)
add("loss_history","OPE25.15","Полнота доступной качественной истории",
    "Использованы все доступные годы десятилетнего окна. От пяти до девяти лет только в подтверждённом "
    "исключительном случае начального перехода. Годы передаются массивами строк.",
    "last_financial_year available_years used_years initial_transition exception_confirmed",
    (2026,'["2021","2022","2023","2024","2025","2026"]','["2021","2022","2023","2024","2025","2026"]',1,1),
    ("used_years","[]"),eligible_history,"last_financial_year available_years initial_transition exception_confirmed")
add("prior_validation","OPE25.16","Валидация сбора потерь до применения",
    "Документированные процедуры и независимый аудит. Валидация предшествует использованию данных. "
    "Для событий одного дня требуется сверка времени.",
    "validated_on first_use procedure_documented independent_audit",
    ("2025-01-01","2025-01-02",1,1),("validated_on","2025-01-03"),pre_use,"first_use")
add("event_mapping","OPE25.17","Сопоставление категории события с данными для надзора",
    "При запросе надзора код первого уровня в переданных данных совпадает с утверждённой классификацией. "
    "Сверяется наличие документированных критериев.",
    "requested approved_type reported_type documented submitted",
    (1,"physical_damage","physical_damage",1,1),("reported_type","disruption"),supervisory_mapping,
    "requested approved_type")
add("foreign_loss_rate","OPE25.18","Курс пересчёта потерь дочерней организации",
    "Совпадают курс и период финансовой отчётности на дату отражения потери. Котировки в одном направлении.",
    "source_ccy report_ccy statement_rate applied_rate accounting_period rate_period",
    ("USD","EUR","0.91","0.91","2025Q4","2025Q4"),("rate_period","2026Q1"),loss_fx,"source_ccy report_ccy")
add("lc_threshold","OPE25.18","Порог включения события в расчёт компонента потерь",
    "Два массива JSON за десять полных календарных лет, от старого года к новому. Суммы в евро по датам учёта. "
    "Порог 20 000, при подтверждённом решении надзора для BI свыше 1 млрд евро — 100 000. До одобренных исключений.",
    "window_first_year losses_eur received_eur bi_eur threshold_100k eligible_before_exclusions",
    (2018,"[16000,7000,0,0,0,0,0,0,0,0]","[0,0,3000,0,0,0,0,0,0,0]",2_000_000_000,0,1),
    ("eligible_before_exclusions",0),loss_threshold,"window_first_year threshold_100k")
add("outsourced_losses","OPE25.18","Убыток при передаче операций подрядчику",
    "Для каждого финансового последствия отдельно. Учёт в составе операционных потерь банка соответствует "
    "подтверждённой ответственности банка за это последствие.",
    "bank_responsible in_operational_losses",(0,0),("in_operational_losses",1),
    lambda r: flag(r["bank_responsible"]) == flag(r["in_operational_losses"]))
add("loss_record","OPE25.19","Даты и причины операционного события",
    "Дата обнаружения, дата учёта, при наличии дата возникновения, данные об убытке, возмещениях и причинах.",
    "occurrence_known occurred_on discovered_on accounting_on gross_recorded recoveries_recorded causes_recorded",
    (1,"2025-11-08","2025-11-12","2025-11-30",1,1,1),("causes_recorded",0),event_record)
add("loss_class","OPE25.20","Разграничение кредитных и операционных потерь",
    "OPE25.20–21. Для событий credit учитывается включение в кредитные RWA. События market и other относятся "
    "к операционному риску. Проверка классификации до порога и исключений.",
    "event_type in_credit_rwa operational_event",("credit",1,0),("operational_event",1),losses_by_type)
add("independent_loss_review","OPE25.22","Независимая проверка полноты и точности потерь",
    "По внутренней политике проверку выполнило отдельное подразделение. Охвачены точность и полнота.",
    "collector_unit review_unit completeness_checked accuracy_checked",
    ("OPS","AUDIT",1,1),("accuracy_checked",0),independent_review)
add("received_recovery","OPE25.25","Расчёт чистого убытка по фактически полученным возмещениям",
    "Чистый убыток равен валовому за вычетом полученных страховых и прочих выплат. "
    "Дебиторская задолженность и налоговый эффект вычет не увеличивают.",
    "currency unit gross insurance_paid other_paid receivables tax_effect net_loss",
    ("EUR","ones",100,15,5,20,3,80),("net_loss",57),recovery,"currency unit")
add("gross_breakdown","OPE25.26","Состав валового убытка",
    "В одной единице суммируются непересекающиеся прямые расходы, затраты по событию, резервы, "
    "ожидающие признания потери и временные расхождения. Критерии включения проверяются отдельно.",
    "direct event_costs provisions pending timing impacts_disjoint inclusion_reviewed gross",
    (100,20,50,5,7,1,1,182),("gross",170),gross)
add("provision_delta","OPE25.26","Резерв и окончательное урегулирование без двойного счёта",
    "Первоначальный убыток равен резерву. При единственном урегулировании добавляется только превышение "
    "над резервом. Для высвобождения резерва нужна отдельная сверка.",
    "provision settled_amount loss_at_provision increment_at_settlement provision_on settled_on single_settlement",
    (1000000,1200000,1000000,200000,"2024-12-01","2025-02-01",1),
    ("increment_at_settlement",1200000),provision)
add("asset_damage","OPE25.26","Ремонт, замена или выбытие повреждённого актива",
    "none — снижение стоимости, full — замена или полный ремонт, partial — затраты на ремонт и остаточное "
    "снижение стоимости. В каждой ветви учтены расходы на очистку или утилизацию. Только прямой ущерб.",
    "treatment book_before book_after repair_or_replace cleanup_disposal asset_loss",
    ("partial",100,80,40,5,65),("asset_loss",45),damage)
add("refund_timing","OPE25.26","Возврат клиенту суммы завышенного списания",
    "При полном возврате в том же периоде без искажения отчётности временной потери нет. В более позднем "
    "периоде фиксируется временная потеря. Исходная переплата не является возмещением. До проверки порога.",
    "billing_period_end refund_period_end full_refund accounts_distorted timing_loss overbilling_recovery",
    ("2025-09-30","2025-12-31",1,1,1,0),("overbilling_recovery",1),refund)
add("gross_exclusions","OPE25.27","Расходы, исключаемые из валовых потерь",
    "Включённые расходы по общему обслуживанию, улучшениям после события и страховым премиям равны нулю.",
    "maintenance_included enhancements_included premiums_included",(0,0,0),("premiums_included",1),
    lambda r:sum(nonnegative(r[k]) for k in ("maintenance_included","enhancements_included","premiums_included"))==0)
add("recognition_date","OPE25.28","Дата учёта события и резерв по юридическому спору",
    "Дата в базе совпадает с бухгалтерской датой. Для юридического события сверяется дата создания резерва в P&L.",
    "accounting_on dataset_on legal_case provision_on",("2025-12-19","2025-12-19",1,"2025-12-19"),
    ("dataset_on","2025-12-18"),loss_date)
add("year_allocation","OPE25.29","Распределение последствий общего события по годам",
    "Массивы JSON лет учёта, проводок и распределённых сумм выровнены по году и сверяются по каждому году.",
    "accounting_years posted allocated",("[2024,2025]","[500,200]","[500,200]"),("allocated","[0,700]"),
    allocation,"accounting_years")
add("common_trigger","OPE25.29","Одно событие для последствий с общей первопричиной",
    "Одна строка на подтверждённую первопричину. Последствия и возмещения имеют единый код события. "
    "Массивы JSON идентификаторов последствий и событий выровнены по позиции.",
    "impact_ids event_ids grouping_policy",('["L1","L2","R1"]','["A","A","A"]',1),
    ("event_ids",'["A","A","B"]'),grouped)
add("exclusion_update","OPE25.30","Дата применения одобренного исключения",
    "После одобрения надзором исключение применяется сразу. Изменённые RWA отражены при первом обновлении "
    "совокупных RWA. Проверка после этой даты, по календарю банка.",
    "approved_on first_rwa_update permission_verified applied_on reported_on",
    ("2025-10-12","2025-12-31",1,"2025-10-12","2025-12-31"),("applied_on","2025-12-31"),exclusion_date,
    "approved_on first_rwa_update")
add("loss_exclusion","OPE25.30","Предпосылки исключения убытка из расчёта",
    "OPE25.30–32. Только для исключаемых событий. Проверьте согласие надзора, обоснование, существенность и срок "
    "хранения по установленным условиям. Для выбывшей деятельности срок не применяется. Учтена реформа ставок.",
    "divested authorised authorised_on materiality_met documented retention_until benchmark_reform",
    (0,1,"2025-12-20",1,1,"2025-12-01",0),("authorised",0),exclude_event,
    "divested retention_until benchmark_reform")
add("loss_disclosure","OPE25.31","Раскрытие числа и суммы исключённых событий",
    "Количество, общая сумма и пояснения в раскрытии сверяются с реестром исключений в одной валюте и единице.",
    "exclusions amount disclosed_count disclosed_amount narrative",(3,5000,3,5000,1),("disclosed_amount",4900),
    lambda r: all([dq.integer(r["exclusions"])==dq.integer(r["disclosed_count"]),
                   number(r["amount"])==number(r["disclosed_amount"]),flag(r["narrative"])]))
add("bi_divested","OPE25.33","Исключение выбывшей деятельности из BI",
    "Для исключённой деятельности есть решение надзора и раскрытие по Компоненту 3.",
    "supervisor_approval disclosed",(1,1),("disclosed",0),lambda r:dq.attestations(r,"supervisor_approval","disclosed"))
add("merged_history","OPE25.34","Полнота истории присоединённого бизнеса",
    "Для полных годовых рядов в обычном режиме включены десять лет потерь и три года BI, включая период до сделки. "
    "loss_years и bi_years — массивы JSON с годами в виде строк.",
    "last_financial_year loss_years bi_years",(2026,'["2017","2018","2019","2020","2021","2022","2023","2024","2025","2026"]',
    '["2024","2025","2026"]'),("bi_years",'["2025","2026"]'),included_history,"last_financial_year")
YEARS=json.dumps([str(i) for i in range(2017,2027)])
add("loss_disclosure_window","OPE25.35","Годы раскрытия чистых потерь и компонентов BI",
    "Для BI свыше 1 млрд евро либо при использовании внутренних потерь. Десять лет данных о потерях за вычетом "
    "возмещений до и после исключений. Три года всех составляющих BI. Полные годовые ряды, массивы строк.",
    "last_financial_year bi_eur internal_losses_used before_years after_years complete_bi_years net_recoveries",
    (2026,1_000_000_001,0,YEARS,YEARS,'["2024","2025","2026"]',1),("after_years","[]"),
    disclosure_window,"last_financial_year internal_losses_used")
add("lex_report","LEX20.4","Отчётность о крупных требованиях до и после снижения риска",
    "Контроль порога 10% до и после снижения риска, освобождённых крупных требований и 20 крупнейших в периметре. "
    "Укажите проверенное место по LEX30 или 0 для освобождённых требований. Суммы в общей единице.",
    "before_crm after_crm tier1 exempt rank_in_scope before_reported after_reported",
    (100,70,1000,0,21,1,1),("before_reported",0),large_exposure)
add("hqla_caps","LCR30.36","Ограничения уровней 2 и 2B в запасе HQLA",
    "LCR30.31–36. Проверяются уже принятые суммы в скорректированной базе после дисконтов и разворота сделок "
    "на горизонте 30 дней. Сверьте допуск 2B на национальном уровне и дополнительные требования надзора.",
    "adjusted_l1 admitted_l2a admitted_l2b national_l2b after_haircuts after_unwind_30d",
    (60,25,15,1,1,1),("admitted_l2b",16),liquidity_caps,"national_l2b")


@lru_cache(maxsize=1)
def catalogue():
    result = {}
    for key, c in REGISTRY.items():
        chapter = c.ref[:5]
        prior = basel_evidence.shipped()["chapters"][chapter]
        basel_edition.locator(c.ref)
        item = dict(kind="basel_restriction", authority="basel", code=key, scope="bis_"+chapter[:3].lower(),
                    title=c.title, document="Basel Framework · "+chapter, clause=c.ref, fields=BASE+list(c.fields),
                    expression=c.test, method=c.test, engine=REVISION, mode="restriction",
                    url=prior["url"]+"#"+c.ref[3:], valid_from=max("2026-01-01",prior["effective"]),
                    valid_to="2028-01-01", review=REVIEW)
        result[PREFIX+key] = dict(item, revision=fingerprint(item))
    return result


def sample(card, day):
    rule = REGISTRY[card["code"]]
    record = dict(entity_id="BANK_DEMO",object_id="OBS.1",date=day,perimeter="group",version="v1",
                  policy_id="POLICY.v1",applicable=1,complete=1)
    record.update(zip(rule.fields, rule.example, strict=True))
    if card["code"] == "lc_threshold":
        record["window_first_year"] = int(day[:4])-9
    if card["code"] in ("merged_history","loss_history","loss_disclosure_window"):
        year = int(day[:4])-1
        record["last_financial_year"]=year
        for field in ("available_years","used_years","before_years","after_years","complete_bi_years","loss_years","bi_years"):
            if field in record:
                n=len(json.loads(record[field]))
                record[field]=json.dumps([str(i) for i in range(year-n+1,year+1)])
    return record


def changed(card, row):
    field, value = REGISTRY[card["code"]].change
    return dict(row, **{field:value})


def evaluate(card,rows,day):
    return dq.evaluate(card,rows,day,restriction=REGISTRY[card["code"]])
