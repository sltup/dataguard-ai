"""Reproducible, offline scenarios. All values are invented, independent of production limits."""
from collections import Counter
import csv
from dataclasses import dataclass
from io import BytesIO, StringIO
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from . import example_reports
from .product_controls import SEGMENTS
from .regulations import RULES, SCOPES
from .rule_graph import catalog

# Values in percentage points before and after a single change in a published metric.
# Do not read production bounds to construct either side of the exercise.
CAPITAL = ("8.82","7.92","Рост активов с повышенным весом риска снизил долю общего капитала.")
COMMON = ("5.65","4.47","После уточнения вычетов сократился объём базового капитала.")
TIER = ("6.94","5.92","Из состава основного капитала исключили инструмент после проверки его условий.")
LEVERAGE = ("4.12","2.91","В оценку экспозиции добавили ранее пропущенные внебалансовые обязательства.")
LCR = ("112.7","98.6","В прогноз оттоков на ближайшие 30 дней включили досрочное изъятие крупных вкладов.")
NSFR = ("107.2","99.4","При сверке сроков фондирования часть пассивов оказалась краткосрочной.")
SINGLE = ("22.15","25.42","У двух заёмщиков нашёлся общий контролирующий собственник. Риск пересчитан на группу.")
LARGE = ("536.4","801.8","После пересмотра состава крупных рисков в совокупный объём вошли ещё две экспозиции.")
VALUES = {
    "Н1.0":CAPITAL,"Н20.0":CAPITAL,"TOTAL_CAPITAL":CAPITAL,
    "Н1.1":COMMON,"Н20.1":COMMON,"CET1":COMMON,
    "Н1.2":TIER,"Н20.2":TIER,"TIER1":TIER,
    "Н1.4":LEVERAGE,"Н20.4":LEVERAGE,"LEVERAGE":LEVERAGE,
    "Н2":("27.4","14.81","После утренних платежей уменьшился запас высоколиквидных активов."),
    "Н3":("83.5","48.94","Клиент перенёс погашение крупного кредита за пределы ближайших 30 дней."),
    "Н4":("91.6","120.43","В прогноз включили долгосрочные требования по новой кредитной линии."),
    "Н6":SINGLE,"Н21":SINGLE,"Н7":LARGE,"Н22":LARGE,
    "Н25":("15.6","20.31","Данные о бенефициарах выявили дополнительное связанное с банком лицо."),
    "Н12":("13.8","25.37","При консолидации реестров добавили приобретённую долю в торговой компании."),
    "Н26":LCR,"Н27":LCR,"LCR":LCR,
    "Н28":NSFR,"Н29":NSFR,"NSFR":NSFR,
    "LEX":("19.24","25.17","Объединили позиции двух зависимых компаний и пересчитали экспозицию к Tier 1."),
    "LEX_GSIB":("11.21","15.23","После клиринга выросла экспозиция одного глобально системно значимого банка к другому."),
}
EXCEPTIONS={
    ("basic","Н6"):("17.83","20.25","После объединения двух договоров риск превысил порог для банка с базовой лицензией."),
    ("settlement_group","Н20.0"):("14.1","11.8","Платёжная группа пересчитала требования к капиталу при росте оборота."),
    ("settlement_group","Н21"):("6.8","10.3","После уточнения контура группы выросла совокупная позиция на одного контрагента."),
    ("settlement_group","Н22"):("0","0.23","В сводной выгрузке с нулевым пределом появилась ненулевая позиция крупного риска."),
}


def threshold(spec):
    scope,code=spec["scope"],spec["code"]
    values={r.code:EXCEPTIONS.get((scope,r.code),VALUES[r.code]) for r in RULES[scope]}
    row=dict(entity_id="DEMO-"+scope.upper(),date="2026-03-31",unit="pct")
    labels=dict(entity_id="Отчётный контур",date="Отчётная дата",unit="Единица показателей")
    row.update({name:pair[0] for name,pair in values.items()})
    labels.update({r.code:r.title for r in RULES[scope]})
    story=f'Риск-менеджер перепроверяет итоговую выгрузку на конец марта. Выбран периметр «{SCOPES[scope]}».'
    if scope=="basel":
        story="Международная группа сверяет собственные ориентиры Basel на конец марта. Это отдельный сценарий от нормативов ЦБ."
    _,after,reason=values[code]
    if code=="LCR":
        reason+=" Нужно выяснить, использовался ли резерв в период стресса."
    yield dict(day=row["date"],organization=None,story=story,reason=reason,unit="%",column=code,
               after=after,normal=row,labels=labels,expected="review" if code=="LCR" else "outside")


def payments():
    for kind,name,reason in (
        ("payment","платёжное поручение","При сверке с оригиналом выяснилось, что поручение составили на день раньше."),
        ("collection","инкассовое поручение","Оператор исправил дату составления инкассового поручения по реестру взыскателя."),
        ("demand","платёжное требование","Вместо даты обработки поставщик указал исходную дату составления требования.")):
        normal=dict(org="DEMO-TRADE",doc="DEMO-"+kind.upper(),kind=kind,attempt="first",
                    issued="2026-04-03",submitted="2026-04-13")
        labels=dict(org="Организация",doc="Документ",kind="Вид распоряжения",attempt="Попытка",
                    issued="Дата составления",submitted="Дата предъявления")
        yield dict(day=normal["submitted"],organization=None,
                   story=f"В понедельник банк получил {name}. Проверяем срок предъявления с учётом выходных.",
                   reason=reason+" До предъявления прошло 11 календарных дней вместо 10.",
                   unit="календ. дней",column="issued",after="2026-04-02",normal=normal,labels=labels,expected="review")


