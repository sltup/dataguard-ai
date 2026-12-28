"""Comparable reporting concepts. Form codes below are edition-specific bindings, not the rule."""
from dataclasses import dataclass
from decimal import Decimal, localcontext

from .finance_controls import amount

CASH_NOTE="https://www.consultant.ru/document/cons_doc_LAW_112417/9036025c0fc9a7e9ce275b134a39a0db63bd6f6a/"
OLD_CODES="https://www.consultant.ru/document/cons_doc_LAW_103394/b990bf4a13bd23fda86e0bba50c462a174c0d123/"
NEW_CODES="https://www.consultant.ru/document/cons_doc_LAW_472684/64841be2c02d6fa0043e4c68d9dcd65391427794/"
STATES=("prior_missing","invalid","outside","scope","missing","zero","matched","one_unit","different")


@dataclass(frozen=True)
class Link:
    title:str
    english:str
    review:str
    left:str
    terms:tuple[str,...]
    example_values:tuple[int,...]
    previous:bool=False
    since:int=2012
    until:int=2026
    guard:str=""
    forbidden:str=""
    source:str=NEW_CODES

    def edition(self,year):
        return OLD_CODES if year<=2024 and self.source==NEW_CODES else self.source

    @property
    def current_fields(self):
        return (self.left,)+(() if self.previous else self.terms)

    @property
    def formula(self):
        return self.left+" ↔ "+" + ".join(line+(" (пред. год)" if self.previous else "") for line in self.terms)


LINKS={
    "cash.composition": Link(
        "Состав денег и эквивалентов на отчётную дату",
        "Cash and equivalents within the same reporting boundary",
        "Сверьте состав эквивалентов, ограничения использования денег и увязку с балансом в пояснениях.",
        "1250",("4500",),(1280,),source=CASH_NOTE),
    "equity.composition": Link(
        "Капитал в балансе и отчёте об изменениях",
        "Closing equity across statements",
        "Сопоставьте итоговую графу капитала коммерческой организации и баланс того же периметра.",
        "1300",("3300",),(7950,)),
    "profit.increase": Link(
        "Прибыль периода в изменении капитала",
        "Net profit in the equity statement",
        "В прежней форме прибыль и убыток отражались раздельно. Проверьте обе строки и итоговую графу.",
        "3311",("2400",),(120,),until=2024,guard="increase",forbidden="3321",source=OLD_CODES),
    "profit.loss": Link(
        "Убыток периода в изменении капитала",
        "Net loss in the equity statement",
        "Проверьте знак убытка после перевода сумм в скобках в отрицательные значения.",
        "3321",("2400",),(-85,),until=2024,guard="loss",forbidden="3311",source=OLD_CODES),
    "profit.signed": Link(
        "Результат периода в изменении капитала",
        "Signed profit or loss in the equity statement",
        "Сверьте кодовую редакцию и знак чистой прибыли или убытка. Проверьте, осталась ли отдельная колонка убытка.",
        "3311",("2400",),(-85,),since=2025,forbidden="3321"),
    "cash.movement": Link(
        "Переход от начального остатка денег к конечному",
        "Cash roll-forward including exchange-rate effects",
        "Проверьте сальдо за период и влияние курса. Пустое влияние курса нельзя автоматически считать нулём.",
        "4500",("4450","4400","4490"),(930,365,-15)),
    "funds.movement": Link(
        "Изменение остатка целевых средств",
        "Opening restricted funds plus receipts and signed spending",
        "Сопоставьте поступления и расходы одной программы. Расходы в этой раскладке уже имеют знак минус.",
        "6400",("6100","6200","6300"),(125,250,-190),guard="spending"),
    "equity.restated": Link(
        "Капитал прошлого года после корректировок",
        "Restated prior-year equity",
        "Отделите изменения учётной политики от исправления ошибок, проверьте итоговую графу и редакцию кодов.",
        "3201",("3200","3210","3220"),(960,-15,3),since=2025),
    "equity.earlier": Link(
        "Корректировка базы за год до предыдущего",
        "Restated equity two years before the reporting year",
        "Сверьте исходную базу и обе корректировки одного сравнительного периода. Не переносите поправки следующего года.",
        "3101",("3100","3110","3120"),(865,40,-13),since=2025),
    "cash.continuity": Link(
        "Преемственность денежных остатков",
        "Opening cash compared with the previous closing cash",
        "Сверьте исходную публикацию за прошлый год, реклассификацию эквивалентов и пересчёт сравнительных данных.",
        "4450",("4500",),(930,),previous=True),
    "equity.continuity": Link(
        "Капитал на границе годовых отчётов",
        "Unadjusted comparative equity and last year's closing equity",
        "Используйте капитал до корректировок текущего отчёта. Сверьте изменения в более поздних публикациях.",
        "3200",("3300",),(960,),previous=True),
    "funds.continuity": Link(
        "Перенос целевых остатков на новый год",
        "Carry-over of restricted funds",
        "Проверьте состав программ, передачу остатков и изменения учётного периметра за год.",
        "6100",("6400",),(125,),previous=True),
}


def for_year(year):
    if type(year) is not int or not 2012<=year<=2026:
        raise ValueError("Нет проверенной привязки для этого года.")
    return {k:v for k,v in LINKS.items() if v.since<=year<=v.until}


def example(link):
    terms=dict(zip(link.terms,link.example_values,strict=True))
    current={link.left:sum(terms.values())}
    return (current,terms) if link.previous else ({**current,**terms},None)


def assess(link,current,prior=None):
    """Apply one comparison after the caller has verified identity, unit, scope and period."""
    if link.previous and prior is None:
        return "prior_missing"
    raw=[current.get(link.left)]
    raw.extend((prior if link.previous else current).get(k) for k in link.terms)
    raw.append(current.get(link.forbidden) if link.forbidden else None)
    converted=[]
    for item in raw:
        if item is None or isinstance(item,str) and not item.strip():
            converted.append(None)
            continue
        value=amount(item)
        if value is None:
            return "invalid"
        converted.append(value)
    target,*terms,other=converted
    first=terms[0]
    if first is not None and (link.guard=="loss" and first>=0 or link.guard=="increase" and first<0):
        return "outside"
    if (other not in (0,None) or link.guard=="spending" and terms[-1] is not None and terms[-1]>0
            or target is not None and (link.guard=="loss" and target>0 or link.guard=="increase" and target<0)):
        return "scope"
    if target is None or None in terms:
        return "missing"
    if target==0 and not any(terms):
        return "zero"
    with localcontext() as ctx:
        ctx.prec=84
        delta=abs(target-sum(terms,Decimal(0)))
        return "matched" if not delta else "one_unit" if delta==1 else "different"
