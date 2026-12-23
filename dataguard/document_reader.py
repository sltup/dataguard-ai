"""Generate a local, offline reader from public, pinned indexes. No workspace data."""

import base64
import collections
import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from .basel import PINNED
from .finance_library import DOCUMENTS
from .regulatory_text import separate
from .reporting_guides import CBR_GUIDES, GUIDES, references, relation, normalize_numbers


TOPICS = {
    "SCO": "Для каких организаций и групп действует подход",
    "CAP": "Какие средства учитывают в капитале",
    "RBC": "Как соотносят капитал и риски",
    "CRE": "Кредитный риск и обязательства заёмщиков",
    "MAR": "Рыночный риск и изменение цен",
    "OPE": "Операционный риск и потери от сбоев",
    "LEV": "Финансовый рычаг и объём требований",
    "LCR": "Достаточно ли ликвидных активов на ближайший месяц",
    "NSF": "Насколько устойчивы источники финансирования",
    "LEX": "Сколько риска приходится на одного контрагента",
    "MGN": "Обеспечение сделок с производными инструментами",
    "SRP": "Как надзор оценивает риски банка",
    "DIS": "Какие сведения банк раскрывает публично",
    "BCP": "Как устроен банковский надзор",
}


# Navigation prompts for a human reviewer. These are never inputs to rule evaluation.
REVIEW = {
    "SCO":"список компаний, входящих в отчёт, и даты изменения состава группы",
    "CAP":"состав капитала, вычеты и даты их признания",
    "RBC":"дату расчёта капитала и дату расчёта активов, взвешенных по риску",
    "CRE":"сумму долга, тип заёмщика и распределение по категориям риска",
    "MAR":"дату позиции, валюту и цену на момент переоценки",
    "OPE":"дату события, сумму потерь и повторные записи одного события",
    "LEV":"перечень требований на балансе и за балансом",
    "LCR":"какие активы включены в запас ликвидности и можно ли ими распоряжаться",
    "NSF":"сроки до погашения и распределение источников средств по срокам",
    "LEX":"идентификаторы контрагентов и состав групп связанных лиц",
    "MGN":"валюту сделки, дату оценки и переданное обеспечение",
    "SRP":"отчётный период и версию внутренней оценки рисков",
    "DIS":"итоги опубликованных таблиц с данными, из которых они собраны",
    "BCP":"кто отвечает за контроль и где хранится подтверждение его выполнения",
}


def cbr_card(number, stamp, title, kind, status, url):
    try:
        if urlsplit(url).netloc not in {"cbr.ru","www.cbr.ru"} or not url.startswith("https://"):
            url = ""
    except ValueError:
        url = ""
    title = " ".join(title.split())
    number = normalize_numbers(number)
    targets = sorted(references(title) - {number})
    category = relation(title, kind)
    if category == "repeal":
        guide = "Проверьте, какие пункты отменены или приостановлены, и с какой даты. Сверьте период отчёта."
    elif category == "amendment":
        title = re.sub(r"^О внесении изменений в\s+", "Изменения • ",title,flags=re.I)
        guide = "Это поправки. Найдите исходный документ и проверьте изменённые пункты в редакции на дату отчёта."
    elif category == "letter":
        guide = "Уточните адресата и описанную ситуацию. Перед настройкой проверки найдите акт, на который ссылается автор."
    else:
        guide = "Проверьте, относится ли документ к вашей организации, операции и дате. Затем найдите конкретный пункт."
    coverage = {"scan":"Скан • требуется сверка", "metadata":"Только карточка", "issue":"Целый выпуск",
                "issue_doc":"Целый выпуск", "attachment":"Вложение без текста",
                "pdf":"PDF", "doc":"DOC", "docx":"DOCX"}.get(status,"Проверьте источник")
    quote = ""
    if number in CBR_GUIDES:
        quote = "Заголовок источника • " + title
        title, guide = CBR_GUIDES[number]
    return dict(group="cbr", number=number, targets=targets, relation=category,
                title=title, guide=guide, quote=quote, coverage=coverage,
                ref=f"{kind} {number}", date=stamp if stamp!="0001-01-01" else "", url=url)


