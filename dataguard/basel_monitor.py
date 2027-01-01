"""Monitoring contracts for Basel calculations. Equations check arithmetic, not legal eligibility."""
from collections import Counter
from decimal import Decimal as D, localcontext
from functools import lru_cache
import re

from . import basel, basel_arithmetic as ar, basel_catalogue, basel_edition as edition, basel_math
from .basel_metrics import METRICS as CORE_METRICS, flag, nonnegative, positive
from .basel_scenarios import ADDITIONAL
from .excel_source import MAX_CELLS, MAX_ROWS, quoted
from .product_controls import iso_date
from .rule_graph import fingerprint

FAMILIES = {
    "SCO":"Периметр и классификация", "CAP":"Состав капитала", "RBC":"Достаточность капитала",
    "CRE":"Кредитный риск", "MAR":"Рыночный риск", "OPE":"Операционный риск",
    "LEV":"Финансовый рычаг", "LCR":"Ликвидность", "NSF":"Стабильное фондирование",
    "LEX":"Крупные риски", "MGN":"Маржа", "SRP":"Надзорная оценка",
    "DIS":"Раскрытие информации", "BCP":"Основные принципы надзора",
}
METRICS = {**CORE_METRICS, **ADDITIONAL}
GROUPS = {"bis_"+k.lower(): k+" · "+v for k,v in FAMILIES.items()}
BASE = ("entity_id","object_id","date","perimeter","currency","unit","version","applicable","complete","reported")
END = "2028-01-01"  # End of the configured annual review cycle, not an expiry date of a BIS standard.
REVISION = "bis-check-3"
RATIOS = {"cet1","tier1","total","leverage","nsfr","lcr","net_share"}
ROUNDABLE = {"tlac","tlac_before","tlac_after","defaults","movement"}
CVA = {"DIS51-B00039":"reduced", "DIS51-B00057":"full", "DIS51-B00084":"sa"}
EXTRAS = {
    "DIS40-B00053.2":["off_balance_default","cr2_includes_off_balance"],
    "RBC90-B00010":["cap_authorised"],
    "RBC20-B00041":["imm_approved"],
    "RBC20-B00053":["notional_eur_bn","option_available","all_portfolio","hedges_recognised"],
    "OPE25-B00024":["BI","standard_bucket1"],
    **{k:["sole_cva_approach"] for k in CVA},
}
COMMON = ("applicable=1 и complete=1 подтверждают выбор методики и полноту данных. "
          "Укажите единицу денежных сумм ones, thousands, millions или billions. "
          "reported — сверяемый результат. Одна строка на объект и дату.")
EQUATION = "Арифметическая сверка. Коэффициенты в долях, например 0,08 для 8%. Индексы фиксируют один и тот же срез."
SPECIAL = {
    "RBC90-B00001":"Коэффициент выбран по году отчёта. 65% в 2026 и 70% в 2027.",
    "RBC90-B00010":"Только при явном выборе переходного ограничения надзором.",
    "RBC20-B00041":"Нужно одобрение IMM. По каждой калибровке передайте полную сумму из RBC20.6.",
    "RBC20-B00053":"MAR50.9. Суммарный номинал деривативов без центрального клиринга не более "
                     "100 млрд евро. Выбор доступен и действует на весь портфель, хеджирование CVA исключено.",
    "OPE25-B00024":"Только первая группа стандартного режима без учёта внутренних потерь. BI ≤ 1 млрд евро.",
    "DIS40-B00053.2":"Прямое сравнение допустимо только при нулевых внебалансовых дефолтах либо при их включении в CR2.",
    "DIS51-B00039":"Только сокращённый BA-CVA по всему портфелю. sole_cva_approach = reduced.",
    "DIS51-B00057":"Только полный BA-CVA по всему портфелю. sole_cva_approach = full.",
    "DIS51-B00084":"Только SA-CVA по всему портфелю. sole_cva_approach = sa.",
}


def dated_source(card, day):
    if day < edition.EDITION:
        return card["url"], basel.PINNED
    ref = card["clause"].split()[0]
    if card["kind"]=="threshold":
        return edition.locator(ref), edition.PDF
    meta = edition.chapters()[ref[:5]]
    return meta["url"] + ("#"+card["url"].split("#",1)[1] if "#" in card["url"] else ""), edition.PDF


