"""Reconcile normalized reporting lines. These are review signals, never findings of law."""

from datetime import date
from decimal import Decimal, localcontext
import hashlib
import json
import re
from contextlib import closing,contextmanager
from collections import Counter

from .excel_source import MAX_ROWS, open_sandbox, quoted
from .finance_library import DOCUMENTS
from . import reporting_scope
from .properties import BALANCE, BALANCE_ROLES, REPORT_DIMENSIONS, finance_case

FORMS = {
    "balance": ("fsbu", "Бухгалтерский баланс"),
    "profits": ("fsbu", "Финансовые результаты"),
    "flow": ("fsbu", "Движение денежных средств"),
    "f0503737": ("budget", "Исполнение плана ФХД · 0503737"),
    "vat": ("vat", "НДС · раздел 3"),
}
ORGS = {"commercial":"Коммерческая организация", "budget":"Бюджетное учреждение",
        "autonomous":"Автономное учреждение"}
# Some prepared marts label the period by the last day rather than the statement date.
# Accept the two conventions as different slices, never join them or shift the date.
BUDGET_DATES = ("2025-03-31","2025-04-01","2025-06-30","2025-07-01",
                "2025-09-30","2025-10-01","2025-12-31","2026-01-01")
# Signed line amounts. Each tuple defines one equality on a complete set of operands.
TOTALS = {
    "balance": {
        "1600":"1100 1200", "1700":"1300 1400 1500",
        "1100":"1105 1110 1130 1140 1150 1160 1170 1180 1190",
        "1200":"1210 1215 1220 1230 1240 1250 1260",
        "1300":"1310 1320 1340 1350 1360 1370",
        "1400":"1410 1420 1430 1450", "1500":"1510 1520 1530 1540 1550",
    },
    "profits": {
        "2100":"2110 2120", "2200":"2100 2210 2220", "2300":"2200 2310 2320 2330 2340 2350",
        "2410":"2411 2412", "2400":"2300 2410 2420 2460", "2500":"2400 2510 2520 2530",
    },
    "flow": {
        "4110":"4111 4112 4113 4114 4119", "4120":"4121 4122 4123 4124 4129",
        "4210":"4211 4212 4213 4214 4219", "4220":"4221 4222 4223 4224 4229",
        "4310":"4311 4312 4313 4314 4319", "4320":"4321 4322 4323 4329",
        "4100":"4110 4120", "4200":"4210 4220", "4300":"4310 4320",
        "4400":"4100 4200 4300", "4500":"4450 4400 4490",
    },
    "vat": {
        "118":"003 005 007 010 020 021 022 030 031 032 033 034 040 041 042 050 060 070 080 105 110 115",
        "190":"120 130 135 140 150 160 170 180 185",
    },
}


def perimeter(org, form, day):
    end = date.fromisoformat(day)
    if day != end.isoformat() or org not in ORGS or form not in FORMS:
        raise ValueError("Укажи периметр и дату отчёта.")
    if form == "f0503737":
        ok = org in ("budget","autonomous") and day in BUDGET_DATES
    elif form == "vat":
        ok = end.year == 2026 and day[5:] in ("03-31","06-30","09-30","12-31")
    else:
        ok = org == "commercial" and end.year in (2025,2026) and day[5:] == "12-31"
    if not ok:
        raise ValueError("Для выбранного типа организации или периода нет проверенной конфигурации этой формы.")


def formulas(form):
    for line, parts in TOTALS.get(form, {}).items():
        yield line, "sum", parts.split()
    if form == "balance":
        yield "1600","equal",["1700"]
    if form == "vat":
        yield "200","positive",["118","190"]
        yield "210","positive",["190","118"]
        yield "200","exclusive",["210"]
        for code in sorted(set(" ".join(TOTALS["vat"].values()).split()) | {"118","125","190","200","210"}):
            yield code,"rub",[]
    if form == "f0503737":
        for col in "456789":
            yield "450_c"+col,"difference",["010_c"+col,"200_c"+col]
        for line in ("010","200","500","590","591","592"):
            yield line+"_c9","sum",[line+"_c"+c for c in "5678"]
        for line in ("010","200","500"):
            yield line+"_c10","difference",[line+"_c4",line+"_c9"]
        for total, cols in (("700","5679"),("730","567"),("820","569"),("590","56789")):
            children = "710 720" if total=="700" else str(int(total)+1)+" "+str(int(total)+2)
            for col in cols:
                yield total+"_c"+col,"sum",[s+"_c"+col for s in children.split()]
        yield "730_c9","zero",[]
        for code,cols,op in (("710","567","negative"),("720","567","positive_sign"),
                             ("731","5678","positive_sign"),("732","5678","negative"),
                             ("821","56","positive_sign"),("822","56","negative")):
            yield code+"_c9","sum",[code+"_c"+c for c in cols]
            for col in cols+"9":
                yield code+"_c"+col,op,[]


