"""Approved calculation templates for annual reports. No expressions are evaluated from data."""
from collections import Counter
from dataclasses import asdict,dataclass
from datetime import date
from decimal import Decimal,localcontext
import hashlib
import json
import re

from . import reporting_scope as scope
from .finance_controls import amount

# These dates delimit the tested implementation, not the lifetime of a standard.
DAYS=("2025-12-31","2026-12-31")
ORDER="Приказ Минфина России от 28.12.2015 № 217н"
ORDER_URL="https://www.consultant.ru/document/cons_doc_LAW_193532/"
IFRS_7_CHANGE="https://www.consultant.ru/document/cons_doc_LAW_550084/ebd442e90eac2b8fe715cf111c875106406f55c3/"
TRANSITION="https://www.garant.ru/products/ipo/prime/doc/413862764/"


@dataclass(frozen=True)
class Source:
    title:str
    order:str
    url:str
    article:str=""
    extra:tuple=()

    @property
    def order_url(self):
        return "https://minfin.gov.ru/ru/document?id_4="+self.article if self.article else ORDER_URL


def international(title,annex,url,*extra):
    return Source(title,f"{ORDER} · приложение № {annex}",url,extra=extra)


FSBU5=Source("ФСБУ 5/2019","Приказ Минфина России от 15.11.2019 № 180н",
             "https://www.consultant.ru/document/cons_doc_LAW_348523/94664814f92ab5767738e1f82211b25bca2b6b82/","133539")
FSBU6=Source("ФСБУ 6/2020","Приказ Минфина России от 17.09.2020 № 204н",
             "https://www.consultant.ru/document/cons_doc_LAW_365338/7a10ceb40ee2ff69499b784259bdb95be4d50832/","133537")
PBU8=Source("ПБУ 8/2010","Приказ Минфина России от 13.12.2010 № 167н",
            "https://www.consultant.ru/document/cons_doc_LAW_110328/7accd7b5f8ad62d25719e69b50edd1ba4a5799d3/","11979")
IAS2=international("МСФО (IAS) 2",2,"https://www.consultant.ru/document/cons_doc_LAW_193531/6c9f72d7050fcdb2cfecad1f726c155a6891bb3e/",
                   "https://www.consultant.ru/document/cons_doc_LAW_193531/94b8dbcebe166f2a7f054973923b3eb88f18ac8d/")
IAS7_FLOW=international("МСФО (IAS) 7",3,"https://www.consultant.ru/document/cons_doc_LAW_193533/adda994603eab7ac9c07c06cc5ed59deb6371190/",
                        "https://www.consultant.ru/document/cons_doc_LAW_193533/5032853cdb76fa1cc197c4486566daf2a7392a00/")
IAS7_AMOUNT=international("МСФО (IAS) 7",3,"https://www.consultant.ru/document/cons_doc_LAW_193533/b384a51753f5bb7f604f3f91afb88083106f246b/",
                          "https://www.consultant.ru/document/cons_doc_LAW_193533/9e0881419b081084abcb57496ede95e95df0f4ea/")
IAS16=international("МСФО (IAS) 16",8,"https://www.consultant.ru/document/cons_doc_LAW_193590/9a3bb88979642cfbed6cb1dddd3035783584094b/",
                    "https://www.consultant.ru/document/cons_doc_LAW_193590/fcb8e7a83044fe3def81a2bab61aecbbd3c9fe1a/")
IAS36=international("МСФО (IAS) 36",23,"https://www.consultant.ru/document/cons_doc_LAW_193674/0d6349d343c0700d25c42844b92e1e4073e6583e/")
IAS37=international("МСФО (IAS) 37",24,"https://www.consultant.ru/document/cons_doc_LAW_193594/9a3bb88979642cfbed6cb1dddd3035783584094b/")
IFRS7=international("МСФО (IFRS) 7",35,"https://www.consultant.ru/document/cons_doc_LAW_193678/c7a6505532d112ac07bef1a8f95c0e7d3f262fa7/")


@dataclass(frozen=True)
class Principle:
    title:str
    statement:str
    title_en:str
    statement_en:str
    product:str
    level:str