def _card(code, ref, title, expression, inputs, note, *, start, end=END, url=None, mode="metric", **more):
    scope = "bis_"+ref[:3].lower()
    chapter = ref[:5]
    key = f"basel:{scope}:{code}"
    if not url:
        from .basel_evidence import shipped
        url = shipped()["chapters"][chapter]["url"] + "#" + ref[3:]
    if start >= edition.EDITION:
        url = edition.chapters()[chapter]["url"] + "#" + url.partition("#")[2]
    fields = [*BASE,*inputs]
    if len(set(f.casefold() for f in fields))!=len(fields):
        raise ValueError(f"{code}: ambiguous inputs")
    info = dict(kind="basel_math",authority="basel",code=code,scope=scope,title=title,
                document="Basel Framework · BIS",clause=ref,expression=expression,method=expression,
                url=url,fields=fields,review=" ".join((note,COMMON)),valid_from=start,valid_to=end,
                mode=mode,engine=REVISION,**more)
    return key,dict(info,revision=fingerprint(info))


def _fields(program, identifier):
    names = [f.name for f in program.fields if not (identifier=="RBC90-B00001" and f.name=="Alpha_year")]
    return names + [name for name in EXTRAS.get(identifier,[]) if name not in names]


def _mapping(program,identifier):
    mappings = []
    for field in program.fields:
        if field.name == "Alpha_year" and identifier=="RBC90-B00001":
            continue
        if field.axis or field.notation!=field.name:
            extra = " · массив JSON" if field.axis else ""
            mappings.append(field.name+" → "+field.notation+extra)
    return mappings


@lru_cache(maxsize=1)
def catalogue():
    cards, programs, coverage = {}, {}, []
    for name, m in METRICS.items():
        inputs,review=m.inputs.split(),m.review
        if name in RATIOS:
            inputs.append("pct_decimals")
            review += (" В pct_decimals укажите объявленную точность процента от 0 до 12 знаков. "
                       "Разницу до половины единицы последнего разряда передаём на сверку округления.")
        key,card = _card(name,m.ref,m.title,m.formula,inputs,review,
                         start=m.start,operator=m.operator)
        cards[key] = card
    for record in basel_catalogue.catalogue_records():
        if record["kind"] not in ("formula","condition"):
            continue
        ident,ref = record["id"],record["reference"]
        for n,e in enumerate(record["expressions"],1):
            code = ident+"-"+str(n)
            row = dict(id=ident,position=n,ref=ref,formula=e["text"],keys=[])
            coverage.append(row)
            if record["review"]:
                row["reason"]="conflicting_sources"
                continue
            if record["kind"]=="condition":
                row["reason"]="branch_condition"
                continue
            if ident == "RBC20-B00015":
                row["reason"]="post_transition_only"
                continue
            try:
                old = ar.compile_equation(e["tree"])
            except ar.Unresolved as err:
                row["reason"]=str(err)
                continue
            first = max(record["effective"],"2026-01-01")
            versions = [(code,old,e["text"],first,END)]
            if ident in ("DIS51-B00039","DIS51-B00057"):
                # BIS changed this link from RWA (10/a) to capital requirements (10/c).
                new_text = e["text"].replace("OV1_r10_a","OV1_r10_c")
                new = ar.compile_equation(basel_math.expression(new_text)["tree"])
                versions = [(code,old,e["text"],first,edition.EDITION),
                            (code+"-2027",new,new_text,edition.EDITION,END)]
            for version,program,text,start,end in versions:
                notes = [EQUATION, SPECIAL.get(ident,"")]
                if any(f.axis for f in program.fields):
                    notes.append("Ряды внутри группы выровнены по одному ключу и перечислены в порядке суммирования.")
                if ident.startswith(("OPE25-","DIS60-")):
                    notes.append("Для сумм используйте миллиарды евро. При усреднении нужны три полных года.")
                notes.append(" · ".join(_mapping(program,ident)))
                title = record["ru"]
                if len(versions)>1:
                    title += " · " + ("с 2027" if start==edition.EDITION else "до 2027")
                key,card = _card(version,ref,title,text,_fields(program,ident),
                                 " ".join(s for s in notes if s),start=start,end=end,url=record["url"],
                                 mode="equation",output=program.output,record=ident)
                if key in cards:
                    raise ValueError("Duplicate Basel calculation")
                cards[key],programs[version] = card,program
                row["keys"].append(key)
            row["reason"]="arithmetic"
    return cards,programs,coverage


