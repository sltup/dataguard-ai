"""Independent reconstructions under explicit demonstration policies, never legal decisions.

All money is Decimal. Aggregations are partitioned by entity, reporting date, currency, unit and
version. Raw object identities and explanations with figures are only returned for an owner's view.
"""
from collections import defaultdict, Counter
from datetime import date,timedelta
from decimal import Decimal, localcontext, ROUND_FLOOR, ROUND_HALF_UP
import hashlib
import json
import re

from .finance_controls import amount

CENT=Decimal("0.01")
ZERO=Decimal(0)
ONE=Decimal(1)
BASE=("entity_id","date","currency","unit","version")
OBJECT={"margin":"contract_id","treasury":"tranche_id","credit":"facility_id","ov1":"scope_id"}
SOURCES={
    "margin":("contracts","sales_events","logistics_pool","margin_report"),
    "treasury":("tranches","rates","treasury_events","interest_report"),
    "credit":("facilities","scenario_weights","risk_curves","loss_report"),
    "ov1":("risk_market","risk_methods","risk_other","ov1_report"),
}
TITLES={
    "margin":"Маржа договора после возвратов, ретробонусов и логистики",
    "treasury":"Начисление процентов по траншу с изменением ставки и остатка",
    "credit":"Ожидаемые потери после изменения стадии риска",
    "ov1":"Рыночный и прочие риски при смене формы EBA",
}
CAUSES={
    "gross_weight":"Распределение логистики до вычета возвратов",
    "quantity":"Распределение по количеству вместо массы",
    "sales":"Распределение пропорционально выручке",
    "gross_rebate":"Порог бонуса применён к продажам до вычета возвратов",
    "posting_date":"Использована дата проводки вместо даты валютирования",
    "basis_360":"В знаменателе использованы 360 дней",
    "basis_365":"В знаменателе использованы 365 дней",
    "closing_rate":"Конечная ставка применена за весь месяц",
    "opening_rate":"Начальная ставка применена за весь месяц",
    "prior_horizon":"Сохранился горизонт предыдущей стадии",
    "no_survival":"Не учтена вероятность дожить до начала интервала без дефолта",
    "no_discount":"Пропущено дисконтирование",
    "equal_weights":"Вес каждого сценария принят одинаковым",
    "ov1_previous":"Применена предыдущая схема распределения рисков",
    "ov1_without_0755":"Пропущен перенос по строке 0755",
    "ov1_without_0770":"Пропущен перенос по строке 0770",
}
REVISION="internal-policies-v1"
# The publisher maps four reference dates only. Never extrapolate either
# column to an unreviewed date, even if a newer date has already been seen.
OV1_DATES={"2024-09-30":"C","2024-12-31":"D","2025-03-31":"E","2025-06-30":"F"}
OV1_DIGEST="02e317c9943af2bbea0d11a1b854f99c042dad2567e022568b02e37fe7f359b9"
OV1_SOURCE=("https://www.eba.europa.eu/assets/TE2025/Full_database/883401/"
            "2025_EU-wide_Transparency_exercise_Mapped_templates.xlsx")
# Signed line identifiers build both the displayed formula and its calculation.
# Only the four reviewed reference dates select a mapping.
OV1_FORMS={
    "C 02.00":{"market_rwa":(520,), "standardised_rwa":(530,), "ima_rwa":(580,),
               "other_rwa":(630,690)},
    "C 02.00.a":{"market_rwa":(520,755,770), "standardised_rwa":(530,), "ima_rwa":(580,755),
                 "other_rwa":(630,690,-755,-770)},
}
OV1_BY_DATE={day:("C 02.00.a" if column in ("E","F") else "C 02.00")
             for day,column in OV1_DATES.items()}
LIMIT=50000
REGISTERS={
    "margin":("Договоры и условия бонуса","Продажи и возвраты","Расходы на логистику","Маржа по договорам"),
    "treasury":("Транши и условия начисления","История индекса","Движение денег","Начисления и остатки"),
    "credit":("Договоры и признаки риска","Веса сценариев","Годовые траектории","Движение резерва"),
    "ov1":("База рыночного риска и суммы переноса","Разбивка по подходам",
           "Исходные суммы прочих рисков","Четыре строки сводной формы"),
}
LIMITS={
    "margin":(
        "Один товар на договор. Продажа и связанный с ней возврат входят в один месяц.",
        "Порог ретробонуса включительный. База — выручка после возвратов.",
        "Логистику делим по массе оставшегося товара внутри пула. Остаток копеек распределяем по наибольшим дробным частям, при равенстве — по коду договора."),
    "treasury":(
        "Движение меняет основной долг в начале дня валютирования. Обе даты относятся к этому месяцу.",
        "Дневная ставка равна сумме индекса и спреда, делённой на 360 или 365 по условиям транша.",
        "Интервалы ставок включают начало и исключают конец. Округление один раз за месяц, без капитализации."),
    "credit":(
        "Дефолт задаёт стадию 3. Иначе 30 дней просрочки, наблюдение или удвоение положительной исходной PD задают стадию 2.",
        "Стадия 1 охватывает первый год, стадия 2 — весь срок. Годовые PD условные, потери дисконтируем на конец года по эффективной ставке.",
        "При дефолте берём остаток долга за вычетом приведённой стоимости ожидаемых возвратов с нижней границей ноль. Сумма весов равна единице."),
    "ov1":(
        "Один периметр консолидации на ключ scope_id в каждом регистре. Суммы в единицах одной валюты, до двух знаков после запятой.",
        "Выпуск EBA 2025 охватывает 30.09 и 31.12.2024, 31.03 и 30.06.2025. Для каждой даты берём её столбец на листе RWA OV1.",
        "Рыночный и прочие риски сверяются отдельно. Строки по подходам входят в раскрытие и не прибавляются к общему итогу."),
}


