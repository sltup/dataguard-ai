"""BCP40 evidence coverage. Local data quality controls, never a supervisory grade.

The set of criteria is derived from the first level of each BIS list. Nested points
belong to their parent. A dashboard cannot decide if a jurisdiction is compliant.
"""
from collections import Counter
from functools import lru_cache
from hashlib import sha256
import json
import re

from . import basel_edition as edition, basel_quality as dq
from .basel_arithmetic import require
from .basel_metrics import flag
from .rule_graph import fingerprint

PREFIX = "basel:bis_bcp40:"
TITLE = "BCP40 · Подтверждающие материалы"
REVISION = "bcp40-evidence-1"
# Paragraph introducing the principle, counts of essential and additional criteria.
PRINCIPLES = (
    (4,7,0,"Полномочия и задачи надзора","Проверьте основания полномочий, распределение функций и пробелы между ведомствами."),
    (6,9,0,"Независимость и ресурсы надзора","Сопоставьте бюджет, кадровые ресурсы, порядок назначения и правовую защиту."),
    (8,6,0,"Сотрудничество надзорных органов","Проверьте соглашения об обмене, защиту полученной информации и историю запросов."),
    (10,5,0,"Разрешённые виды деятельности","Сверьте реестр лицензий с разрешёнными операциями и ограничениями на наименование банка."),
    (12,11,0,"Лицензирование","Поднимите основания выдачи лицензии, проверку собственников, управления и плана деятельности."),
    (14,6,0,"Передача существенных долей","Сопоставьте изменения владения и контроля с решениями надзора."),
    (16,6,0,"Существенные приобретения","Проследите сделки, оценки риска структуры группы и согласования."),
    (18,8,0,"Надзорный подход","Проверьте динамику профиля риска, приоритеты надзора и меры раннего реагирования."),
    (20,12,1,"Методы надзора","Сверьте планы проверок, отчёты, встречи и выполнение последующих мер."),
    (23,9,0,"Отчётность для надзора","Сопоставьте формы, охват группы, сроки, сверки и журнал корректировок."),
    (25,9,0,"Меры реагирования и санкции","Проверьте основания решений, сроки выполнения и независимое подтверждение устранения."),
    (27,7,1,"Консолидированный надзор","Сверьте состав группы, внутригрупповые операции и охват зарубежных подразделений."),
    (30,10,0,"Надзор страны происхождения и принимающей страны","Проверьте обмен оценками риска, работу коллегий и кризисные планы."),
    (32,10,0,"Корпоративное управление","Сопоставьте полномочия совета и руководства с решениями, комитетами и оценками эффективности."),
    (34,15,0,"Процесс управления рисками","Проследите риск-аппетит, лимиты, стресс-тесты и сообщения о превышениях."),
    (36,7,3,"Достаточность капитала","Сверьте состав капитала, риски, оценку потребности и планирование."),
    (39,7,0,"Кредитный риск","Проверьте кредитное решение, качество оценки, мониторинг и пересмотры."),
    (41,12,0,"Проблемные требования и резервы","Проследите классификацию, просрочку, реструктуризацию, создание резервов и списания."),
    (43,6,1,"Концентрация и крупные требования","Сверьте состав связанных групп, совокупные требования и контроль лимитов."),
    (46,7,0,"Сделки со связанными лицами","Проверьте список связанных лиц, условия сделок, конфликты интересов и согласования."),
    (48,5,0,"Страновой риск и риск перевода средств","Проверьте определение страны риска, лимиты и оценку возможных ограничений перевода."),
    (50,5,0,"Рыночный риск","Сопоставьте текущие позиции, переоценку, лимиты и стресс-сценарии."),
    (52,5,0,"Процентный риск банковского портфеля","Сверьте допущения по потокам, шоки ставок и чувствительность стоимости и доходов."),
    (54,9,0,"Риск ликвидности","Проследите денежные потоки, валюты, стресс-тесты и план экстренного фондирования."),
    (56,10,2,"Операционный риск и устойчивость","Сверьте критические процессы, зависимости, инциденты и испытания восстановления."),
    (59,5,0,"Внутренний контроль и аудит","Проверьте разделение полномочий, независимость, охват аудита и устранение замечаний."),
    (61,9,1,"Финансовая отчётность и внешний аудит","Проследите оценку активов, подготовку отчётности и работу внешнего аудитора."),
    (64,5,0,"Раскрытие информации и прозрачность","Сопоставьте даты публикаций, охват группы и согласованность раскрытых показателей."),
    (66,14,0,"Предотвращение злоупотреблений финансовыми услугами","Проверьте контрольные процедуры и регистрацию решений без включения персональных данных."),
)
FIELDS = dq.BASE + ["process","principle","assessment","records"]