PRINCIPLES={
    "inventory":Principle(
        "Оценка запасов с учётом возможной продажи",
        "При применимом методе запасы учитываются по меньшей из себестоимости и чистой стоимости продажи.",
        "Inventory at the lower of cost and net realisable value",
        "Apply the lower of cost and net realisable value to each eligible inventory item.",
        "inventory","Позиция или допустимая группа однородных запасов"),
    "inventory_reserve":Principle(
        "Резерв под обесценение запасов",
        "Резерв покрывает превышение себестоимости запасов над чистой стоимостью продажи и не бывает отрицательным.",
        "Inventory write-down allowance",
        "The allowance equals the excess of cost over net realisable value, floored at zero.",
        "inventory","Позиция или допустимая группа однородных запасов"),
    "equipment":Principle(
        "Балансовая стоимость основных средств",
        "При учёте по затратам балансовая стоимость учитывает накопленную амортизацию и обесценение без двойного вычета.",
        "Carrying amount of property, plant and equipment",
        "Under the cost model deduct accumulated depreciation and impairment from the gross amount exactly once.",
        "fixed_assets","Объект или однородный класс основных средств"),
    "equipment_movement":Principle(
        "Движение основных средств по классам",
        "Поступления, выбытия, амортизация и остальные изменения за период объясняют переход к конечной стоимости класса.",
        "Property, plant and equipment roll-forward",
        "Reconcile opening and closing carrying amounts for each class using disjoint movements.",
        "fixed_assets","Класс основных средств"),
    "provisions":Principle(
        "Движение оценочных обязательств",
        "Конечный остаток объясняется начальным остатком, признанием, использованием, восстановлением и прочими движениями.",
        "Provision roll-forward",
        "Reconcile changes in recognised provisions including utilisation, reversals and discount effects.",
        "provisions","Сопоставимое оценочное обязательство или его вид"),
    "cash_flow":Principle(
        "Изменение денег с учётом курсового эффекта",
        "Изменение денежного остатка объясняется потоками трёх видов деятельности и отдельным курсовым эффектом.",
        "Cash flow reconciliation including exchange rate effects",
        "Opening cash plus the three net flows and the exchange rate effect reconciles to closing cash.",
        "cashflow","Один отчёт о движении денежных средств"),
    "cash_composition":Principle(
        "Сверка состава денег и эквивалентов",
        "Деньги в отчёте о движении сверяются с отчётом о финансовом положении через раскрытые различия состава.",
        "Reconcile cash and cash equivalents across statements",
        "Use documented inclusion and exclusion adjustments when reconciling cash to the statement of financial position.",
        "cashflow","Одна сверка остатков с раскрытием состава денег"),
    "recoverable":Principle(
        "Выбор возмещаемой суммы актива",
        "Если рассчитаны обе оценки, возмещаемая сумма равна большей из ценности использования и справедливой стоимости за вычетом затрат на выбытие.",
        "Recoverable amount and value in use",
        "Where both inputs exist take the higher of value in use and fair value less costs of disposal.",
        "impairment","Актив или единица, генерирующая денежные средства"),
    "loss_allowance":Principle(
        "Движение резерва ожидаемых кредитных убытков",
        "Остатки и изменения резерва сверяются отдельно по классу инструментов и категории ожидаемых потерь.",
        "Expected credit loss allowance reconciliation",
        "Reconcile the loss allowance by financial instrument class and measurement category without offsetting groups.",
        "credit_risk","Класс финансовых инструментов и категория ожидаемых убытков"),
}


@dataclass(frozen=True)
class Rule:
    standard:str
    property:str
    source:Source
    clause:str
    review:str
    amounts:tuple
    values:tuple
    measurement:str=""
    operation:str="sum"

    @property
    def key(self):
        return self.standard+"."+self.property

    @property
    def principle(self):
        return PRINCIPLES[self.property]

    @property
    def fields(self):
        extra=("measurement",) if self.measurement else ("loss_bucket",) if self.property=="loss_allowance" else ()
        return (*[c.lstrip("-") for c in self.amounts],*extra)

    @property
    def expression(self):
        left,*terms=self.amounts
        if self.operation=="min":
            rhs="min(cost, nrv)"
        elif self.operation=="reserve":
            rhs="max(cost − nrv, 0)"
        elif self.operation=="max":
            rhs="max(value_in_use, fair_value_less_costs)"
        else:
            rhs=terms[0]+"".join((" − "+c[1:] if c.startswith("-") else " + "+c) for c in terms[1:])
        return left+" = "+rhs

    @property
    def revision(self):
        return hashlib.sha256(json.dumps([asdict(self),DAYS,"reporting-v1"],sort_keys=True).encode()).hexdigest()