def amount(value):
    text = str(value).strip().replace(",",".")
    if len(text)>64 or not re.fullmatch(r"[+-]?[0-9]{1,38}(?:[.][0-9]{1,38})?",text):
        return None
    return Decimal(text)


def compare(code, op, parts, data):
    label = " + ".join(parts)
    if op in ("positive","difference"):
        label = " − ".join(parts)
        if op == "positive":
            label = "max(0, "+label+")"
    description = {"positive_sign":" ≥ 0", "negative":" ≤ 0", "zero":" = 0",
                   "rub":" · целые рубли ≥ 0","exclusive":" и 210 не положительны одновременно"}
    formula = code + description.get(op," = "+label)
    if op == "equal":
        formula = BALANCE.title
    values = [data[k] for k in [code,*parts]]
    if any(v is None for v in values):
        return formula, None
    actual, *operands = values
    if op == "equal":
        return formula, actual == operands[0]
    if code == "118" and op == "sum":
        # Form vs filing instructions in the stored edition disagree on the first row.
        outcomes = (actual == sum(operands),
                    actual == sum(data[k] for k in parts if k not in ("003","005","007")))
        return formula, outcomes[0] if outcomes[0] == outcomes[1] else None
    if op == "rub":
        return formula, actual >= 0 and actual == actual.to_integral_value()
    if op == "positive_sign":
        return formula, actual >= 0
    if op == "negative":
        return formula, actual <= 0
    if op == "exclusive":
        return formula, min(values) <= 0
    if op in ("positive","difference"):
        expected = operands[0]-operands[1]
        return formula, actual == (max(0,expected) if op=="positive" else expected)
    return formula, actual == sum(operands)


def additional_lines(form, code, parts, data):
    """Separately disclosed amounts can be additive or 'of which'. Never guess."""
    if form=="flow" and code in ("4110","4120","4210","4220","4310","4320"):
        return sorted(k for k in data if re.fullmatch(code[:3]+"[1-9]",k) and k not in parts)
    return []


def context(row):
    fields = {}
    for k in REPORT_DIMENSIONS[2:]:
        if k not in row:
            continue
        value = row[k]
        if value is None or isinstance(value,(bool,dict,list)) or not str(value).strip():
            return None
        fields[k] = str(value).strip()
    return fields


def mapped_rows(rows, fields):
    """An explicit binding targets the single invariant, without auto-adding other controls."""
    required = {"date","entity_id",*BALANCE_ROLES}
    if (not required <= fields.keys() or set(fields)-required-set(REPORT_DIMENSIONS)
            or any(not k.strip() for k in fields.values()) or len(set(fields.values())) != len(fields)):
        raise ValueError("Для каждого итога, организации и даты выберите отдельное поле.")
    for row in rows:
        if not set(fields.values()) <= row.keys():
            raise ValueError("Не все выбранные поля есть в отчёте.")
        projected = {k:row[v] for k,v in fields.items()}
        for k in REPORT_DIMENSIONS:
            if k in row:
                if k in projected and fields[k] != k:
                    raise ValueError("Найдены разные привязки одного измерения отчёта.")
                projected[k]=row[k]
        yield projected