def revision(case,day):
    if case!="ov1":
        return REVISION
    form=OV1_BY_DATE.get(day)
    if not form:
        return "EBA TE2025 · дата вне выпуска"
    return f"EBA TE2025 · {form} · v1"


def _ov1_formula(lines):
    return "".join((" − " if n<0 else " + " if i else "")+f"{abs(n):04d}" for i,n in enumerate(lines))


def policy(case,day=None):
    data=dict(summary=TITLES[case],revision=revision(case,day),limits=LIMITS[case],
              causes={k:v for k,v in CAUSES.items() if k.startswith("ov1_")==(case=="ov1")},
              registers=dict(zip(SOURCES[case],REGISTERS[case],strict=True)))
    if case=="ov1":
        data["mappings"]=[dict(form=form,selected=form==OV1_BY_DATE.get(day),
            dates=[d for d,active in OV1_BY_DATE.items() if form==active],
            formulas={key:_ov1_formula(lines) for key,lines in mapping.items()})
            for form,mapping in OV1_FORMS.items()]
    if case=="ov1" and day in OV1_DATES:
        column=OV1_DATES[day]
        data["source"]=dict(url=OV1_SOURCE,digest=OV1_DIGEST,
                            locator=f"RWA OV1 · {column}18–{column}20, {column}27 · примечание B33")
    return data


def method_snapshot(case,day):
    """Only public definitions selected by the server, no sheet names or cell values."""
    data=policy(case,day)
    card={"summary":data["summary"],"revision":data["revision"],"limits":list(data["limits"])}
    for form in data.get("mappings",()):
        if form["selected"]:
            card.update(formulas=form["formulas"],source=data["source"])
    return card


def method_current(spec):
    if spec.get("engine")!="finance" or spec.get("form")!="internal":
        return True
    # Legacy approvals have no recorded method. Require review, never backfill history.
    return spec.get("link") in SOURCES and spec.get("method")==method_snapshot(spec["link"],spec["day"])


class Incomplete(ValueError):
    """Only fixed guidance, safe to show in a monitoring notification."""


def need(test,message):
    if not test:
        raise Incomplete(message)


def num(row,key,low=None,high=None,*,note="Проверьте заполнение, диапазон и точность числовых полей."):
    x=amount(row.get(key))
    need(x is not None and x.adjusted()<20 and x.as_tuple().exponent>=-12 and
         (low is None or x>=low) and (high is None or x<=high),note)
    return x


def integer(row,key,low,high):
    n=num(row,key,low,high)
    need(n==int(n),"Для периода, признака или стадии нужно целое число.")
    return int(n)


def flag(row,key):
    return bool(integer(row,key,0,1))


def code(row,key):
    v=row.get(key)
    need((type(v) in (str,int)) and 0<len(str(v).strip())<=160 and not re.search(r"[\x00-\x1f]",str(v)),
         "Проверьте ключ объекта и его связь с регистром.")
    return str(v).strip()


def stamp(row,key):
    raw=str(row.get(key))
    try:
        result=date.fromisoformat(raw)
    except ValueError:
        raise Incomplete("Проверьте дату операции или интервал действия.") from None
    need(result.isoformat()==raw,"Нужна календарная дата в формате ГГГГ-ММ-ДД.")
    return result


def unique(rows,*keys):
    data={}
    for row in rows:
        key=tuple(code(row,k) for k in keys)
        key=key[0] if len(key)==1 else key
        need(key not in data,"Повторяется ключ документа, ставки, объекта или версии сценария. Проверьте дубли.")
        data[key]=row
    return data


def money(x):
    return Decimal(x).quantize(CENT,rounding=ROUND_HALF_UP)


def fmt(x):
    return format(money(x),"f")


