"""One explicit statement relation per monitor. Comparisons never include client fields in evidence."""
from collections import Counter
from dataclasses import asdict
from datetime import date
import hashlib
import json
import re

from . import statement_links as spec, reporting_scope

ORG={"commercial":"Коммерческая организация","nonprofit":"НКО · целевые средства"}
FORMS={"1":"balance","2":"profits","3":"equity","4":"flow","6":"funds"}
FIELD=re.compile(r"(?:r|line_)?([12346][0-9]{3})")
GROUP=("unit","currency","scope","perimeter","activity")
CONTEXT=(*GROUP,"version","report_id")
START_YEAR=2020


class SourceReview(ValueError):
    """Fixed, caller-safe guidance about the source's preparation, without row values."""


def organization(key):
    return "nonprofit" if key.startswith("funds.") else "commercial"


def select(org,key,day):
    if (key not in spec.LINKS or organization(key)!=org or type(day) is not str
            or not re.fullmatch(r"[0-9]{4}-12-31",day)):
        raise ValueError("Выберите годовую сверку, подходящий тип организации и 31 декабря.")
    year=int(day[:4])
    if not START_YEAR<=year<=2026 or key not in spec.for_year(year):
        raise ValueError("Для этого года нужна другая привязка показателей.")
    return spec.LINKS[key]


def catalog():
    cards=[]
    for key,link in spec.LINKS.items():
        end=min(2025,link.until)
        current,prior=spec.example(link)
        sample=[]
        for year,data in [(end,current),(end-1,prior)]:
            if data:
                sample.append(dict(entity_id="demo",date=f"{year}-12-31",unit="thousands",currency="RUB",
                                   **{"r"+k:v for k,v in data.items()}))
        cards.append(dict(key=key,title=link.title,english=link.english,review=link.review,
                          organization=organization(key),formula=link.formula,example=sample,
                          since=max(START_YEAR,link.since),until=link.until,previous=link.previous))
    return cards


def _scalar(value):
    if isinstance(value,bool) or type(value) not in (str,int):
        return None
    text=str(value).strip()
    return text if 0<len(text)<=200 else None


def _scope(row):
    fields={k:_scalar(row[k]) for k in CONTEXT if k in row}
    fields.setdefault("currency","RUB")
    if (not fields.get("unit") or not all(fields.values())
            or any(str(row[k]).strip().lower() not in ("0","false") for k in ("imputed","simplified") if k in row)
            or "filed" in row and str(row["filed"]).strip().lower() not in ("1","true")
            or "column" in row and str(row["column"]).strip().lower() not in ("total","итого")):
        return None
    return fields


def _collect(rows,day,link):
    dates={day:set(link.current_fields)}
    if link.forbidden:
        dates[day].add(link.forbidden)
    if link.previous:
        dates[str(int(day[:4])-1)+"-12-31"]=set(link.terms)
    data={}
    dimensions={}
    layouts=set()
    units=set()
    for row in rows:
        stamp=str(row.get("date",""))
        try:
            if date.fromisoformat(stamp).isoformat()!=stamp:
                return None
        except ValueError:
            return None
        if stamp not in dates:
            continue
        required=dates[stamp]
        coded=[(m[1],v) for k,v in row.items() if (m:=FIELD.fullmatch(k))]
        if "code" in row or "amount" in row:
            if coded or "amount" not in row:
                return None
            m=FIELD.fullmatch(str(row.get("code","")).lower().strip())
            if not m:
                return None
            if m[1] not in required:
                continue
            layouts.add("long")
            coded=[(m[1],row["amount"])]
        else:
            layouts.add("wide")
            coded=[(k,v) for k,v in coded if k in required]
        if "totals_adjustment" in row:
            if link==spec.LINKS["equity.restated"]:
                raise SourceReview("Сверьте 3210 и 3220 с первичным отчётом. В RFSD прежний расчёт итогов "
                                   "может смешиваться с корректировками капитала по новой форме.")
            if str(row["totals_adjustment"]).strip().lower() not in ("0","0.0","false"):
                raise SourceReview("Возможен пересчёт итогов поставщиком данных. "
                                   "Сопоставьте значения с первичными отчётами.")
        entity=_scalar(row.get("entity_id"))
        dims=_scope(row)
        if not entity or not dims or len(layouts)>1:
            return None
        units.add((dims["unit"],dims["currency"]))
        slot=(entity,stamp)
        if dimensions.setdefault(slot,dims)!=dims or "wide" in layouts and slot in data:
            return None
        values=data.setdefault(slot,{})
        for code,value in coded:
            if code in values or "form" in row and row["form"]!=FORMS[code[0]]:
                return None
            values[code]=value
    if not data or not any(stamp==day for _,stamp in data):
        return None
    return data,dimensions,layouts.pop(),len(units)


