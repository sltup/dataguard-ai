"""Offline Basel coverage register built from verified sources and the runnable catalogue.

This is a triage queue. Tags suggest what an expert should read and which data
to request. A tag, a translation or a nearby citation never authorises a rule.
"""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
from pathlib import Path
import re
import tempfile

from . import basel_audit as audit, basel_edition as edition, basel_language as language
from . import basel_library as lib, basel_lineage as lineage, basel_principles as bp
from . import basel_text_math as prose, parallel_text, regulatory_monitor as monitor

ROOT=Path("var/registry")
FAMILIES = {
    "SCO":("Периметр применения","Структура группы, вид деятельности, перечень организаций, дата оценки"),
    "CAP":("Состав капитала","Реестр инструментов, уровень капитала, сроки, корректировки и вычеты"),
    "RBC":("Капитал и риск","Компоненты капитала, RWA, буферы, методы расчёта и период перехода"),
    "CRE":("Кредитный риск","Контрагент, класс требований, обеспечение, рейтинги, величина требования и метод"),
    "MAR":("Рыночный риск","Позиции, факторы риска, чувствительность, сценарии, результаты переоценки"),
    "OPE":("Операционный риск","Финансовые компоненты, журнал событий, валовые потери, возмещения и даты"),
    "LEV":("Леверидж","Капитал первого уровня, балансовые и внебалансовые позиции, производные инструменты"),
    "LCR":("Краткосрочная ликвидность","Ликвидные активы, обременения, притоки и оттоки по валюте и сроку"),
    "NSF":("Стабильное фондирование","Источники средств, активы, остаточные сроки и коэффициенты фондирования"),
    "LEX":("Крупные требования","Связанные контрагенты, капитал первого уровня, позиции до и после снижения риска"),
    "MGN":("Маржа","Неттинговый набор, обеспечение, переоценка, стороны договора и даты обмена маржой"),
    "SRP":("Надзорный процесс","Согласованные политики, журналы контроля, лимиты, исключения и ответственные"),
    "DIS":("Раскрытие информации","Шаблон, строка, графа, дата публикации, отчётный периметр и единицы"),
    "BCP":("Принципы надзора","Перечень критериев, основания применимости, подтверждающие материалы и даты проверки"),
}
FLAGS = {
    "mandatory":r"\b(?:must|shall|required to|requirement(?:s)? to|is prohibited|are prohibited)\b",
    "advice":r"\b(?:should|expected to|encouraged to|recommend\w*)\b",
    "supervision":r"\b(?:supervisor(?:s|y)?|competent authorit\w+|national authorit\w+)\b",
    "local":r"\b(?:national discretion|at (?:the |their )?discretion|national option|jurisdictions? may|"
            r"supervisors? may|subject to (?:the )?(?:prior |supervisory )?approval|approved by the supervisor)\b",
    "exception":r"\b(?:except\w*|unless|exempt\w*|exclud\w*|does not apply|do not apply|provided that|"
                r"subject to|notwithstanding|by way of derogation)\b",
    "period":r"\b(?:daily|weekly|monthly|quarterly|semi-annually|annually|every (?:year|month|day)|"
             r"(?:[0-9]+|one|two|three|four|five|ten)[ -](?:calendar |business |working )?(?:years?|days?|months?|weeks?))\b",
    "transition":r"\b(?:transitional?|phase[ \-](?:in|out)|phased|grandfather\w*|effective (?:from|date)|as of 20\d\d)\b",
    "disclosure":r"\b(?:disclos\w+|publish\w*|reporting frequency|templates?)\b",
    "records":r"\b(?:document(?:ation|ed|s)?|records?|retain\w*|evidence|polic(?:y|ies)|audit\w*|validat\w*)\b",
    "limit":prose.TAGS["bound"],
    "quantity":r"\d\s*(?:%|basis points?\b|bps?\b|per cent\b|million\b|billion\b|trillion\b)|[≥≤<>]",
    "calculation":prose.TAGS["calculation"]+r"|[=×÷∑Σ√]",
    "example":prose.TAGS["example"],
    "definition":r"\b(?:as defined|defined as|definition of|means that|refers? to|for the purposes? of)\b",
}
PATTERNS={k:re.compile(v,re.I) for k,v in FLAGS.items()}
ACTIONS={
    "linked":"Сверьте поля, методику, допустимую дату и исключения перед запуском связанной проверки.",
    "quantitative":"Уточните базу расчёта, знак, единицы, порог, округление и исключения. Подготовьте пограничный пример.",
    "qualitative":"Определите ответственного и подтверждающие документы. Согласуйте, какой факт можно проверить по данным.",
    "illustration":"Отделите пример от нормы. Не переносите приведённые значения в рабочую проверку.",
    "reference":"Сверьте термины и ссылки с предметом проверки и её периметром.",
}
WARNINGS={
    "local":"Подтвердите национальное решение или разрешение надзорного органа.",
    "exception":"Проверьте исключения, ограничения и условия применения.",
    "transition":"Выберите редакцию и переходный режим на отчётную дату.",
    "example":"Возможен пример. Не используйте его числа как норматив.",
    "advice":"Отделите рекомендации и ожидания от обязательных требований.",
    "supervision":"Установите, к кому относится положение и кто принимает решение.",
}
REF=re.compile(r"\b(?:SCO|CAP|RBC|CRE|MAR|OPE|LEV|LCR|NSF|LEX|MGN|SRP|DIS|BCP)\d{2}(?:\.\d{1,4})?\b")


