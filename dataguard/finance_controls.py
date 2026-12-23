"""Reconcile normalized reporting lines. These are review signals, never findings of law."""

from datetime import date
from decimal import Decimal, localcontext
import hashlib
import json
import re
from contextlib import closing

from .excel_source import MAX_ROWS, open_sandbox, quoted
from .finance_library import DOCUMENTS

FORMS = {
    "balance": ("fsbu", "Бухгалтерский баланс"),
    "profits": ("fsbu", "Финансовые результаты"),
    "flow": ("fsbu", "Движение денежных средств"),
    "f0503737": ("budget", "Исполнение плана ФХД · 0503737"),
    "vat": ("vat", "НДС · раздел 3"),
}
ORGS = {"commercial":"Коммерческая организация", "budget":"Бюджетное учреждение",
        "autonomous":"Автономное учреждение"}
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
        ok = org in ("budget","autonomous") and end.year == 2025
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
        yield "1600","sum",["1700"]
    if form == "vat":
        yield "200","positive",["118","190"]
        yield "210","positive",["190","118"]
        yield "200","exclusive",["210"]
        for code in sorted(set(" ".join(TOTALS["vat"].values()).split()) | {"118","125","190","200","210"}):
            yield code,"rub",[]
    if form == "f0503737":
        for col in "456789":
            yield "450_c"+col,"difference",["010_c"+col,"200_c"+col]
        for line in ("010","200","500","590","591","592","731","732"):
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
    values = [data[k] for k in [code,*parts]]
    if any(v is None for v in values):
        return formula, None
    actual, *operands = values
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


def evaluate(rows, organization, form, day, *, baseline=None):
    perimeter(organization, form, day)
    entities = {}
    duplicate = False
    invalid = False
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
        if "code" in row:
            pairs = [(str(row["code"]).lower().removeprefix("r"), row.get("amount"))]
        else:
            if name in entities:
                duplicate = True
            pairs = [(k[1:],val) for k,val in row.items() if k.startswith("r")]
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
    shape = hashlib.sha256()
    # Existing previews of the cash-flow form used a different set of operands.
    if form == "flow":
        shape.update(json.dumps(formulas_list).encode())
    for name in sorted(entities):
        shape.update(json.dumps([name,sorted(entities[name])]).encode())
    fingerprint = shape.hexdigest()
    changed = baseline is not None and baseline != fingerprint
    if not duplicate and not invalid and not changed:
        with localcontext() as ctx:
            ctx.prec = 84
            for name in sorted(entities):
                values = entities[name]
                for code, op, parts in formulas_list:
                    if code not in values or not all(k in values for k in parts):
                        continue
                    formula, passed = compare(code,op,parts,values)
                    count = results.setdefault(formula,dict(formula=formula,passed=0,failed=0,unknown=0))
                    count["unknown" if passed is None else "passed" if passed else "failed"] += 1
                    failures += passed is False
    missing = (not results or any(r["unknown"] or sum(r[k] for k in ("passed","failed","unknown")) != len(entities)
                                  for r in results.values()))
    if duplicate or invalid:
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
    return {"status":"breach" if failures else "unknown" if missing else "pass",
            "checks":list(results.values()),"breaches":failures,"incomplete":missing,
            "detail":detail,"baseline":fingerprint,"total":len(formulas_list)}


def run(profile, table, spec):
    if profile["engine"] != "duckdb" or table not in {s["table"] for s in profile["sheets"]}:
        raise ValueError("Выбери свою витрину из песочницы.")
    with closing(open_sandbox(profile["_sandbox_path"],read_only=True)) as db:
        cursor = db.execute("SELECT * FROM "+quoted(table)+f" LIMIT {MAX_ROWS+1}")
        fields = [column[0].lower() for column in cursor.description]
        records = cursor.fetchall()
    if len(records)>MAX_ROWS or len(set(fields)) != len(fields):
        raise ValueError("Проверь размер и уникальность заголовков.")
    return evaluate((dict(zip(fields,row)) for row in records),spec["organization"],spec["form"],spec["day"],
                    baseline=spec.get("baseline"))