def recorded(row,key):
    n=num(row,key)
    need(n==money(n),"В опубликованной сумме больше двух знаков после запятой.")
    return n


def explain(reported,expected,alternatives):
    """Only exact matches at the declared precision. Do not rank merely close fixes."""
    causes=sorted(name for name,v in alternatives.items()
                  if money(v)==money(reported) and money(reported)!=money(expected))
    return dict(causes=causes,ambiguous=len(causes)>1,automatic=False)


def finding(key,actual,expected,models,components,steps,review,*,visible,extra=(),**kwargs):
    deviations=list(extra)
    if money(actual)!=money(expected):
        deviations.append("target")
    return dict(object=key,expected=fmt(expected),reported=fmt(actual),gap=fmt(actual-expected),
                components={k:fmt(x) for k,x in components.items()},steps=steps,review=review,
                alternative_totals={key:fmt(value) for key,value in models.items()},
                visible=bool(visible),different=bool(deviations or not visible),deviations=deviations,
                **explain(actual,expected,models),**kwargs)


def allocate(pool,weights):
    """Largest remainder in cents. Tie-break by the stable contract key, never by row order."""
    total=sum(weights.values(),ZERO)
    need(total>0 and all(v>=0 for v in weights.values()) and pool>=0 and pool==money(pool),
         "Проверьте сумму пула и базу распределения по договорам.")
    raw={k:pool*100*v/total for k,v in weights.items()}
    cents={k:n.to_integral_value(rounding=ROUND_FLOOR) for k,n in raw.items()}
    remaining=int(pool*100-sum(cents.values()))
    keys=sorted(raw,key=lambda k:(-(raw[k]-cents[k]),k))
    need(0<=remaining<=len(keys),"Не удалось сохранить точность при распределении.")
    for key in keys[:remaining]:
        cents[key]+=1
    return {k:x*CENT for k,x in cents.items()}


def _margin(rows,start,end):
    contracts=unique(rows["contracts"],"contract_id")
    report=unique(rows["margin_report"],"contract_id")
    pools=unique(rows["logistics_pool"],"pool_id")
    events=unique(rows["sales_events"],"event_id")
    need(contracts.keys()==report.keys() and set(pools)=={code(c,"pool_id") for c in contracts.values()},
         "Сверьте договоры, пулы расходов и строки отчёта. Нельзя распределять сумму на часть договоров.")
    sales=Counter()
    returns=Counter()
    returned=Counter()
    for e in events.values():
        k=code(e,"contract_id")
        kind=code(e,"kind")
        qty=num(e,"quantity",0)
        when=stamp(e,"event_date")
        need(k in contracts and kind in ("sale","return") and qty>0 and start<=when<end,
             "Сверьте договор, дату и положительное количество в реализации или возврате.")
        if kind=="sale":
            sales[k]+=qty
            continue
        ref=code(e,"sale_ref")
        base=events.get(ref)
        returned[ref]+=qty
        need(base and base.get("kind")=="sale" and code(base,"contract_id")==k and
             stamp(base,"event_date")<=when and returned[ref]<=num(base,"quantity",0),
             "Возврат должен ссылаться на предшествующую продажу этого договора в периоде и не превышать её объём.")
        returns[k]+=qty
    batch=defaultdict(list)
    amounts={}
    for k,c in contracts.items():
        need(sales[k]>0,"Для каждого договора нужна реализация в выбранном месяце.")
        q=sales[k]-returns[k]
        weight=num(c,"kg",0)
        price=num(c,"price",0)
        cost=num(c,"unit_cost",0)
        limit=num(c,"rebate_threshold",0)
        rate=num(c,"rebate_rate",0,1)
        need(weight>0,"Для каждой товарной позиции нужна положительная масса.")
        revenue=money(q*price)
        costs=money(q*cost)
        amounts[k]=dict(net_sales=revenue,goods_cost=costs,rebate=money(rate*revenue) if revenue>=limit else ZERO,
                        gross_rebate=money(rate*revenue) if sales[k]*price>=limit else ZERO,
                        gross_weight=weight*sales[k],net_weight=weight*q,quantity=q,sales=revenue)
        batch[code(c,"pool_id")].append(k)
    output=[]
    for group,keys in sorted(batch.items()):
        pool=num(pools[group],"expense",0,note="Нет надёжной суммы логистических расходов по пулу.")
        options={}
        for field in ("gross_weight","quantity","sales","net_weight"):
            weights={k:amounts[k][field] for k in keys}
            if field=="net_weight" or sum(weights.values())>0:
                options[field]=allocate(pool,weights)
        booked={k:recorded(report[k],"logistics") for k in keys}
        pool_ok=sum(booked.values())==pool
        matching={field for field,values in options.items() if values==booked}
        gross_kg=sum(amounts[k]["gross_weight"] for k in keys)
        net_kg=sum(amounts[k]["net_weight"] for k in keys)
        for k in sorted(keys):
            a=amounts[k]
            net=a["net_sales"]-a["goods_cost"]
            base=net-a["rebate"]
            expected=base-options["net_weight"][k]
            parts={field:a[field] for field in ("net_sales","goods_cost","rebate")}
            parts["logistics"]=options["net_weight"][k]
            declared={field:recorded(report[k],field) for field in parts}
            actual=recorded(report[k],"margin")
            visible=pool_ok and actual==declared["net_sales"]-declared["goods_cost"]-declared["rebate"]-booked[k]
            reliable=visible and declared["net_sales"]==a["net_sales"] and declared["goods_cost"]==a["goods_cost"]
            alternatives={field:base-options[field][k] for field in sorted(matching)
                          if field!="net_weight" and reliable and declared["rebate"]==a["rebate"]}
            if declared["rebate"]==a["gross_rebate"] and "net_weight" in matching and reliable:
                alternatives["gross_rebate"]=net-a["gross_rebate"]-booked[k]
            output.append(finding(k,actual,expected,alternatives,parts,
                ["Привязать возвраты к продажам","Проверить порог ретробонуса после возвратов",
                 "Распределить пул по чистой массе с сохранением копеек","Пересчитать маржу по договору"],
                "Сверьте документы возврата и дату фиксации базы распределения. "
                "Проверьте расчёт по всем договорам пула до повторного закрытия.",
                visible=visible,extra=[name for name in parts if parts[name]!=declared[name]],
                drivers=dict(gross_kg=str(a["gross_weight"]),net_kg=str(a["net_weight"]),
                             pool_gross_kg=str(gross_kg),pool_net_kg=str(net_kg),
                             before_returns=fmt(options["gross_weight"][k]),
                             allocated=fmt(booked[k]),pool=fmt(pool))))
    return output


