"""Public observations and independent synthetic positive/negative controls."""
from collections import defaultdict, Counter
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
import re

from . import disclosures as public
from . import finance_controls as finance
from . import product_controls as products
from .regulations import SCOPES
from .rule_graph import catalog, run

LABELS={"within":"Совпадение","outside":"Расхождение","review":"Нужна сверка",
        "missing":"Не хватает полей","invalid":"Несопоставимые данные"}
SCOPE={**SCOPES,**products.PRODUCT_SCOPES,**{k:name for k,(_,name) in finance.FORMS.items()}}


def organization(s):
    if s["kind"]=="formula":
        return "budget" if s["scope"]=="f0503737" else "commercial"
    return None


def observed(key):
    s=catalog()[key]
    data=public.dataset(s)
    if not data:
        return None
    source,location,report=data
    name,day,unit,url,sha256=public.SOURCES[source]
    line,*others=s["fields"]
    extra=finance.additional_lines(s["scope"],line,others,report)
    values={k:report[k] for k in s["fields"]+extra if k in report}
    if not values:
        return None
    missing=[k for k in s["fields"] if k not in values]
    org=organization(s)
    status=run(key,day,"table",[values],organization=org)["status"]
    return dict(kind="public",source=source,name=name,day=day,unit=unit,location=location,url=url,sha256=sha256,
                status=status,organization=org,values=values,missing=missing,extra=extra)


def probe_formula(s):
    op=s["operation"]
    line,*parts=s["fields"]
    prefix=line.split("_")[0]
    day={"vat":"2026-03-31","f0503737":"2026-01-01"}.get(s["scope"],"2025-12-31")
    sample={}
    if op=="sum":
        # Separate, artificial inputs to exercise the sign convention of each control.
        for i,k in enumerate(parts):
            code=k.split("_")[0]
            value=1000+100*i
            if s["scope"]=="vat":
                value=0 if code in ("003","005","007") else 100*(i+1)
            elif s["scope"]=="f0503737":
                if code in ("710","732","822","592"):
                    value*=-1
                if prefix=="730":
                    value=2500 if i==0 else -2500
            elif (code in ("1320","2120","2210","2220","2330","2350","2410","2411","2530")
                  or code.startswith(("412","422","432"))):
                value*=-1
            if code in ("2110","2100","2200","2300","2400","4450","1310","4110","4210","4310"):
                value=15000
            sample[k]=value
        total=sum(sample.values())
    elif op in ("positive","difference"):
        sample={parts[0]:62000,parts[1]:47000}
        total=15000
    elif op=="equal":
        sample={parts[0]:830000}
        total=830000
    elif op=="exclusive":
        sample={parts[0]:14000}
        total=0
    elif op in ("positive_sign","negative","zero","rub"):
        total={"positive_sign":8700,"negative":-8700,"zero":0,"rub":22150}[op]
    else:
        raise ValueError(op)
    other={"positive_sign":-8700,"negative":8700,"rub":"22150.50"}.get(op,total+1)
    normal={k:str(v) for k,v in {line:total,**sample}.items()}
    return day,normal,line,str(other),"outside"


@lru_cache(maxsize=1)
def limits():
    # Keep examples tied to the same published SQL table without copying its caps.
    sql=(products.SQL/"mpl_limits.sql").read_text()
    return {name:int(value) for name,value in re.findall(r"\('([a-z_]+)',(\d+),",sql)}


def probe(s):
    if s["kind"]=="formula":
        return probe_formula(s)
    if s["kind"]=="threshold":
        code=s["code"]
        limit=s["bound"][1:]
        changed=Decimal(limit)+Decimal("-0.01" if s["bound"][0]=="≥" else "0.01")
        return "2026-03-31",{code:limit},code,str(changed),"review" if code=="LCR" else "outside"
    if s["kind"]=="payment":
        row=dict(org="demo",doc="order",kind="payment",attempt="first",issued="2026-04-04",submitted="2026-04-14")
        return row["submitted"],row,"issued","2026-04-03","review"
    if s["kind"]=="mpl":
        segment=s["code"]
        first=limits()[segment]*10000
        row=dict(org="demo",segment=segment,scope=s["scope"][4:],report_date="2026-12-31",
                 complete="1",closed="1",total="1000000",part1=str(first),part2="0")
        if s["scope"]=="mpl_universal" and segment in ("cash","card"):
            row["long_part"]="0"
        return row["report_date"],row,"part1",str(first+1),"outside"
    raise ValueError("Missing exercise")


def question(s):
    if s["kind"]=="threshold":
        action="опустится ниже минимума" if s["bound"].startswith("≥") else "превысит максимум"
        return f'Что покажет проверка, если {s["code"]} {action} на 0,01 процентного пункта?'
    if s["kind"]=="payment":
        return "Изменится ли результат, если документ составили днём раньше, а предъявили в тот же день?"
    if s["kind"]=="mpl":
        return f'Что произойдёт при переносе одного рубля выдач в первую группу сегмента «{products.SEGMENTS[s["code"]]}» при том же общем объёме?'
    if s["operation"]=="rub":
        return f'Что произойдёт, если в декларацию попадут копейки? Проверяем показатель «{s["method"]}».'
    if s["operation"]=="equal":
        return "Как заметить перенос итога пассива из другой версии баланса, если изменился только один итог?"
    if s["operation"] in ("positive_sign","negative"):
        return f'Как отразится смена знака при переносе из кассовой выгрузки? Проверяем показатель «{s["method"]}».'
    if s["operation"]=="exclusive":
        return "Могут ли в одном разделе за квартал одновременно стоять положительные суммы к уплате и возмещению?"
    return f'Что изменится, если в отчёт попадёт прежний итог, отличающийся на единицу? Проверяем свойство «{s["property"]["title"]}».'