def triage(text,keys):
    tags=[k for k,p in PATTERNS.items() if p.search(text)]
    if keys:
        case="linked"
    elif "example" in tags and not set(tags)&{"mandatory","advice"}:
        case="illustration"
    elif set(tags)&{"limit","quantity","calculation"}:
        case="quantitative"
    elif set(tags)&{"mandatory","advice","records","disclosure"}:
        case="qualitative"
    else:
        case="reference"
    return dict(case=case,tags=tags,next_step=ACTIONS[case],warnings=[v for k,v in WARNINGS.items() if k in tags])


def expression(item,expression,contracts):
    """December textual definitions are not silently presented as the January edition."""
    original=expression["formula"]
    keys=expression["keys"]
    current=[k for k in keys if contracts[k]["valid_from"]<=edition.EDITION<contracts[k]["valid_to"]]
    result=dict(expression,source_formula_2026=original,current_keys=current)
    if item["id"] in ("DIS51-B00039","DIS51-B00057"):
        if len(current)!=1 or "OV1_r10_c" not in contracts[current[0]]["expression"]:
            raise ValueError("Missing new CVA binding")
        result["formula"]=contracts[current[0]]["expression"]
    if item["id"].partition(".")[0]=="OPE25-B00022":
        result["scope_note"]="Проверьте специальный режим начального периода, достаточность истории и решение надзора."
    return result


def equations(verified,contracts):
    data={x["id"]:x for x in verified["evidence"]}
    seen=set()
    for x in lineage.evidence():
        row=data[x["id"]]
        if x["id"] in seen or x["reference"]!=row["ref"]:
            raise ValueError("Ambiguous Basel evidence reference")
        seen.add(x["id"])
        meta=edition.chapters()[x["chapter"]]
        anchor=x["url"].partition("#")[2]
        address=meta["url"]+("#"+anchor if anchor else "")
        yield dict(x, url=address, effective=meta["effective"], edition=edition.EDITION,
                   page=row["page"],last=row["last"],source_sha256=edition.PDF,
                   evidence_sha256=row["digest"],correspondence=row["status"],
                   expressions=[expression(x,e,contracts) for e in x["expressions"]])
    if len(seen)!=866 or seen!=data.keys():
        raise ValueError("Evidence register incomplete")