def _inputs(card,row):
    ident = card["record"]
    if ident in CVA:
        ar.require(row["sole_cva_approach"]==CVA[ident])
    if ident=="DIS40-B00053.2":
        included = flag(row["cr2_includes_off_balance"])
        ar.require(nonnegative(row["off_balance_default"])==0 or included)
    if ident=="RBC20-B00041":
        ar.require(flag(row["imm_approved"]))
    if ident=="RBC20-B00053":
        ar.require(nonnegative(row["notional_eur_bn"])<=100 and flag(row["option_available"])
                   and flag(row["all_portfolio"]) and not flag(row["hedges_recognised"]))
        nonnegative(row["RWA_CCR"])
    if ident=="RBC90-B00010":
        ar.require(flag(row["cap_authorised"]))
    if ident=="RBC90-B00001":
        row = dict(row,Alpha_year={"2026":"0.65","2027":"0.70"}[str(row["date"])[:4]])
    if ident.startswith(("OPE25-","DIS60-")):
        ar.require(row["currency"]=="EUR" and row["unit"]=="billions")
        if "BI" in row:
            bi = positive(row["BI"])
            if ident=="OPE25-B00024":
                ar.require(bi<=1 and flag(row["standard_bucket1"]))
        if "Loss_i" in row:
            ar.require(min(ar.vector(row["Loss_i"])) >= 0)
    if ident=="SCO60-009":
        tier=positive(row["Tier1"])
        ar.require(tier/100 <= nonnegative(row["Group2Exposure"]) <= tier/50)
    if ident=="MGN20-001":
        ar.require(nonnegative(row["NGR"])<=1)
        nonnegative(row["IM_gross"])
    if ident.startswith("LCR40-"):
        nonnegative(row["Outflows_30d"])
        nonnegative(row["Inflows_30d"])
    if ident.startswith("CRE31-") and "PD" in row:
        ar.require(0<ar.number(row["PD"])<1)
    if ident=="CRE31-007":
        ar.require(5<=ar.number(row["S"])<=50)
    if ident in ("CRE41-006","CRE44-009"):
        k = ar.number(row["K_A" if ident=="CRE41-006" else "K_IRB"])
        ar.require(0<=ar.number(row["A"])<k<ar.number(row["D"])<=1)
    for name in ("R","W","LGD","ShareFraction","multiplier","H_FX"):
        if name in row and ident.startswith(("CRE31-","CRE41-","CRE52-","CRE60-","CRE22-")):
            ar.require(0<=ar.number(row[name])<=1)
    for name in ("ExposureMeasure","NetOutflows","EAD_total","BIC","EAD","RWA","KM1_r4a_a",
                 "TLAC1_r13","OneYear","Tier1","N_R","T_M"):
        if name in row:
            positive(row[name])
    return row


def expected(card,row):
    with localcontext() as ctx:
        ctx.prec=48
        if card["mode"]=="metric":
            return METRICS[card["code"]].check(row)
        values = _inputs(card,row)
        years = 3 if card["record"].startswith(("OPE25-","DIS60-")) else None
        return catalogue()[1][card["code"]].calculate(values,mean_periods=years)


def _identifier(value):
    ar.require(type(value) in (str,int) and 1<=len(str(value).strip())<=160
               and not re.search(r"[\x00-\x1f]",str(value)))
    return str(value).strip()