def rule(standard,prop,source,clause,review,terms,example,mode="",operation="sum"):
    return Rule(standard,prop,source,clause,review,tuple(terms.split()),tuple(example),mode,operation)


RULES={r.key:r for r in (
    rule(scope.RSBU,"inventory",FSBU5,"пп. 28–30, 32–35",
         "Для обычных товаров проверьте затраты на завершение и продажу. Отдельно исключите упрощённый учёт по себестоимости, справедливую стоимость и учёт по продажным ценам.",
         "carrying_amount cost nrv",(870,1000,870),"lower_cost_nrv","min"),
    rule(scope.RSBU,"inventory_reserve",FSBU5,"п. 30, пп. 32–35",
         "Сверьте сальдо резерва на дату, включая восстановления. Изменение за период не заменяет остаток.",
         "reserve cost nrv",(130,1000,870),"lower_cost_nrv","reserve"),
    rule(scope.RSBU,"equipment",FSBU6,"п. 25",
         "Проверьте первоначальную стоимость с изменениями. Исключите объекты с иной моделью оценки и двойной учёт обесценения.",
         "carrying_amount original_cost -accum_depreciation -accum_impairment",(6850,10000,3000,150),"cost"),
    rule(scope.RSBU,"provisions",PBU8,"п. 24, подп. а–д",
         "Сверьте движение существенного обязательства. Разделите использование, избыточную часть, проценты и иные документированные изменения.",
         "provision_closing provision_opening recognised -used -released interest other_changes",
         (1330,1100,500,260,50,40,0),"complete_movement"),
    rule(scope.IFRS,"inventory",IAS2,"пп. 2–5, 9",
         "Сначала проверьте сферу IAS 2. Исключите специальные оценки для отдельных производителей и товарных брокеров. Не переносите исключения РСБУ.",
         "carrying_amount cost nrv",(1250,1250,1370),"lower_cost_nrv","min"),
    rule(scope.IFRS,"equipment",IAS16,"пп. 30, 73(d)",
         "Для учёта по затратам выделите накопленную амортизацию отдельно от обесценения. При объединённом раскрытии разбивку не угадываем.",
         "carrying_amount gross_amount -accum_depreciation -accum_impairment",(8400,12000,3300,300),"cost"),
    rule(scope.IFRS,"equipment_movement",IAS16,"п. 73(e)",
         "Сверьте все движения класса со знаком. Продажу, перевод в активы для продажи, обесценение и переоценку учитывайте в непересекающихся группах.",
         "ppe_closing ppe_opening additions disposals combinations revaluation_oci impairment_pl reversals_pl "
         "depreciation_charge translation_fx other_changes",(10820,9200,2600,-300,150,240,-170,50,-860,-100,10),
         "complete_movement"),
    rule(scope.IFRS,"provisions",IAS37,"п. 84(a–e)",
         "Сверьте класс обязательств. Учтите как течение времени, так и изменение ставки дисконтирования. В прочих движениях допустимы только раскрытые суммы.",
         "provision_closing provision_opening recognised -used -released discount_effect other_changes",
         (1320,1100,500,260,50,20,10),"complete_movement"),
    rule(scope.IFRS,"cash_flow",IAS7_FLOW,"пп. 10, 28",
         "Проверьте границы группы и состав денег, включая активы для продажи. Курсовой эффект учитывайте один раз, отдельно от потоков.",
         "cash_closing cash_opening operating_net investing_net financing_net fx_effect",
         (7430,5600,4300,-1900,-620,50)),
    rule(scope.IFRS,"cash_composition",IAS7_AMOUNT,"пп. 8, 45–46",
         "Сверьте раскрытие. Вычитаются только документированные исключения и овердрафты до востребования, являющиеся частью управления деньгами. Не подбирайте поправку по разнице.",
         "cash_closing position_cash other_equivalents -excluded_cash -qualifying_overdraft",
         (2850,3000,200,300,50),"documented_bridge"),
    rule(scope.IFRS,"recoverable",IAS36,"пп. 18–19",
         "Сначала проверьте сопоставимость оценок. Один показатель может быть достаточен по IAS 36. Если второй отсутствует, этот способ неприменим.",
         "recoverable value_in_use fair_value_less_costs",(4350,4350,4200),operation="max"),
    rule(scope.IFRS,"loss_allowance",IFRS7,"п. 35H",
         "Сверьте класс и категорию отдельно. Перенос между группами и переоценка риска не должны дублироваться. Проверьте списания и эффект валютного пересчёта.",
         "allowance_closing allowance_opening new_allowance remeasurement transfers -written_off fx_effect other_changes",
         (7900,8100,2200,-900,-1200,400,100,0)),
)}

