"""Public observations and independent synthetic positive/negative controls."""
from collections import defaultdict, Counter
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
SCOPE.update(rsbu="РСБУ",ifrs_ru="МСФО · введено в РФ")


def organization(s):
    if s["kind"]=="reporting":
        return "commercial"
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
    extra=finance.additional_lines(s["scope"],line,others,report) if s["kind"]=="formula" else []
    values={k:report[k] for k in s["fields"]+extra if k in report}
    if not values:
        return None
    missing=[k for k in s["fields"] if k not in values]
    org=organization(s)
    status=run(key,day,"table",[values],organization=org)["status"]
    return dict(kind="public",source=source,name=name,day=day,unit=unit,location=location,url=url,sha256=sha256,
                status=status,organization=org,values=values,missing=missing,extra=extra)


def examples():
    from dataclasses import asdict
    from .control_examples import scenarios
    result=defaultdict(list)
    for s in scenarios():
        spec=catalog()[s.key]
        prefix="r" if spec["kind"]=="formula" else ""
        focus=[prefix+k for k in spec["fields"] if prefix+k in s.normal]
        result[s.key].append(dict(asdict(s),focus=focus))
    return result


def cases(samples=None):
    """Minimal field bindings for the five input formats. CSV examples preserve the full report."""
    samples=samples or examples()
    result={}
    for key,s in catalog().items():
        sample=samples[key][0]
        def logical(name):
            return name.removeprefix("r") if s["kind"]=="formula" else name
        normal={logical(k):sample["normal"][k] for k in sample["focus"]}
        field=logical(sample["column"])
        result[key]=dict(kind="synthetic",day=sample["day"],organization=sample["organization"],
                         question=sample["story"]+" "+sample["reason"],normal=normal,change=field,
                         changed={**normal,field:sample["after"]},expected=sample["expected"],
                         caution=s["review"],observation=observed(key))
    return result


def comparison(sample):
    field=sample["column"]
    out=[f'<a id="sample-{sample["number"]}"></a>',"",
         f'**Синтетика {sample["number"]}** · {sample["day"]} · {sample["unit"]}',"",
         sample["story"],"",sample["reason"],"",
         "| Показатель | Поле | Исходно | После изменения |","|---|---|---:|---:|"]
    for k in sample["focus"]:
        before=sample["normal"][k]
        after=("**"+sample["after"]+"**") if k==field else before
        out.append(f'| {sample["labels"][k]} | `{k}` | {before} | {after} |')
    out+=["",f'Ожидаем «{LABELS[sample["expected"]]}». В архиве обе версии лежат в папке `{sample["number"]}`.',""]
    return out


def display(s):
    if "bound" in s:
        return s["code"]+" "+s["bound"]+" %"
    if s["kind"]=="formula":
        if s["operation"]=="equal":
            return "Актив из позиции 1600 и пассив из позиции 1700"
        return s["expression"]
    return s["title"]


def render():
    samples=examples()
    book=cases(samples)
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
         "В каждом учебном опыте меняется одно значение. В таблице показаны поля конкретной проверки. "
         "Для загрузки полного среза создайте архив пар CSV командой `python -m dataguard.control_examples`. "
         "Файл появится в `var/knowledge/dataguard-examples.zip`. "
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
            observation=case["observation"]
            label=("РСБУ · " if s.get("standard")=="rsbu" and s["kind"]=="formula" else "")+SCOPE[s["scope"]]
            out+=[f'### {label} · {display(s)}',"",f'`{key}` · [{s["document"]}]({s["url"]}) · {s["clause"]}',"",
                  case["caution"],""]
            if s["kind"]=="reporting":
                out += [s["order"]+". Конфигурация для полных 2025 и 2026 годов.","",f'`{s["expression"]}`',""]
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
            for sample in samples[key]:
                out+=comparison(sample)
    return "\n".join(out).rstrip()+"\n"


def listing():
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
    return listing


def explorer():
    """Public export only. Import no histories, prompts, local models or user data."""
    import json
    from . import act_search, property_search
    samples=examples()
    book=cases(samples)
    descriptions=listing()
    rules={}
    for key,s in catalog().items():
        rules[key]=dict({k:v for k,v in s.items() if k!="property"},codes=property_search.case_codes(s),
                        label=display(s),scope_label=SCOPE[s["scope"]],sample=book[key],
                        examples=samples[key],search_text=property_search.description(s))
    return dict(properties=descriptions,rules=rules,stop=sorted(property_search.STOP),
                model=json.loads(act_search.WEIGHTS.read_text()))


if __name__=="__main__":
    Path("docs/CASEBOOK.md").write_text(render(),encoding="utf-8")