def evaluate(rows, organization, form, day, *, baseline=None, fields=None, selected=None):
    perimeter(organization, form, day)
    if form in reporting_scope.RUSSIAN_FORMS:
        rows=list(rows)
        if not reporting_scope.compatible(rows,reporting_scope.RSBU):
            return dict(status="unknown",checks=[],incomplete=True,breaches=0,baseline="",total=0,
                        detail="В одной проверке РСБУ нельзя объединять строки разных стандартов.")
    entities = {}
    duplicate = False
    invalid = False
    contexts = {}
    mixed = False
    if fields:
        if form!="balance":
            raise ValueError("Именованные итоги доступны для баланса.")
        rows = mapped_rows(rows, fields)
    for row in rows:
        day_value = str(row.get("date",""))
        try:
            if date.fromisoformat(day_value).isoformat() != day_value:
                invalid = True
        except ValueError:
            invalid = True
        if day_value != day:
            continue
        name = str(row.get("entity_id") or "").strip()
        if not name or len(name)>200:
            invalid = True
            continue
        dims = context(row)
        if dims is None or contexts.setdefault(name,dims)!=dims:
            mixed = True
            continue
        if "code" in row:
            pairs = [(str(row["code"]).lower().removeprefix("r"), row.get("amount"))]
        else:
            if name in entities:
                duplicate = True
            pairs = [(k[1:],val) for k,val in row.items() if k.startswith("r")]
            if form=="balance":
                pairs.extend((code,row[role]) for role,code in BALANCE_ROLES.items() if role in row)
        data = entities.setdefault(name,{})
        for key,value in pairs:
            if not re.fullmatch(r"[0-9]{3,4}(?:_c(?:[4-9]|10))?",key):
                if "code" in row:
                    invalid = True
                continue
            if key in data:
                duplicate = True
            data[key] = amount(value)

    results = {}
    failures = 0
    formulas_list = list(formulas(form))
    if selected is not None:
        formulas_list = [entry for entry in formulas_list if entry == selected]
        if len(formulas_list) != 1:
            raise ValueError("Условие больше не входит в эту редакцию формы.")
    shape = hashlib.sha256()
    # Existing previews of the cash-flow form used a different set of operands.
    if form == "flow":
        shape.update(json.dumps(formulas_list).encode())
    for name in sorted(entities):
        shape.update(json.dumps([name,sorted(entities[name])]).encode())
        if contexts[name]:
            shape.update(json.dumps(contexts[name],sort_keys=True).encode())
    fingerprint = shape.hexdigest()
    changed = baseline is not None and baseline != fingerprint
    extra, notes = set(), []
    section_counts = {"kind":"sections_only","matched":0,"differed":0}
    if not duplicate and not invalid and not changed and not mixed:
        with localcontext() as ctx:
            ctx.prec = 84
            for name in sorted(entities):
                values = entities[name]
                if (form=="balance" and not all(values.get(k) is not None for k in BALANCE_ROLES.values())
                        and all(values.get(k) is not None for k in ("1100","1200","1300","1400","1500"))):
                    same = values["1100"]+values["1200"] == values["1300"]+values["1400"]+values["1500"]
                    section_counts["matched" if same else "differed"]+=1
                for code, op, parts in formulas_list:
                    if code not in values or not all(k in values for k in parts):
                        continue
                    formula, passed = compare(code,op,parts,values)
                    if added := additional_lines(form,code,parts,values):
                        extra.update(added)
                        passed = None
                    if code=="118" and op=="sum" and passed is None and all(values[k] is not None for k in [code,*parts]):
                        notes.append("Форма и п. 38.10 дают разные выводы по строке 118. Сверьте строки 003, 005 и 007.")
                    if formula not in results:
                        case=finance_case(form,code,op,parts)
                        results[formula]=dict(formula=formula,passed=0,failed=0,unknown=0,
                            property_id=case["property_id"],title=case["property"]["title"],method=case["method"],
                            clause=case["clause"],review=case["review"],basis=case["basis"])
                    count=results[formula]
                    count["unknown" if passed is None else "passed" if passed else "failed"] += 1
                    failures += passed is False
    missing = (not results or any(r["unknown"] or sum(r[k] for k in ("passed","failed","unknown")) != len(entities)
                                  for r in results.values()))
    if mixed:
        detail = "Сверьте единицы, валюту, вид деятельности и версию отчёта. Разные срезы не объединяются."
    elif duplicate or invalid:
        detail = "Нужны однозначные строки, entity_id, дата и коды без дублей."
    elif changed:
        detail = "Изменился состав отчёта или формулы. Проверь данные и подтверди новый набор формул."
    elif not results:
        detail = "Нет сопоставимых полей или записей на выбранную дату."
    else:
        detail = f"Сопоставлено формул {len(results)} из {len(formulas_list)}. Расхождений {failures}."
        if missing:
            detail += " Неполные значения или изменился состав отчёта."
        problems = [r["formula"] for r in results.values() if r["failed"]]
        if problems:
            detail += " Проверь " + ", ".join(problems[:3])
    if extra:
        detail += " Есть дополнительные строки "+", ".join(sorted(extra))+". Уточните состав итога."
    if notes:
        detail += " "+notes[0]
    diagnostic = {}
    if section_counts["matched"] or section_counts["differed"]:
        diagnostic = {"diagnostic":section_counts}
        detail += (f" Разделы без пары итогов. Совпало {section_counts['matched']}, "
                   f"разошлось {section_counts['differed']}. Равенство опубликованных итогов не проверено.")
    return {**diagnostic,"status":"breach" if failures else "unknown" if missing else "pass",
            "checks":list(results.values()),"breaches":failures,"incomplete":missing,
            "detail":detail,"baseline":fingerprint,"total":len(formulas_list)}