def articles(folder,equations,criteria):
    direct,related=lineage.mapping()
    evidence=defaultdict(list)
    points=defaultdict(list)
    for row in equations:
        evidence[row["reference"]].append(row["id"])
    for row in criteria:
        points[row["ref"]].append(row["code"])
    with closing(parallel_text.readonly(folder/lib.OUTPUT)) as db, (folder/"bilingual.jsonl").open(encoding="utf-8") as lines:
        for original,line in zip(language.originals(folder),lines,strict=True):
            ref,page,last,stamp,en=original
            item=json.loads(line)
            if (item["english"]!=en or item["digest"]!=lib.digest(en) or item["ref"]!=ref
                    or item["page"]!=page or item["last"]!=last or item["effective"]!=stamp
                    or item["source_sha256"]!=edition.PDF or item["edition"]!=edition.EDITION
                    or item["release"]!=lib.RELEASE or item["proof"]!=lib.proof(
                        ref,en,item["russian"],item["method"],item["status"],item["issues"])):
                raise ValueError("Mismatched bilingual material "+ref)
            if item["status"]==lib.VALIDATED and lib.validated_copy(db,ref,en)!=item["russian"]:
                raise ValueError("Unverified translation "+ref)
            if "." not in ref:
                continue
            if item["url"]!=edition.locator(ref) or item["status"] not in (lib.VALIDATED,lib.REVIEW):
                raise ValueError("Invalid source address or translation status")
            chapter=ref.split(".")[0]
            keylist=sorted(direct.get(ref,()))
            group,inputs=FAMILIES[ref[:3]]
            links=sorted(set(REF.findall(en))-{ref})
            yield dict(ref=ref,chapter=chapter,group=group,inputs=inputs,page=page,last=last,effective=stamp,
                       url=item["url"],source_sha256=edition.PDF,digest=item["digest"],edition=edition.EDITION,
                       translation_status=item["status"],translation_method=item["method"],issues=item["issues"],
                       english=en,russian=item["russian"],related=sorted(related.get(ref,())),keys=keylist,
                       mentions=links,criteria=points[ref],evidence=evidence[ref],review_only=True,**triage(en,keylist))


def write(folder,name,rows):
    with (folder/name).open("w",encoding="utf-8") as file:
        for row in rows:
            file.write(json.dumps(row,ensure_ascii=False,separators=(",",":"),allow_nan=False)+"\n")


def build(folder=edition.ROOT,dest=ROOT):
    folder,dest=Path(folder),Path(dest)
    verified=audit.verify(folder)
    contracts={r["key"]:r for r in monitor.cards() if r["authority"]=="basel"}
    evidence=list(equations(verified,contracts))
    principles=bp.source_criteria(folder)
    records=list(articles(folder,evidence,principles))
    links={key for r in records for key in r["keys"]+r["related"]}
    links.update(k for x in evidence for e in x["expressions"] for k in e["keys"])
    if (len(records)!=3460 or len({r["ref"] for r in records})!=3460 or
            len(contracts)!=lineage.statistics()["variants"] or not links<=contracts.keys()):
        raise ValueError("Broken Basel lineage")
    missing=set(contracts)-links
    for key in sorted(missing):
        # A reviewed heading or template can have a method even without an equality sign.
        if ".TABLE." not in contracts[key]["clause"] and ".H" not in contracts[key]["clause"]:
            raise ValueError("Unbound method "+key)
    result=dict(edition=edition.EDITION,pdf=edition.PDF,chapters=len(edition.chapters()),paragraphs=len(records),
                methods=len(contracts),methods_outside_paragraphs_and_expressions=sorted(missing),
                direct_paragraphs=sum(bool(r["keys"]) for r in records),
                related_only=sum(bool(r["related"]) and not r["keys"] for r in records),
                translations=Counter(r["translation_status"] for r in records),
                cases=Counter(r["case"] for r in records),tags=Counter(t for r in records for t in r["tags"]),
                principles=Counter(r["kind"] for r in principles),evidence=len(evidence),
                expressions=lineage.statistics(),source_comparison=verified["results"])
    dest.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest) as directory:
        temp=Path(directory)
        write(temp,"basel-paragraphs.jsonl",records)
        write(temp,"basel-equations.jsonl",evidence)
        write(temp,"basel-criteria.jsonl",principles)
        write(temp,"basel-rules.jsonl",contracts.values())
        name="basel-coverage.json"
        (temp/name).write_text(json.dumps(result,ensure_ascii=False,indent=2,sort_keys=True),"utf-8")
        for file in sorted(temp.glob("*.jsonl")):
            file.replace(dest/file.name)
        (temp/name).replace(dest/name)
    return result


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--folder",type=Path,default=edition.ROOT)
    cli.add_argument("--dest",type=Path,default=ROOT)
    args=cli.parse_args()
    print(json.dumps(build(args.folder,args.dest),ensure_ascii=False,sort_keys=True))