def basel_card(ref, body, page, date):
    excerpt, _ = separate(body)
    prompt = REVIEW.get(ref[:3],"периметр и дату расчёта")
    return dict(group="basel", title=TOPICS.get(ref[:3],"Банковский надзор"), ref=ref, date=date,
                coverage=f"Basel • страница {page}",
                guide=f"Сверьте {prompt}. Для отчётности в РФ отдельно проверьте применимые акты Банка России.",
                quote=excerpt[:480]+("…" if len(excerpt)>480 else ""),
                url=f"basel.pdf#page={int(page)}")


def catalog(root, staging=None):
    for key, (title, guide, note) in GUIDES.items():
        doc = DOCUMENTS[key]
        yield dict(group="finance",title=title,guide=guide,coverage=note,quote="",ref=doc["title"],
                   date=doc["edition"],url=doc["url"])
    index = root/"cbr/index.sqlite3"
    if index.is_file():
        with closing(sqlite3.connect(index.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            from .cbr import reviewed_amendment
            db.row_factory = sqlite3.Row
            for row in db.execute("SELECT number,stamp,title,kind,status,url,id,digest FROM acts ORDER BY stamp DESC,id"):
                item = cbr_card(*row[:6])
                if staging and "590-П" in item["targets"]:
                    reviewed = reviewed_amendment(row, root/"cbr", "590-П", item["relation"])
                    if reviewed:
                        reading, raw = reviewed
                        name = "cbr-" + row["number"].split("-")[0] + ".pdf"
                        (staging/name).write_bytes(raw)
                        item.update(reading=reading, original=name, quote=row["title"],
                                    title=reading["topic"],
                                    guide=reading["change"] + "\n" + reading["timing"],
                                    coverage="Выбран один пункт. Сверьте редакцию на дату отчёта.")
                yield item
    index = root/"regulations/index.sqlite3"
    if index.is_file():
        with closing(sqlite3.connect(index.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            for row in db.execute("""SELECT ref,body,page,effective FROM basel
                WHERE source='pdf' AND digest=? AND instr(ref,'.')>0 ORDER BY page,rowid""",(PINNED,)):
                yield basel_card(*row)


def render(cards):
    template = (Path(__file__).parent/"workspace_assets"/"reader.html").read_text()
    script = template.split("<script>")[1].split("</script>")[0]
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    data = json.dumps(cards,ensure_ascii=False,separators=(",",":")).replace("<",r"\u003c")
    return template.replace("@HASH@",digest).replace("@CARDS@",data)


# Numbered anchors refer to splitlines() in the four verified snapshots.
SECTIONS = {
    "fsbu": {51:"Состав отчётности", 119:"Баланс", 289:"Реквизиты отчёта", 4605:"Коды показателей"},
    "budget": {73:"Общие положения", 522:"Форма 0503737", 560:"Как проверить строку 450", 720:"Другие формы"},
    "vat": {4547:"Заполнение декларации",4614:"Код ОКТМО",4825:"Раздел 3",4885:"Вычеты и итог"},
    "income": {13:"О чём письмо",58:"Что проверить во внутреннем порядке"},
}


def reading_copy(key, raw):
    from html import escape
    if hashlib.sha256(raw).hexdigest() != DOCUMENTS[key]["sha256"]:
        raise ValueError(f"Изменилась редакция {key}. Проверьте снимок перед публикацией.")
    title, summary, note = GUIDES[key]
    parts = ['''<!doctype html><html lang="ru"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
    <style>
    body{font:18px/1.65 system-ui;color:#18382f;max-width:76ch;padding:32px 22px 100px;margin:auto;overflow-wrap:anywhere}
    h1,h2{line-height:1.2;letter-spacing:-.03em}h2{margin-top:42px}
    section{background:#edf6ef;padding:8px 20px;border-radius:16px}
    a,summary{color:#006955;text-underline-offset:4px}nav a{display:inline-block;margin:0 12px 8px 0}
    p>a{font:13px monospace;margin-right:10px}summary{cursor:pointer}details{background:#fff5e0;padding:12px}
    small{color:#46615a}:target{background:#fff2b7}p{scroll-margin-top:20px}
    </style>''',
    f'<title>{escape(title)}</title><a href="index.html">← Справочник</a>',
    f'<h1>{escape(title)}</h1><section><b>Коротко</b><p>{escape(summary)}</p>{escape(note)}</section>',
    f'<p>{escape(DOCUMENTS[key]["title"])} · {DOCUMENTS[key]["edition"]}</p>',
    '<small>Выдержки в порядке источника. Номера слева ведут к строкам снимка. Бланки, часть приложений и служебные строки пропущены. Отметка […] показывает пропуск внутри текста. Сверяйте исключения с полной версией.</small>',
    f'<p><a href="{key}.txt">Весь снимок без фильтра</a></p><nav>']
    lines = raw.decode().splitlines()
    if key == "income" and len(lines) >= 76:
        # The two-page letter breaks a quotation with a footnote and a page number.
        letter = [""] * len(lines)
        for start,end in ((13,27),(28,52),(53,57),(58,65),(66,71),(72,76)):
            letter[start-1] = " ".join(lines[n-1] for n in range(start,end+1) if not 34<=n<=45)
        lines = letter
    for i,heading in enumerate(lines[:-1]):
        if re.fullmatch(r"\d+(?:\.\d+)*\.",heading) and lines[i+1].strip():
            lines[i] += " " + lines[i+1]
            lines[i+1] = ""
    for n,label in SECTIONS[key].items():
        if n <= len(lines):
            parts.append(f'<a href="#section-{n}">{label}</a>')
    parts.append('</nav>')
    for n,line in enumerate(lines,1):
        if n in SECTIONS[key]:
            parts.append(f'<h2 id="section-{n}">{SECTIONS[key][n]}</h2>')
        if ((key=="fsbu" and 399 <= n < 4605) or (key=="vat" and not 4547 <= n <= 5229)
                or (key=="budget" and n>2028)):
            continue
        if key == "income" and (n<13 or line.strip()=="2"):
            continue
        body, sample = separate(line)
        if not (body or sample):
            continue
        anchor = f'<a href="#line-{n}">{n}</a>'
        parts.append(f'<p id="line-{n}">{anchor}{escape(body)}</p>')
        if sample:
            parts.append(f'<details><summary>Показать пример</summary>{escape(sample)}</details>')
    return "".join(parts)+"</html>"


def export(root, out):
    out.parent.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(dir=out.parent) as temp:
        cards = list(catalog(root, Path(temp)))
        counts = collections.Counter(c["group"] for c in cards)
        path = Path(temp)/"index.html"
        for key, card in zip(GUIDES, cards):
            original = root/"finance"/(key+".txt")
            if not original.is_file():
                continue
            raw = original.read_bytes()
            copy = Path(temp)/(key+".html")
            copy.write_text(reading_copy(key,raw),encoding="utf-8")
            (Path(temp)/(key+".txt")).write_bytes(raw)
            card["local"] = copy.name
        path.write_text(render(cards),encoding="utf-8")
        if counts["basel"]:
            from .basel import snapshot_bytes
            pdf = Path(temp)/"basel.pdf"
            pdf.write_bytes(snapshot_bytes())
        for file in Path(temp).iterdir():
            if file != path:
                os.replace(file,out.parent/file.name)
        os.replace(path,out)
    return {key: counts[key] for key in ("finance","cbr","basel")}


if __name__ == "__main__":
    print(export(Path("var"),Path("var/reader/index.html")))