@contextmanager
def _sandbox(profile,table):
    if profile["engine"] != "duckdb" or table not in {s["table"] for s in profile["sheets"]}:
        raise ValueError("Выбери свою витрину из песочницы.")
    with closing(open_sandbox(profile["_sandbox_path"],read_only=True)) as db:
        cursor = db.execute("SELECT * FROM "+quoted(table)+" LIMIT 0")
        fields = [column[0] for column in cursor.description]
        if len(set(k.lower() for k in fields))!=len(fields):
            raise ValueError("Проверьте уникальность заголовков.")
        yield db,fields


def _counts(db,table,column):
    if column is None:
        return Counter()
    expression,params=reporting_scope.expression(column)
    sql=f"SELECT {expression}, count(*) FROM (SELECT {quoted(column)} FROM {quoted(table)} LIMIT {MAX_ROWS+1}) GROUP BY 1"
    counts=Counter(dict(db.execute(sql,params).fetchall()))
    if counts.total()>MAX_ROWS:
        raise ValueError("Проверьте размер отчёта.")
    return counts


def standards(profile,table):
    with _sandbox(profile,table) as (db,fields):
        column=reporting_scope.column(fields)
        return dict(reporting_scope.summary(_counts(db,table,column)),marked=column is not None)


def method_current(spec):
    if spec.get("engine") == "finance" and spec.get("form") == "regulatory":
        from .regulatory_monitor import current
        return current(spec)
    from .internal_calculations import method_current as internal_current
    return internal_current(spec)


def run(profile,table,spec):
    if spec["form"]=="regulatory":
        from .regulatory_monitor import run as regulatory_run
        return regulatory_run(profile,table,spec)
    if spec["form"]=="internal":
        from .internal_calculations import run as reconstruct
        return reconstruct(profile,table,spec)
    standard=reporting_scope.resolve(spec["form"],spec.get("standard"))
    selection=None
    with _sandbox(profile,table) as (db,fields):
        where,params="",[]
        if standard:
            column=reporting_scope.column(fields)
            binding=hashlib.sha256(json.dumps([standard,column,"scope-v1"]).encode()).hexdigest()
            if "baseline" in spec and (spec.get("binding",binding if column is None else None)!=binding):
                return dict(status="unknown",checks=[],incomplete=True,breaches=0,baseline="",total=0,
                            detail=reporting_scope.CHANGE)
            if column is not None:
                if spec.get("standard") is None:
                    raise ValueError("Выберите отдельный стандарт для мониторинга строк.")
                counts=_counts(db,table,column)
                selection=dict(standard=standard,selected=counts[standard],unknown=counts["unknown"],
                               other=counts.total()-counts[standard]-counts["unknown"])
                expression,params=reporting_scope.expression(column)
                where=f" WHERE ({expression})=?"
                params.append(standard)
        records=db.execute(f"SELECT * FROM {quoted(table)}{where} LIMIT {MAX_ROWS+1}",params).fetchall()
    if len(records)>MAX_ROWS:
        raise ValueError("Проверьте размер отчёта.")
    names=[k.lower() for k in fields]
    result=_evaluate((dict(zip(names,row)) for row in records),spec)
    if standard:
        result["binding"]=binding
    if selection:
        result["selection"]=selection
        result["detail"]+=f" Отобрано строк {selection['selected']}, другой стандарт у {selection['other']}."
        if selection["unknown"]:
            result.update(status="unknown",incomplete=True)
            result["detail"]+=f" Не определён стандарт у {selection['unknown']} строк. Сверьте обозначения."
    return result


def _evaluate(rows,spec):
    if spec["form"]=="reporting":
        from . import reporting_rules
        rule=reporting_rules.select(spec["standard"],spec["organization"],spec["link"],spec["day"])
        return reporting_rules.evaluate(rows,rule,spec["day"],baseline=spec.get("baseline"))
    if spec["form"]=="links":
        from . import statement_monitor
        return statement_monitor.evaluate(rows,spec["organization"],spec["link"],spec["day"],baseline=spec.get("baseline"))
    return evaluate(rows,spec["organization"],spec["form"],spec["day"],
                    baseline=spec.get("baseline"), fields=spec.get("fields"), selected=spec.get("selected"))