def _treasury(rows,start,end):
    tranches=unique(rows["tranches"],"tranche_id")
    report=unique(rows["interest_report"],"tranche_id")
    payments=unique(rows["treasury_events"],"event_id")
    need(tranches.keys()==report.keys(),"Сверьте состав траншей в реестре и начислениях.")
    indexes={code(t,"index_id") for t in tranches.values()}
    schedule=defaultdict(list)
    for row in rows["rates"]:
        name=code(row,"index_id")
        left,right=stamp(row,"valid_from"),stamp(row,"valid_to")
        need(name in indexes and left<right,"Проверьте код ставки и направление интервала.")
        rate=num(row,"annual_rate",-1,3,note="Проверьте ставку для каждого интервала месяца.")
        if left<end and right>start:
            schedule[name].append((max(start,left),min(end,right),rate))
    for name in indexes:
        pos=start
        for left,right,_ in sorted(schedule[name]):
            need(pos==left,"Обнаружен пропуск или пересечение интервалов ставок. Сверьте начало действия.")
            pos=right
        need(pos==end,"Ставка не покрывает весь отчётный месяц.")
    movements=defaultdict(list)
    paid=Counter()
    for p in payments.values():
        k,kind=code(p,"tranche_id"),code(p,"kind")
        principal=num(p,"amount",0)
        value,posted=stamp(p,"value_date"),stamp(p,"posting_date")
        need(k in tranches and kind in ("draw","repayment","interest") and principal>0 and
             start<=value<end and start<=posted<end,
             "Сверьте транш и даты движения. Пограничные операции требуют отдельной сверки с соседним периодом.")
        if kind=="interest":
            paid[k]+=principal
        else:
            movements[k].append((value,posted,principal if kind=="draw" else -principal))
    output=[]
    for k,t in sorted(tranches.items()):
        basis=integer(t,"day_basis",360,365)
        need(basis in (360,365),"Для этой методики доступны фиксированные базы 360 и 365 дней.")
        spread=num(t,"spread",-1,1)
        opening=num(t,"opening",0)
        accrued=num(t,"interest_open")
        rates=sorted(schedule[code(t,"index_id")])
        def calculate(*,posting=False,fixed=None,divide=basis):
            changes=Counter()
            for value,post,change in movements[k]:
                changes[post if posting else value]+=change
            points=sorted(set(changes)|{a for a,_,_ in rates}|{end})
            total=ZERO
            principal=opening
            segments=[]
            for left,right in zip(points,points[1:]):
                principal+=changes[left]
                need(principal>=0,"Погашение больше остатка транша. Проверьте сумму и дату валютирования.")
                index=fixed if fixed is not None else next(r for a,b,r in rates if a<=left<b)
                days=(right-left).days
                part=principal*(index+spread)*days/divide
                total+=part
                segments.append(dict(start=left.isoformat(),until=right.isoformat(),days=days,
                                     principal=fmt(principal),rate=str(index+spread),interest=fmt(part)))
            return money(total),principal,segments
        expected,closing,segments=calculate()
        other=360 if basis==365 else 365
        models={"basis_"+str(other):calculate(divide=other)[0],
                "closing_rate":calculate(fixed=rates[-1][-1])[0],"opening_rate":calculate(fixed=rates[0][-1])[0]}
        effect=[]
        try:
            models["posting_date"]=calculate(posting=True)[0]
            changes=Counter()
            for value,post,change in movements[k]:
                changes[post]+=change
                changes[value]-=change
            points=sorted(set(changes)|{a for a,_,_ in rates}|{end})
            delta=ZERO
            for left,right in zip(points,points[1:]):
                delta+=changes[left]
                if delta:
                    days=(right-left).days
                    rate=next(r for a,b,r in rates if a<=left<b)+spread
                    effect.append(dict(start=left.isoformat(),until=right.isoformat(),days=days,
                                       principal_delta=fmt(delta),interest_delta=fmt(delta*rate*days/basis)))
        except Incomplete:
            pass  # An impossible counterfactual is not a candidate.
        published=report[k]
        actual=recorded(published,"accrual")
        due=recorded(published,"interest_close")
        principal=recorded(published,"principal_close")
        visible=principal==closing and due==money(accrued+actual-paid[k])
        flags=[]
        if principal!=closing: flags.append("principal_close")
        if due!=money(accrued+expected-paid[k]): flags.append("interest_close")
        output.append(finding(k,actual,expected,models if visible else {},
            dict(principal_close=closing,interest_close=accrued+expected-paid[k],paid=paid[k]),
            ["Установить даты смены ставки и остатка","Рассчитать проценты за каждый интервал",
             "Округлить один раз за месяц","Сверить оплату и задолженность по процентам"],
            "Сопоставьте дату валютирования с датой проводки. Проверьте договорную базу дней и историю индекса.",
            visible=visible,extra=flags,segments=segments,basis=basis,posting_effect=effect))
    return output