BUCKETS={"12m","lifetime_sicr","lifetime_impaired","simplified","poci"}
SIGNED={"cash_opening","cash_closing","operating_net","investing_net","financing_net","fx_effect",
        "discount_effect","other_changes","revaluation_oci","translation_fx","transfers","remeasurement",
        "value_in_use","fair_value_less_costs","recoverable","nrv"}
NEGATIVE={"disposals","depreciation_charge","impairment_pl"}


def select(standard,organization,key,day):
    item=RULES.get(key)
    if not item or standard!=item.standard or organization!="commercial" or day not in DAYS:
        raise ValueError("Выберите коммерческую организацию, стандарт и проверку за полный 2025 или 2026 год.")
    return item


def graph_fields(item):
    """Same economic concept can be represented by different disclosures under each regime."""
    from .properties import Property,binding
    names={"original_cost":"gross_amount","interest":"discount_effect"}
    mapping={names.get(name,name):[name] for name in item.fields}
    p=item.principle
    prop=Property("reporting."+item.property,p.title,p.statement,tuple(mapping),
                  p.level+" за один период в одной версии, валюте, единице измерения и периметре.")
    return dict(kind="reporting",standard=item.standard,link=item.key,title=p.title,product=p.product,
                document=item.source.title,order=item.source.order,order_url=item.source.order_url,url=item.source.url,
                extra_urls=list(item.source.extra),expression=item.expression,fields=list(item.fields),
                edition=item.revision,operation=item.operation,signals="review",report_dates=list(DAYS),
                period=["2025-01-01",DAYS[-1]],**binding(prop,mapping,item.expression,item.review,
                   "interpretation",clause=item.clause))


def example(key,*,changed=False,day=DAYS[0]):
    item=RULES[key]
    year=day[:4]
    row=dict(entity_id="demo-group",date=day,period_start=year+"-01-01",
             reporting_standard="РСБУ" if item.standard==scope.RSBU else "МСФО РФ",
             perimeter="separate" if item.standard==scope.RSBU else "consolidated",
             unit="thousands",currency="RUB",version="final")
    if item.principle.product!="cashflow":
        row["item_id"]=item.principle.product+"-01"
    if item.measurement:
        row["measurement"]=item.measurement
    if item.property=="loss_allowance":
        row["loss_bucket"]="12m"
    for field,value in zip(item.fields[:len(item.amounts)],item.values,strict=True):
        row[field]=str(value+40 if changed and field==item.fields[0] else value)
    return row


def cards():
    from .reporting_examples import scenario
    result=[]
    for key,rule in RULES.items():
        src=rule.source
        sample=scenario(key)
        result.append(dict(key=key,standard=rule.standard,organization="commercial",days=list(DAYS),
                           title=rule.principle.title,description=rule.principle.statement,
                           english=rule.principle.title_en,document=src.title,clause=rule.clause,
                           order=src.order,order_url=src.order_url,reference=src.url,other_sources=list(src.extra),
                           formula=rule.expression,example=sample["normal"],review=rule.review,
                           scenario=sample["story"],columns=sample["labels"],target=sample["column"],
                           level=rule.principle.level,measurement=rule.measurement))
    return result