def criteria(n, extended=True):
    """Stable local keys, explicitly linked to the published paragraph and list ordinal."""
    if type(n) is not int or not 1<=n<=len(PRINCIPLES):
        raise ValueError("Unknown BCP40 principle")
    start,core,more,*_ = PRINCIPLES[n-1]
    for group,size,offset in (("E",core,1),("A",more if extended else 0,2)):
        for i in range(1,size+1):
            yield dict(code=f"P{n:02}.{group}{i:02}",principle=n,kind=group,ordinal=i,
                       ref=f"BCP40.{start+offset}")


def source_criteria(folder=edition.ROOT):
    """Extract and verify the actual list structure, not footnote or nested list numbering."""
    from lxml import html
    from . import basel, basel_text_math as prose
    path=folder/"BCP40.html"
    if path.is_symlink() or path.stat().st_size>10_000_000:
        raise ValueError("Invalid BCP40 file")
    raw=path.read_text("utf-8")
    body="".join(k+"\t"+text+"\n" for k,text in basel.web_passages("BCP40",raw))
    expected=edition.chapters()["BCP40"]
    if (sha256(body.encode()).hexdigest()!=expected["text_sha256"]
            or edition.supplement_digest(edition.supplements("BCP40",raw))!=expected["supplement_sha256"]):
        raise ValueError("Changed BCP40 source")
    root=html.fromstring(raw)
    groups={}
    for node in root.xpath('//div[starts-with(@id,"40.")]/div[contains(@class,"paragraph-body")]'):
        ref="BCP"+node.getparent().get("id")
        if ref in groups:
            raise ValueError("Duplicate BCP40 paragraph")
        groups[ref]=node
    if set(groups)!={f"BCP40.{i}" for i in range(1,68)}:
        raise ValueError("Unexpected BCP40 paragraph sequence")
    result=[]
    for n,(intro,core,extra,title,prompt) in enumerate(PRINCIPLES,1):
        if not re.match(rf"Principle {n}\s*:",groups[f"BCP40.{intro}"].text_content().strip()):
            raise ValueError("Unrecognised BCP40 principle")
        for item in criteria(n):
            node=groups[item["ref"]]
            additional=node.text_content().strip().lower().startswith("additional criteri")
            points=node.xpath("./ol/li")
            if (additional!=(item["kind"]=="A") or len(points)!=(extra if additional else core)
                    or len(node.xpath("./ol"))!=1 or node.xpath("./ol/@start | ./ol/li/@value")):
                raise ValueError("Unrecognised BCP40 assessment criteria")
            text=prose._clean(prose._inline(points[item["ordinal"]-1]))
            if not text:
                raise ValueError("Empty BCP40 criterion")
            result.append(dict(item,title=title,question=prompt,english=text,url=edition.locator(item["ref"]),
                               sha256=sha256(text.encode()).hexdigest(),rule=PREFIX+f"evidence_{n:02}"))
    if Counter(r["kind"] for r in result)!={"E":236,"A":9}:
        raise ValueError("Incomplete BCP40 criteria")
    return result


@lru_cache(maxsize=1)
def catalogue():
    result={}
    for n,(intro,core,extra,title,prompt) in enumerate(PRINCIPLES,1):
        ref = f"BCP40.{intro+1}"
        process = "supervision" if n<=13 else "prudential"
        role = ("Проверка материалов о работе надзорных органов." if n<=13 else
                "Проверка материалов о пруденциальных требованиях к банкам.")
        note = (f"{role} process = {process}, principle = {n}. Основных критериев {core}, дополнительных {extra}. "
                "Укажите assessment = essential или extended. Пропуски оцениваются только при подтверждённой полноте "
                "выгрузки. Положительный результат говорит о полноте записей. Оценку соблюдения даёт эксперт. "+prompt)
        code=f"evidence_{n:02}"
        expression="По каждому выбранному критерию есть запись со ссылкой, результатом и датой проверки."
        item=dict(kind="basel_principle",authority="basel",code=code,scope="bis_bcp40",title=f"Принцип {n} · {title}",
                  document="Basel Framework · BCP40",clause=ref,fields=FIELDS,principle=n,process=process,
                  url=edition.locator(ref),valid_from="2026-01-01",valid_to="2028-01-01",mode="principle",
                  expression=expression,method=expression,review=note,engine=REVISION,
                  criteria=list(criteria(n)),intro=f"BCP40.{intro}")
        result[PREFIX+code]=dict(item,revision=fingerprint(item))
    return result