def _credit(rows,start,end):
    facilities=unique(rows["facilities"],"facility_id")
    report=unique(rows["loss_report"],"facility_id")
    weights={key:num(row,"weight",0,1) for key,row in unique(rows["scenario_weights"],"scenario").items()}
    need(1<=len(weights)<=32 and sum(weights.values())==1 and min(weights.values())>0,
         "Проверьте веса сценариев. Сумма должна быть единицей без пересчёта пропорций.")
    need(facilities.keys()==report.keys(),"Сверьте состав договоров в реестре и отчёте резервов.")
    curves=unique(rows["risk_curves"],"facility_id","scenario","year")
    need(all(k in facilities and scenario in weights for k,scenario,_ in curves),
         "В кривых найден неизвестный договор или сценарий.")
    output=[]
    used=0
    for k,f in sorted(facilities.items()):
        original=num(f,"pd_orig",0,1)
        today=num(f,"pd_now",0,1)
        dpd=integer(f,"days_past_due",0,36500)
        watch=flag(f,"watchlist")
        default=flag(f,"defaulted")
        flags=["default"] if default else [label for label,flagged in (
            ("dpd",dpd>=30),("watchlist",watch),("pd",original>0 and today>=2*original)) if flagged]
        stage=3 if default else 2 if flags else 1
        previous=integer(f,"opening_stage",1,3)
        rate=num(f,"eir",0,3)
        gross=num(f,"gross_exposure",0)
        term=integer(f,"years",1,40)
        opening=num(f,"allowance_open",0)
        parts=Counter()
        scenarios=[]
        weighted=flat=naive=undiscounted=ZERO
        for scenario,w in sorted(weights.items()):
            survival=ONE
            value=ZERO
            outside=ZERO
            for y in range(1,term+1):
                row=curves.get((k,scenario,str(y)))
                need(row is not None,"Для каждого сценария нужна полная годовая траектория без пропущенных лет.")
                used+=1
                discount=(ONE+rate)**y
                if default:
                    recovery=num(row,"recoveries",0,note="Проверьте ожидаемые поступления по дефолтному договору.")
                    value+=recovery/discount
                    undiscounted+=w*recovery
                else:
                    pd=num(row,"pd",0,1,note="Проверьте условную вероятность дефолта по году и сценарию.")
                    lgd=num(row,"lgd",0,1,note="Проверьте долю потерь в каждом сценарии.")
                    ead=num(row,"ead",0)
                    conditional=ead*pd*lgd
                    marginal=conditional*survival
                    parts["year_"+str(y)]+=w*marginal/discount
                    if y>1:
                        outside+=marginal/discount
                    if stage==2 or y==1:
                        value+=marginal/discount
                        naive+=w*conditional/discount
                        undiscounted+=w*marginal
                    survival*=ONE-pd
            weighted+=w*value
            flat+=value/len(weights)
            scenarios.append(dict(scenario=scenario,weight=str(w),discounted=fmt(value),
                                  outside_first_year=None if default else fmt(outside),contribution=fmt(w*value)))
        if default:
            expected=max(ZERO,gross-weighted)
            components={"present_recoveries":weighted,"gross_exposure":gross}
            models={"no_discount":max(ZERO,gross-undiscounted),"equal_weights":max(ZERO,gross-flat)}
        else:
            expected=weighted
            components={**parts,"without_survival":naive}
            models={"no_survival":naive,"no_discount":undiscounted,"equal_weights":flat}
            if previous!=stage and previous!=3:
                models["prior_horizon"]=parts["year_1"] if previous==1 else sum(parts.values())
        published=report[k]
        reported_stage=integer(published,"stage",1,3)
        charge=recorded(published,"net_charge")
        released=num(published,"written_off",0)
        actual=recorded(published,"allowance")
        visible=actual==money(opening+charge-released)
        output.append(finding(k,actual,money(expected),models if visible else {},components,
            ["Определить стадию по внутренним признакам риска",
             "Дисконтировать ожидаемые поступления" if default else "Перевести условные PD в вероятности по интервалам",
             "Применить веса сценариев и округлить итог","Сопоставить результат с движением резерва"],
            "Проверьте дату смены стадии и горизонт в расчётном задании. Сверьте период кривых, веса и ставку.",
            visible=visible,extra=["stage"] if stage!=reported_stage else [],stage=stage,
            reported_stage=reported_stage,previous_stage=previous,stage_drivers=flags,scenarios=scenarios))
    need(used==len(curves),"Проверьте период кривых. Есть лишние годы или неоднозначные ключи.")
    return output


