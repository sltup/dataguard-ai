"""Editorial labels for locating the Ministry's cards. These are not verified rules."""
from functools import lru_cache
import re

from .property_search import TextIndex

LABELS={
    "2260":"ПБУ 1/2008 · Учётная политика организации",
    "2261":"ПБУ 2/2008 · Договоры строительного подряда",
    "122765":"ПБУ 3/2006 · Пересчёт активов и обязательств в иностранной валюте",
    "306759":"ФСБУ 4/2023 · Бухгалтерская финансовая отчётность",
    "133539":"ФСБУ 5/2019 · Запасы и обесценение",
    "133537":"ФСБУ 6/2020 · Основные средства и амортизация",
    "2266":"ПБУ 7/98 · События после отчётной даты",
    "11979":"ПБУ 8/2010 · Оценочные и условные обязательства, условные активы",
    "2268":"ПБУ 9/99 · Доходы организации",
    "2269":"ПБУ 10/99 · Расходы организации",
    "6203":"ПБУ 11/2008 · Связанные стороны",
    "11637":"ПБУ 12/2010 · Информация по сегментам",
    "126653":"ПБУ 13/2000 · Государственная помощь",
    "136829":"ФСБУ 14/2022 · Нематериальные активы",
    "2274":"ПБУ 15/2008 · Расходы по займам и кредитам",
    "62418":"ПБУ 16/02 · Прекращаемая деятельность",
    "126299":"ПБУ 18/02 · Расчёты по налогу на прибыль организаций",
    "2278":"ПБУ 19/02 · Финансовые вложения",
    "2279":"ПБУ 20/03 · Совместная деятельность",
    "6734":"ПБУ 21/2008 · Изменения оценочных значений",
    "62412":"ПБУ 22/2010 · Исправление ошибок в бухгалтерском учёте и отчётности",
    "12405":"ПБУ 23/2011 · Отчёт о движении денежных средств",
    "15244":"ПБУ 24/2011 · Затраты на освоение природных ресурсов",
    "133540":"ФСБУ 25/2018 · Аренда",
    "133538":"ФСБУ 26/2020 · Капитальные вложения",
    "133493":"ФСБУ 27/2021 · Документы и документооборот в бухгалтерском учёте",
    "301717":"ФСБУ 28/2023 · Инвентаризация",
    "313337":"ФСБУ 9/2025 · Доходы",
    "316957":"ФСБУ 10/2026 · Расходы",
    "2293":"План счетов бухгалтерского учёта",
    "313119":"Региональные бюджеты 2026 · разделы, подразделы и КВР",
    "316947":"Региональные бюджеты 2027 · разделы, подразделы и КВР",
    "313791":"КВР и КОСГУ 2026 · виды расходов и операции сектора государственного управления",
    "317953":"КВР и КОСГУ 2027 · виды расходов и операции сектора государственного управления",
    "317775":"Целевые статьи расходов и коды видов доходов",
    "315025":"Федеральный бюджет · сопоставление кодов классификации расходов 2025–2026",
    "317551":"ОБАС · обоснования бюджетных ассигнований 2027",
}
STANDARD=re.compile(r"(?<!\w)(Ф\s*С\s*Б\s*У|П\s*Б\s*У)\s*№?\s*([0-9](?:\s*[0-9])?)(?![0-9])"
                    r"(?:\s*[/–-]\s*([0-9](?:\s*[0-9]){1,3})(?![0-9]))?",re.I)
BUDGET=re.compile(r"\b(?:косгу|квр|обас)\b",re.I)


def requested(query):
    return bool(STANDARD.search(query) or BUDGET.search(query))


@lru_cache(maxsize=1)
def model():
    return TextIndex(LABELS.values())


def selection(query):
    """Union of explicit references and likely title matches. No query is persisted."""
    refs={}
    for match in STANDARD.finditer(query):
        family,number,year=(re.sub(r"\s+","",x or "").upper() for x in match.groups())
        code=family+" "+number+"/"
        for key,label in LABELS.items():
            if label.startswith(code):
                edition=label[len(code):].split(" ")[0]
                refs[key]=max(refs.get(key,0),100 if year==edition else 70 if not year else 4)
    if BUDGET.search(query):
        ask=query.casefold()
        for key,label in LABELS.items():
            if key not in {"313119","316947","313791","317953","317551"}:
                continue
            if (("косгу" in ask and "КОСГУ" not in label) or ("обас" in ask and "ОБАС" not in label)
                    or ("квр" in ask and "КВР" not in label)):
                continue
            year=next((x for x in ("2026","2027") if x in ask),None)
            refs[key]=90 if year and year in label else 60 if not year else 5
    if not refs and not STANDARD.search(query):
        # A typo in the title may be more informative than a coincidental year in the body.
        ranked=sorted(zip(model().score(query),LABELS),reverse=True)
        for score,key in ranked[:3]:
            if score>=.43:
                refs[key]=int(score*25)
    return refs


def ranked_refs(db,selection):
    if not selection:
        return {}
    rows=db.execute("""SELECT ref,document FROM publications
                       WHERE authority='minfin' AND document LIKE 'Минфин № %'""")
    ranked={}
    for ref,doc in rows:
        number=doc.split(" · ",1)[0].removeprefix("Минфин № ")
        if number in selection:
            ranked[ref]=selection[number]
    return dict(sorted(ranked.items(),key=lambda p:-p[1])[:128])