# Independent volumes in RUB millions. Each group in the baseline is exactly at its own boundary.
VOLUMES={"card":(40,0,0),"cash":(60,4,4),"car":(80,4),"other_car":(60,4),
         "ddu":(20,4),"housing":(60,20),"house":(112,12),"other_mortgage":(60,4)}


def volumes(spec):
    scope,segment=spec["scope"][4:],spec["code"]
    amounts=VOLUMES[segment] if scope=="universal" else VOLUMES[segment][:2]
    fields=("part1","part2","long_part")[:len(amounts)]
    groups=("ПДН > 50%","ПДН > 80%","Срок > 5 лет")
    if segment in ("ddu","housing"):
        condition="взнос ≤ 20%" if segment=="ddu" else "LTV > 80%"
        groups=("ПДН > 80% или "+condition,"ПДН > 50% и "+condition)
    row=dict(org="DEMO-"+scope.upper(),segment=segment,scope=scope,report_date="2026-12-31",
             complete="1",closed="1",total="400000000")
    row.update({field:str(v*1_000_000) for field,v in zip(fields,amounts,strict=True)})
    labels=dict(org="Организация",segment="Сегмент",scope="Периметр",report_date="Отчётная дата",
                complete="Срез полный",closed="Квартал закрыт",total="Объём сегмента")
    labels.update(zip(fields,groups))
    actor="Банк с универсальной лицензией" if scope=="universal" else "МФО"
    for field in fields:
        story=f"{actor} закрывает IV квартал 2026 года. В сегменте «{SEGMENTS[segment]}» объём составил 400 млн руб."
        reason=f'После проверки атрибутов в группу «{labels[field]}» перевели ещё 100 000 руб. Общий объём не изменился.'
        yield dict(day=row["report_date"],organization=None,story=story,reason=reason,unit="руб.",column=field,
                   after=str(int(row[field])+100000),normal=row.copy(),labels=labels.copy(),expected="outside")


@dataclass(frozen=True)
class Scenario:
    number: str
    key: str
    day: str
    organization: str | None
    story: str
    reason: str
    unit: str
    column: str
    after: str
    normal: dict
    labels: dict
    expected: str

    @property
    def changed(self):
        return {**self.normal,self.column:self.after}


def scenarios():
    from .casebook import listing
    props=listing()
    sequence=Counter()
    result=[]
    for key,spec in catalog().items():
        prop=props[spec["property_id"]]["number"]
        sequence[prop]+=1
        number=f"{prop}.{sequence[prop]:02}"
        if spec["kind"]=="formula":
            items=[example_reports.financial(spec)]
        elif spec["kind"]=="reporting":
            from .reporting_examples import scenario
            items=[scenario(spec["link"])]
        elif spec["kind"]=="payment":
            items=payments()
        elif spec["kind"]=="mpl":
            items=volumes(spec)
        elif spec["kind"]=="threshold":
            items=threshold(spec)
        else:
            raise ValueError("Missing example")
        for i,example in enumerate(items):
            result.append(Scenario(number+("","b","c")[i],key,**example))
    return sorted(result,key=lambda r:r.number)


def spreadsheet(rows):
    out=StringIO(newline="")
    writer=csv.DictWriter(out,fieldnames=rows[0].keys(),delimiter=";")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode("utf-8-sig")


def archive():
    buf=BytesIO()
    with ZipFile(buf,"w") as pack:
        def add(name,data):
            info=ZipInfo(name,date_time=(2026,1,1,0,0,0))
            info.compress_type=ZIP_DEFLATED
            pack.writestr(info,data)

        manifest=[]
        for s in scenarios():
            spec=catalog()[s.key]
            manifest.append(dict(id=s.number,key=s.key,day=s.day,scope=spec["scope"],
                                 organization=s.organization or "",column=s.column,unit=s.unit,
                                 before=s.normal[s.column],after=s.after,expected=s.expected,
                                 story=s.story,reason=s.reason))
            add(s.number+"/normal.csv",spreadsheet([s.normal]))
            add(s.number+"/changed.csv",spreadsheet([s.changed]))
        add("index.json",json.dumps(manifest,ensure_ascii=False,indent=2).encode())
        add("index.csv",spreadsheet(manifest))
        add("README.md",("""# Учебные таблицы DataGuard

Все значения синтетические. В index.csv найдите интересующий номер свойства и способ проверки.
Буква после номера означает ещё один сценарий для того же способа проверки.
В каждой папке лежат два самостоятельных среза одной отчётности.
Сначала загрузите normal.csv и выберите указанную дату и область применения.
Для повторной проверки замените срез на changed.csv. Меняется ровно одна ячейка.
Не складывайте два среза в одну витрину. Это даст дубликат на одну дату.
В index.json и index.csv указаны причина изменения и ожидаемый результат выбранной проверки.
В исходном файле ожидается совпадение. В изменённом outside означает расхождение,
review — требуется сверка обстоятельств. Одна замена может затронуть несколько связей.
По этим данным нельзя делать заключение о соблюдении законодательства.
""").encode())
    return buf.getvalue()


if __name__=="__main__":
    from .public_ocr import atomic
    path=Path("var/knowledge/dataguard-examples.zip")
    path.parent.mkdir(parents=True,exist_ok=True)
    atomic(path,archive())
    print(path)