def _ov1(rows,start,end):
    """Reconstruct RWA OV1 lines 18, 19, 20, 27, not a limit or a legal conclusion."""
    market,methods,other,report=(rows[role][0] for role in SOURCES["ov1"])
    form=OV1_BY_DATE[stamp(report,"date").isoformat()]
    revised=form=="C 02.00.a"
    values={520:recorded(market,"r0520"),530:recorded(methods,"r0530"),580:recorded(methods,"r0580"),
            630:recorded(other,"r0630"),690:recorded(other,"r0690")}
    base,rest=values[520],values[630]+values[690]

    def transfer(key):
        note=f"Проверьте строку {key[1:]} в risk_market. Нужна сумма с точностью до двух знаков. Пропуск нельзя заменить нулём."
        value=num(market,key,note=note)
        need(money(value)==value,note)
        return value

    if revised:
        values[755],values[770]=transfer("r0755"),transfer("r0770")
    fields=tuple(OV1_FORMS[form])
    actual=tuple(recorded(report,key) for key in fields)
    def project(mapping,exclude=None):
        return tuple(sum((values[n] if n>0 else -values[-n]) for n in OV1_FORMS[mapping][key]
                         if abs(n)!=exclude) for key in fields)
    expected=project(form)
    # A match on market RWA alone cannot explain a compensating movement.
    # Compare every figure, including the independent breakdown by approach.
    candidates={"ov1_previous":project("C 02.00"),"ov1_without_0755":project(form,755),
                "ov1_without_0770":project(form,770)} if revised else {}
    matches={name:v[0] for name,v in candidates.items() if v==actual and v!=expected}
    pairs=list(zip(fields,actual,expected,strict=True))
    combined=actual[0]+actual[3]
    bridge=[dict(field=k,reported=fmt(v),expected=fmt(w),gap=fmt(v-w))
            for k,v,w in [*pairs,("combined",combined,base+rest)]]
    steps=(["К 0520 прибавить 0755 и 0770. По внутренним моделям к 0580 прибавить только 0755.",
            "Из суммы 0630 и 0690 вычесть 0755 и 0770."] if revised else
           ["Берём 0520 и 0580 без переноса. Прочие риски равны сумме 0630 и 0690."])
    steps.append("Для стандартного подхода берём 0530. Строки по подходам повторно к риску не прибавляем.")
    components={f"r{n:04d}":value for n,value in values.items()}
    review=("Сверьте перенос 0755 и 0770 и формулу внутренних моделей. Проверьте столбец отчётной даты в RWA OV1."
            if revised else "Сверьте 0520, 0530, 0580 и сумму 0630 с 0690 по форме за 2024 год.")
    return [finding(code(report,"scope_id"),actual[0],expected[0],matches,components,steps,review,
                    visible=combined==base+rest,extra=[k for k,v,w in pairs[1:] if v!=w],bridge=bridge)]