def cases():
    result={}
    for key,s in catalog().items():
        day,normal,field,value,expected=probe(s)
        result[key]=dict(kind="synthetic",day=day,organization=organization(s),question=question(s),
                         normal=normal,change=field,changed={**normal,field:value},expected=expected,
                         caution=s["review"],observation=observed(key))
    return result


def display(s):
    if "bound" in s:
        return s["code"]+" "+s["bound"]+" %"
    if s["kind"]=="formula":
        if s["operation"]=="equal":
            return "Актив из позиции 1600 и пассив из позиции 1700"
        return s["expression"]
    return s["title"]


def render():
    book=cases()
    groups=defaultdict(list)
    for key,s in catalog().items():
        groups[s["property_id"]].append((key,s))
    counts=Counter(c["observation"]["status"] if c["observation"] else "demo" for c in book.values())
    out=["# Как проверить смысл контрольного соотношения","",
         f"Свойств в каталоге — {len(groups)}, вариантов проверки — {len(book)}. Каждое свойство отвечает на один экономический вопрос. "
         "Код строки, номер норматива, граница, дата и способ расчёта зависят от применения.","",
         "## Как читать примеры","",
         f"В {counts['within']} случаях есть совпадение на опубликованных агрегатах, в {counts['missing']} не хватает данных, "
         f"ручная сверка нужна в {counts['review']}. Для {counts['demo']} вариантов приведена только синтетика. "
         "Одно наблюдение бывает полезно для нескольких вариантов. Это не число уникальных отчётов.","",
         "Каждый искусственный эксперимент меняет одно значение. Сравнение на границе помогает проверить знак, единицы и точность. "
         "Успех одного теста не подтверждает соблюдение законодательства. Ни один результат не меняет исходный отчёт.","",
         "Публичные данные приведены отдельно. Пустые ячейки остаются пропусками. Расшифровки нельзя прибавлять к сумме без проверки состава. "
         "Значения банков взяты как примеры показателей. Применимость методики, лицензии и надбавок проверяется отдельно. Basel указан как ориентир.","",
         "## Источники наблюдений",""]
    for title,day,unit,url,digest in public.SOURCES.values():
        out+= [f"- [{title}]({url}) · {day} · {unit} · SHA-256 `{digest}`"]
    out+=["","## Указатель",""]
    for no,rows in enumerate(groups.values(),1):
        out.append(f'- [{rows[0][1]["property"]["title"]}](#p{no}) · {len(rows)}')
    for no,rows in enumerate(groups.values(),1):
        p=rows[0][1]["property"]
        out+=["",f'<a id="p{no}"></a>',"",f'## {p["title"]}',"",p["statement"]+" "+p["grain"],""]
        for key,s in rows:
            case=book[key]
            day=case["day"]
            field=case["change"]
            observation=case["observation"]
            out+=[f'### {SCOPE[s["scope"]]} · {display(s)}',"",f'`{key}` · [{s["document"]}]({s["url"]}) · {s["clause"]}',"",
                  f'{case["question"]} {case["caution"]}',""]
            if observation:
                values=", ".join(k+" → "+v for k,v in observation["values"].items())
                out+=[f'**Публичные данные** · [{observation["name"]}]({observation["url"]}) · {observation["location"]} · '
                      f'{observation["day"]} · {observation["unit"]} · {LABELS[observation["status"]]}.', "", values+"."]
                if observation["missing"]:
                    out+=["Пусто или не раскрыто отдельно — "+", ".join(observation["missing"])+"."]
                if observation["extra"]:
                    out+=["Есть дополнительные позиции — "+", ".join(observation["extra"])+". Сверьте, включены ли они в другие суммы."]
                out+=[""]
            else:
                out+=["Сопоставимое публичное наблюдение не подобрано.",""]
            text=", ".join(k+" → "+v for k,v in case["normal"].items())
            out+=[f'**Синтетика** · {day} · {text}.',"",
                  f'При изменении `{field}` с {case["normal"][field]} на {case["changed"][field]} ожидаем «{LABELS[case["expected"]]}».',""]
    return "\n".join(out).rstrip()+"\n"


def explorer():
    """Public export only. Import no histories, prompts, local models or user data."""
    import json
    from . import act_search, property_search
    book=cases()
    props={s["property_id"]:s["property"] for s in catalog().values()}
    descriptions=Path(__file__).resolve().parents[1]/"docs"/"RULES.md"
    section=None
    listing={}
    for line in descriptions.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            section=line[3:]
        match=re.fullmatch(r"(\d+)\. \*\*(.+?)\*\* (.+?) \[Варианты · \d+\]\(CASEBOOK.md#p(\d+)\)",line)
        if match:
            pid=list(props)[int(match[4])-1]
            if not section or match[2]!=props[pid]["title"] or pid in listing:
                raise ValueError("Check property reference")
            listing[pid]=dict(props[pid],number=match[1],section=section,description=match[3])
    if listing.keys()!=props.keys():
        raise ValueError("Descriptions missing")
    rules={}
    for key,s in catalog().items():
        rules[key]=dict({k:v for k,v in s.items() if k!="property"},codes=property_search.case_codes(s),
                        label=display(s),scope_label=SCOPE[s["scope"]],sample=book[key],
                        search_text=property_search.description(s))
    return dict(properties=listing,rules=rules,stop=sorted(property_search.STOP),
                model=json.loads(act_search.WEIGHTS.read_text()))


if __name__=="__main__":
    Path("docs/CASEBOOK.md").write_text(render(),encoding="utf-8")