def assess(rule,row):
    """Only explicitly reported amounts. Preserve missing fields, scope exceptions and one-unit gaps."""
    if not scope.compatible([row],rule.standard):
        return "invalid"
    if rule.measurement and row.get("measurement")!=rule.measurement:
        return "review" if row.get("measurement") else "missing"
    if rule.property=="loss_allowance" and row.get("loss_bucket") not in BUCKETS:
        return "review"
    names=rule.fields[:len(rule.amounts)]
    missing=[k for k in names if row.get(k) in (None,"")]
    if missing:
        if rule.operation=="max" and len(missing)==1 and missing[0]!=names[0]:
            return "review"
        return "missing"
    values={k:amount(row[k]) for k in names}
    if any(v is None or k not in SIGNED and (v>0 if k in NEGATIVE else v<0) for k,v in values.items()):
        return "invalid"
    with localcontext() as ctx:
        ctx.prec=96
        target=values[names[0]]
        args=[values[k] for k in names[1:]]
        if values.get("nrv",0)<0 or values.get("excluded_cash",0)>values.get("position_cash",0):
            return "review"
        if rule.operation=="min":
            expected=min(args)
        elif rule.operation=="reserve":
            expected=max(Decimal(0),args[0]-args[1])
        elif rule.operation=="max":
            expected=max(args)
        elif rule.operation=="sum":
            expected=sum(-value if term.startswith("-") else value
                         for term,value in zip(rule.amounts[1:],args,strict=True))
        else:
            raise ValueError("Неизвестный расчёт.")
        gap=abs(expected-target)
        return "within" if gap==0 else "rounding" if gap==1 else "outside"


def _key(value):
    if type(value) not in (int,str):
        return None
    text=str(value).strip()
    return text if 1<=len(text)<=160 else None


def _identity(row,rule,day):
    if str(row.get("period_start"))!=day[:4]+"-01-01":
        return None
    perimeter=row.get("perimeter")
    if perimeter!="separate" and not (rule.standard==scope.IFRS and perimeter=="consolidated"):
        return None
    unit=_key(row.get("unit"))
    currency=_key(row.get("currency","RUB"))
    if not currency or not re.fullmatch("[A-Z]{3}",currency) or unit not in {"rubles","units","thousands","millions"}:
        return None
    if unit=="rubles" and currency!="RUB":
        return None
    values=[row.get("entity_id"),perimeter,unit,currency,row.get("version","one")]
    if rule.principle.product!="cashflow":
        values.append(row.get("item_id"))
    if rule.property=="loss_allowance":
        values.append(row.get("loss_bucket"))
    result=tuple(map(_key,values))
    return result if all(result) else None


def evaluate(rows,rule,day,*,baseline=None):
    """Bound to one edition and period. No customer fields or amounts in the result."""
    select(rule.standard,"commercial",rule.key,day)
    shape=hashlib.sha256(json.dumps([rule.revision,day]).encode())
    def unknown(message):
        return dict(status="unknown",checks=[],incomplete=True,rounding=0,differences=0,breaches=0,
                    baseline=shape.hexdigest(),total=1,detail=message)
    observed=set()
    counts=Counter()
    for row in rows:
        try:
            stamp=str(row.get("date",""))
            if stamp!=date.fromisoformat(stamp).isoformat():
                raise ValueError
        except ValueError:
            return unknown("Проверьте даты срезов. Для каждой строки нужна календарная дата.")
        if stamp!=day:
            continue
        identity=_identity(row,rule,day)
        if not identity or identity in observed:
            return unknown("Нужен уникальный объект, год с 1 января, валюта, единица измерения и один периметр.")
        observed.add(identity)
        counts[assess(rule,row)]+=1
    if not observed:
        return unknown("Нет записей выбранного стандарта на отчётную дату.")
    for identity in sorted(observed):
        shape.update(json.dumps(identity,ensure_ascii=False).encode())
    if baseline is not None and baseline!=shape.hexdigest():
        return unknown("Состав объектов, версия, единицы, периметр или редакция изменились. Подтвердите новый срез.")
    failures=counts["rounding"]+counts["outside"]
    missing=counts["review"]+counts["missing"]+counts["invalid"]
    incomplete=bool(missing)
    notes=[f"Сопоставлено {counts['within']+failures} из {len(observed)}. Расхождений {failures}."]
    if counts["rounding"]:
        notes.append(f"Возможное округление на единицу отчёта у {counts['rounding']}.")
    if counts["missing"] or counts["invalid"]:
        notes.append("Проверьте поля, знаки, стандарт и точность чисел. Пропуски не заменяются нулём.")
    if counts["review"]:
        notes.append("Проверьте применимость выбранного метода.")
    if failures or missing:
        notes.append(rule.review)
    check=dict(formula=rule.expression,passed=counts["within"],failed=failures,unknown=missing,
               differences=counts["outside"],rounding=counts["rounding"])
    return dict(status="breach" if failures else "unknown" if incomplete else "pass",
                checks=[check],breaches=failures,incomplete=incomplete,baseline=shape.hexdigest(),total=1,
                rounding=counts["rounding"],differences=counts["outside"],review=counts["review"],detail=" ".join(notes))