def _partitions(case,rows,start,end):
    """Partition only after verifying ownership of every child in the whole ledger.

    A pool has one shared denominator. A tranche and a facility are independent
    once the common rate calendar and scenario set have been identified.
    """
    main,second,third,report=SOURCES[case]
    key=OBJECT[case]
    master=unique(rows[main],key)
    booked=unique(rows[report],key)
    need(master.keys()==booked.keys(),"Сверьте состав объектов в реестре и итоговом отчёте.")
    membership={k:code(r,"pool_id") if case=="margin" else k for k,r in master.items()}
    groups=defaultdict(lambda:{role:[] for role in SOURCES[case]})
    for k,bucket in sorted(membership.items()):
        groups[bucket][main].append(master[k])
        groups[bucket][report].append(booked[k])
    if case=="ov1":
        for role in (second,third):
            registers=unique(rows[role],key)
            need(registers.keys()==master.keys(),"Сверьте ключи периметра во всех регистрах риска.")
            for k,r in registers.items():
                groups[k][role].append(r)
        return groups.values()
    related=second if case=="margin" else third
    if case!="credit":
        unique(rows[related],"event_id")
    for row in rows[related]:
        k=code(row,key)
        need(k in master,"В регистре есть операция или кривая без соответствующего договора.")
        groups[membership[k]][related].append(row)
    if case=="margin":
        pools=unique(rows[third],"pool_id")
        need(pools.keys()==groups.keys(),"Сверьте состав пулов логистики и договоров.")
        for k,r in pools.items():
            groups[k][third].append(r)
    elif case=="treasury":
        indexes={code(t,"index_id") for t in master.values()}
        schedule=defaultdict(list)
        for row in rows[second]:
            name=code(row,"index_id")
            left,right=stamp(row,"valid_from"),stamp(row,"valid_to")
            need(name in indexes and left<right,"Проверьте код ставки и направление интервала.")
            if left<end and right>start:
                schedule[name].append(row)
                need(len(schedule[name])<=(end-start).days,"Проверьте пересечения интервалов ставок.")
        for k,r in master.items():
            groups[k][second]=schedule[code(r,"index_id")]
    else:
        weights=unique(rows[second],"scenario")
        need(len(weights)<=32 and all(code(r,"scenario") in weights for r in rows[third]),
             "В кривых найден неизвестный сценарий или превышен лимит сценариев.")
        for g in groups.values():
            g[second]=rows[second]
    return groups.values()


def evaluate(case,tables,day,*,include_rows=False,baseline=None):
    if case not in SOURCES:
        raise ValueError("Выберите методику расчёта.")
    try:
        last=date.fromisoformat(day)
    except (TypeError,ValueError):
        raise ValueError("Нужен последний календарный день месяца.") from None
    if last.isoformat()!=day or last==date.max or (last+timedelta(days=1)).day!=1:
        raise ValueError("Нужен последний календарный день месяца.")
    start=last.replace(day=1)
    end=last+timedelta(days=1)
    roles=SOURCES[case]
    groups=defaultdict(lambda:defaultdict(list))
    notes=[]
    result=[]
    preview={True:[],False:[]}
    identity=[]
    def record(note):
        if note not in notes:
            notes.append(note)
    try:
        need(case!="ov1" or day in OV1_DATES,
             "В выпуске EBA есть только четыре даты. Выберите 30.09 или 31.12.2024, 31.03 или 30.06.2025.")
        need(all(role in tables for role in roles),"Для расчёта нужны все четыре регистра выбранной методики.")
        need(sum(len(tables[role]) for role in roles)<=LIMIT,"Слишком много строк для одного среза.")
        for role in roles:
            for row in tables[role]:
                if stamp(row,"date")!=last:
                    continue
                group=tuple(code(row,k) for k in BASE if k!="date")
                need(re.fullmatch("[A-Z]{3}",group[1]) and (group[2]=="units" or group[2]=="rubles" and group[1]=="RUB"),
                     "Нужны целые денежные единицы с явной валютой и версией.")
                groups[group][role].append(row)
        need(groups,"Нет регистров за выбранный месяц.")
    except Incomplete as exc:
        record(str(exc))
        groups.clear()
    method={"margin":_margin,"treasury":_treasury,"credit":_credit,"ov1":_ov1}[case]
    with localcontext() as ctx:
        ctx.prec=96
        for dims,rows in sorted(groups.items()):
            try:
                need(set(roles)==set(rows),"Не все регистры относятся к одной организации, валюте, версии и дате.")
                for part in _partitions(case,rows,start,end):
                    identity.extend((*dims,code(item,OBJECT[case])) for item in part[roles[0]])
                    try:
                        observations=method(part,start,end)
                    except Incomplete as exc:
                        record(str(exc))
                        continue
                    for row in observations:
                        if include_rows and len(preview[row["different"]])<50:
                            row.update(entity=dims[0],currency=dims[1],unit=dims[2],version=dims[3])
                            preview[row["different"]].append(row)
                        result.append({k:row[k] for k in ("different","visible","causes","ambiguous")})
            except Incomplete as exc:
                record(str(exc))
    procedure=[revision(case,day),OV1_DIGEST,OV1_FORMS.get(OV1_BY_DATE.get(day))] if case=="ov1" else REVISION
    digest=hashlib.sha256(json.dumps([procedure,case,day,sorted(identity)],ensure_ascii=False).encode()).hexdigest()
    if baseline is not None and digest!=baseline:
        record("Изменился состав объектов, версия, период или методика. Проверьте состав и подтвердите новый срез.")
        result=[]
    failed=sum(r["different"] for r in result)
    visible="different" if any(not r["visible"] for r in result) else "unknown" if notes else "match"
    guesses=Counter(c for r in result for c in r["causes"])
    details=[f"Сопоставлено объектов {len(result)}. Расхождений {failed}."]
    if visible=="match" and failed:
        details.append("Контрольные итоги совпали, расхождение найдено внутри расчёта.")
    for name,n in sorted(guesses.items()):
        details.append(f"Гипотеза «{CAUSES[name]}» воспроизводит сумму в отчёте. Совпадений — {n}.")
    if any(r["ambiguous"] for r in result):
        details.append("Несколько вариантов дают ту же сумму. Требуется сверка исходных условий.")
    details.extend(notes)
    data=dict(status="breach" if failed else "unknown" if notes else "pass",incomplete=bool(notes),
              visible_totals=visible,baseline=digest,breaches=failed,differences=failed,rounding=0,total=len(result),
              checks=[dict(formula=TITLES[case],passed=len(result)-failed,failed=failed,
                           differences=failed,rounding=0,unknown=len(notes))] if result else [],
              detail=" ".join(details),causes=dict(sorted(guesses.items())))
    if include_rows:
        data["rows"]=(preview[True]+preview[False])[:50] if result else []
        data["truncated"]=len(result)>len(data["rows"])
    return data