def evaluate(card,rows,day):
    """Check all objects in one report slice. Incomplete results cannot clear prior signals."""
    counts=Counter()
    context=set()
    identities=set()
    special=False
    for row in rows:
        try:
            ar.require(str(row["date"]) in (day,day+" 00:00:00"))
            source=tuple(_identifier(row[k]) for k in ("entity_id","perimeter","currency","unit","version"))
            if card["code"] in RATIOS:
                digits=ar.number(row["pct_decimals"])
                ar.require(0<=digits<=12 and digits==int(digits))
                step=D(1).scaleb(-int(digits))
                source += (str(int(digits)),)
            context.add(source)
            object_id=_identifier(row["object_id"])
            if object_id in identities or len(context)>1:
                return missing("Нужен один периметр, одна валюта и версия, уникальный объект на дату.")
            identities.add(object_id)
            ar.require(re.fullmatch(r"[A-Z]{3}",source[2]) and source[3] in ("ones","thousands","millions","billions"))
            ar.require(flag(row["applicable"]) and flag(row["complete"]))
            actual=ar.number(row["reported"])
            if card["code"] in RATIOS:
                with localcontext() as ctx:
                    ctx.prec=48
                    ar.require(actual==actual.quantize(step))
            op=card.get("operator","=")
            if card["code"] in ("limit","conserve"):
                ar.require(actual>=0 and (card["code"]!="conserve" or actual<=100))
            result=expected(card,row)
            if card["code"]=="eve" and result>=15:
                special=True
            with localcontext() as ctx:
                ctx.prec=48
                matches={"=":actual==result,"<=":actual<=result,">=":actual>=result}[op]
                rounded=(not matches and op=="=" and abs(actual-result) <= D("0.000000000001"))
                if not matches and card["code"] in RATIOS:
                    rounded=abs(actual-result)<=step/2
                if not matches and card["code"] in ROUNDABLE and abs(actual-result)<=1:
                    rounded=True
            counts["pass" if matches else "rounding" if rounded else "difference"]+=1
        except (ValueError,TypeError,KeyError,ArithmeticError,OverflowError):
            counts["unknown"]+=1
    if not identities or not (counts["pass"]+counts["rounding"]+counts["difference"]):
        return missing("Проверьте применимость, полноту данных, единицы, диапазоны и состав рядов.")
    failed,rounding,unknown=counts["difference"],counts["rounding"],counts["unknown"]
    result="breach" if failed else "unknown" if unknown else "review" if rounding or special else "pass"
    notes=[f"Совпало {counts['pass']}. Отклонений {failed}. На сверку округления {rounding}. Без оценки {unknown}."]
    if special:
        notes.append("Снижение EVE достигло ориентира 15% капитала первого уровня. Сверьте критерии надзора.")
    signals=["basel_advisory"] if failed or special else []
    if rounding:
        signals.append("report_rounding")
    return dict(status=result, signals=signals, incomplete=bool(unknown), differences=failed, rounding=rounding,
                baseline=fingerprint([sorted(context),sorted(identities)]), detail=" ".join(notes),
                checks=[dict(formula=card["expression"], passed=counts["pass"], failed=failed,
                             rounding=rounding, unknown=unknown,summary=" ".join(notes))])


def missing(detail):
    return dict(status="unknown",incomplete=True,checks=[],signals=[],baseline="",detail=detail)


def run(db,table,columns,card,day):
    names=card["fields"]
    original={s.casefold():s for s in columns}
    expected_names={s.casefold() for s in names}
    if not expected_names<=original.keys() or any(
            re.sub(r"_\d+$","",n) in expected_names and n not in expected_names for n in original):
        return missing("Проверьте названия и уникальность колонок выбранной методики.")
    stamp=iso_date('trim(cast("date" as varchar))')
    limit=min(MAX_ROWS,MAX_CELLS//len(names))
    projection=", ".join(quoted(original[k.casefold()]) for k in names)
    data=db.execute(f"SELECT {projection} FROM {quoted(table)} WHERE {stamp}=CAST(? AS DATE) "
                    f"OR {stamp} IS NULL LIMIT {limit+1}",[day]).fetchall()
    if not data or len(data)>limit or any(str(row[2]) not in (day,day+" 00:00:00") for row in data):
        return missing("Проверьте отчётную дату и состав выгрузки.")
    if card["kind"]=="basel_quality":
        from . import basel_quality
        return basel_quality.evaluate(card,(dict(zip(names,v,strict=True)) for v in data),day)
    if card["kind"]=="basel_restriction":
        from . import basel_restrictions
        return basel_restrictions.evaluate(card,(dict(zip(names,v,strict=True)) for v in data),day)
    if card["kind"]=="basel_principle":
        from . import basel_principles
        return basel_principles.evaluate(card,(dict(zip(names,v,strict=True)) for v in data),day)
    return evaluate(card,(dict(zip(names,v,strict=True)) for v in data),day)