def evaluate(rows,org,key,day,*,baseline=None):
    link=select(org,key,day)
    shape=hashlib.sha256(json.dumps([org,key,day,asdict(link),"statement-comparison-v1"],
                                    sort_keys=True).encode())
    def unknown(message):
        return dict(status="unknown",checks=[],incomplete=True,rounding=0,differences=0,breaches=0,
                    baseline=shape.hexdigest(),total=1,detail=message)
    rows=list(rows)
    if not reporting_scope.compatible(rows,reporting_scope.RSBU):
        return unknown("Для межформенной сверки РСБУ нужны данные одного стандарта.")
    try:
        collected=_collect(rows,day,link)
    except SourceReview as exc:
        return unknown(str(exc))
    if collected is None:
        return unknown("Проверьте даты, единицы, версию, уникальность полей и итоговую графу полных форм.")
    data,dimensions,layout,groups=collected
    shape.update(layout.encode())
    for slot in sorted(data):
        shape.update(json.dumps([slot,sorted(data[slot]),dimensions[slot]],sort_keys=True).encode())
    if baseline is not None and baseline!=shape.hexdigest():
        return unknown("Состав отчётов, привязка или версия изменились. Сверьте новый предпросмотр.")
    prior_day=str(int(day[:4])-1)+"-12-31"
    counts=Counter()
    for slot,values in data.items():
        entity,stamp=slot
        if stamp!=day:
            continue
        prior_slot=entity,prior_day
        if link.previous and prior_slot in data and any(
                dimensions[slot].get(k)!=dimensions[prior_slot].get(k) for k in GROUP):
            counts["scope"]+=1
            continue
        counts[spec.assess(link,values,data.get(prior_slot))]+=1
    passed=counts["matched"]+counts["zero"]
    rounding=counts["one_unit"]
    differences=counts["different"]
    failed=rounding+differences
    missing=sum(counts[k] for k in ("missing","prior_missing","invalid","scope"))
    incomplete=bool(missing or not (passed+failed))
    status="breach" if failed else "unknown" if incomplete else "pass"
    notes=[f"Сопоставлено организаций {passed+failed}. Расхождений {failed}."]
    if rounding:
        notes.append(f"Возможное округление на одну единицу отчёта у {rounding}. Сверьте детализацию.")
    if differences:
        notes.append(link.review)
    if counts["prior_missing"]:
        notes.append(f"Нет сопоставимого среза на {prior_day} у {counts['prior_missing']}.")
    if counts["invalid"] or counts["missing"]:
        notes.append("Проверьте пропущенные суммы, коды и формат чисел.")
    if counts["scope"]:
        notes.append("Уточните знак, редакцию, единицы, валюту или периметр.")
    if counts["outside"]:
        notes.append(f"Другая ветвь результата у {counts['outside']} организаций.")
    if groups>1:
        notes.append("Остатки с разными единицами или валютами не складываются.")
    checks=[dict(formula=link.formula,title=link.title,review=link.review,property_id=key,passed=passed,
                 failed=failed,unknown=missing,zero=counts["zero"],outside=counts["outside"],
                 rounding=rounding,differences=differences)]
    return dict(status=status,checks=checks,incomplete=incomplete,rounding=rounding,differences=differences,
                breaches=failed,baseline=shape.hexdigest(),total=1,detail=" ".join(notes))