def run(profile,table,spec,*,include_rows=False):
    """One local read-only snapshot. Workbook names and projected fields are allowlisted."""
    from .excel_source import MAX_CELLS,quoted
    from .finance_controls import _sandbox
    from .internal_examples import tables
    case=spec["link"]
    if case not in SOURCES or table!=SOURCES[case][-1]:
        raise ValueError("Выберите итоговый лист для выбранного расчёта.")
    if not method_current(spec):
        return dict(status="unknown",incomplete=True,differences=0,rounding=0,checks=[],total=0,
                    detail="Нужно подтвердить методику. Откройте расчёт за эту дату и сверьте редакции.")
    schema=tables(case,"normal")
    available={s["table"] for s in profile.get("sheets",())}
    remaining=LIMIT
    cells=MAX_CELLS
    data={}
    with _sandbox(profile,table) as (db,_):
        for role in SOURCES[case]:
            if role not in available:
                continue
            name=quoted(role)
            fields=[c[0].lower() for c in db.execute(f"SELECT * FROM {name} LIMIT 0").description]
            if len(set(fields))!=len(fields):
                raise ValueError("Проверьте уникальность заголовков.")
            keys=list(schema[role][0])
            projection=",".join(quoted(k) if k in fields else "NULL" for k in keys)
            bound=min(remaining,cells//len(keys))
            rows=db.execute(f"SELECT {projection} FROM {name} LIMIT {bound+1}").fetchall()
            if len(rows)>bound:
                raise ValueError("Размер регистров превышает лимит песочницы.")
            remaining-=len(rows)
            cells-=len(rows)*len(keys)
            data[role]=[dict(zip(keys,row,strict=True)) for row in rows]
    return evaluate(case,data,spec["day"],include_rows=include_rows,baseline=spec.get("baseline"))


def forecast(profile,plans):
    """Dry run of already approved calculations. Never mutate stored checks or incident state."""
    estimates=[]
    for _,table,raw in plans:
        spec=json.loads(raw)
        case=spec["link"]
        regulatory=spec.get("form")=="regulatory"
        row=dict(case=case,day=spec["day"],summary=spec["summary"] if regulatory else TITLES[case])
        try:
            if regulatory:
                from . import regulatory_monitor
                result=regulatory_monitor.run(profile,table,spec)
                row["regulatory"]=True
                row["differences"]=result.get("differences",int(result["status"]=="breach"))
            else:
                result=run(profile,table,spec)
                row["differences"]=result["differences"]
            row.update({k:result[k] for k in ("status","incomplete","detail")})
        except Exception:
            row.update(status="unknown",incomplete=True,differences=0,
                       detail="Не удалось выполнить пробный расчёт. Проверьте состав листов.")
        estimates.append(row)
    return estimates