def _unique(values):
    if len(dict(values))!=len(values):
        raise ValueError("Repeated record attribute")
    return dict(values)


def inspect(row,expected,day):
    raw=row["records"]
    require(type(raw) is str and 0<len(raw)<=65536 and raw.lstrip().startswith("["))
    records=json.loads(raw,object_pairs_hook=_unique)
    require(type(records) is list and len(records)<=64)
    found=set()
    issues=reviews=0
    for entry in records:
        require(type(entry) is dict)
        key=dq.code(entry["criterion"])
        state=entry["outcome"]
        require(key in expected and state in ("documented","gap","excluded"))
        keys={"criterion","outcome","evidence_id","reviewed_on"}
        if state=="gap":
            keys.update(("action_id","due"))
        if state=="excluded":
            keys.add("basis_id")
        require(set(entry)==keys)
        if key in found:
            issues+=1
        found.add(key)
        dq.code(entry["evidence_id"])
        checked=dq.stamp(entry["reviewed_on"])
        require(checked<=day)
        if state=="excluded":
            dq.code(entry["basis_id"])
            reviews+=1
        if state=="gap":
            due=dq.stamp(entry["due"])
            dq.code(entry["action_id"])
            require(due>=checked)
            issues+=int(due<day)
            reviews+=1
    return issues+len(expected-found),reviews


def evaluate(card,rows,day):
    from .basel_monitor import missing
    n=card["principle"]
    ctx,seen=set(),set()
    counts=Counter()
    for row in rows:
        try:
            require(str(row["date"]) in (day,day+" 00:00:00"))
            require(flag(row["applicable"]) and flag(row["complete"]))
            require(row["process"]==card["process"] and dq.integer(row["principle"])==n)
            require(row["assessment"] in ("essential","extended"))
            obj=dq.code(row["object_id"])
            ctx.add(tuple(dq.code(row[k]) for k in ("entity_id","perimeter","version","policy_id","assessment")))
            if obj in seen or len(ctx)>1:
                return missing("Нужны уникальные объекты и единый периметр оценки BCP40.")
            seen.add(obj)
            expected={r["code"] for r in criteria(n,row["assessment"]=="extended")}
            issues,review=inspect(row,expected,dq.stamp(day))
            counts["checked"]+=1
            counts["defects"]+=issues
            counts["review"]+=review
        except (ValueError,TypeError,KeyError,ArithmeticError,OverflowError,RecursionError):
            counts["unknown"]+=1
    if not counts["checked"]:
        return missing("Не удалось подтвердить периметр, полноту или состав записей BCP40.")
    defects,review,unknown=counts["defects"],counts["review"],counts["unknown"]
    state="breach" if defects else "unknown" if unknown else "review" if review else "pass"
    text=(f"Проверено наборов {counts['checked']}. Пропусков, повторов или просрочек {defects}. "
          f"На рассмотрение эксперта {review}. Без оценки {unknown}. Соблюдение принципа оценивается отдельно.")
    return dict(status=state,incomplete=bool(unknown),differences=defects,detail=text,
                signals=["regulatory_quality"] if defects or review else [],
                baseline=fingerprint([sorted(ctx),sorted(seen)]),
                checks=[dict(formula=card["expression"],failed=defects,review=review,unknown=unknown,summary=text)])


def sample(card,day):
    facts=[dict(criterion=r["code"],outcome="documented",evidence_id=f"DOC-{i:02}",reviewed_on=day)
           for i,r in enumerate(card["criteria"],1)]
    return dict(entity_id="DEMO",object_id="FILE.1",date=day,perimeter="demo",version="v1",
                policy_id="EVIDENCE.v1",applicable=1,complete=1,process=card["process"],
                principle=card["principle"],assessment="extended",records=json.dumps(facts,separators=(",",":")))


def changed(row):
    facts=json.loads(row["records"])
    return dict(row,records=json.dumps(facts[1:],separators=(",",":")))
