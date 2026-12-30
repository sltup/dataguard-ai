"""Render the verified offline Basel sources for local retrieval and human review.

The portable ZIP contains only DataGuard's authored cards. Chapter text stays in
the private knowledge directory. No raw publisher assets or user inputs are globbed.
"""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import tempfile
from textwrap import fill
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from . import basel, basel_evidence as evidence, basel_markdown

KINDS = {"formula":"Формула", "condition":"Условие", "symbol":"Обозначение",
         "fragment":"Фрагмент", "diagram":"Схема", "definition":"Определение",
         "illustration":"Пример, не основание для проверки"}
CREDIT = ("Неофициальная русская интерпретация DataGuard. BIS не гарантирует точность "
          "и полноту перевода. [Оригинал на сайте BIS]("+basel.ROOT+"). "
          "© Bank for International Settlements 2026. All rights reserved.")


def literal(text):
    """Treat publisher text as inert data, including any apparent links or headings."""
    return "\n".join("    "+s for s in text.split("\n"))


def search_fragment(r):
    """The bilingual Markdown excerpt used for TF–IDF, without boilerplate or related cases."""
    labels = r["ru"]+"\n\n"+r["en"]
    terms = ["`"+term["text"]+"`" for term in r["expressions"]]
    return "\n\n".join([labels,*terms])


def card(r, *, chapter_links=False):
    pages = str(r["page"])+(f'–{r["last"]}' if r["last"]!=r["page"] else "")
    parts = [f'<a id="{r["id"]}"></a>',
             f'### {r["reference"]} · {KINDS[r["kind"]]} · {r["id"]}',
             f'[Пункт BIS]({r["url"]}) · с. {pages} · редакция главы с {r["effective"]}',
             search_fragment(r)]
    if r["review"]:
        parts.append("**Сверить трактовку.** Связанные пункты дают разные способы расчёта.")
    for term in r["expressions"]:
        parts.append("$$\n"+term["tex"]+"\n$$")
        if term.get("inputs"):
            parts.append("Входы и индексы · "+", ".join("`"+s+"`" for s in term["inputs"]))
    if alt := r.get("reconstruction"):
        parts.append("**Гипотеза для сверки округления** · "+", ".join(alt["references"])+"\n\n`"+alt["text"]+"`")
    if r["related"]:
        links=[]
        for other in r["related"]:
            key=other["id"]
            prefix=other["chapter"]+".md" if chapter_links and other["chapter"]!=r["chapter"] else ""
            links.append(f"[{key}]({prefix}#{key})")
        parts.append("Связанные записи · "+" · ".join(links))
    return "\n\n".join(parts)+"\n"


def _chapters(destination, records):
    pages,_ = evidence.read_markdown(basel_markdown.prepare().parent)
    docs = defaultdict(list)
    for ref,first,last,effective,text in basel_markdown.passages(pages):
        docs[ref[:5]].append((ref,first,last,effective,text))
    meta = evidence.shipped()["chapters"]
    grouped = defaultdict(list)
    for r in records:
        grouped[r["reference"]].append(r)
    count = 0
    destination.mkdir()
    for ch,items in docs.items():
        heading = f'# {ch} · [Basel Framework]({meta[ch]["url"]})'
        parts = [heading, CREDIT, "Текст публикации приведён для локальной сверки. "
                 "Примеры отделены от требований. Автоматические проверки не включаются.",
                 "SHA-256 оригинала · `"+basel.PINNED+"`"]
        for ref,first,last,effective,body in items:
            count += int("." in ref)
            key = "#"+ref[3:] if "." in ref else ""
            parts.append(f'## {ref} · с. {first}'+(f"–{last}" if last!=first else ""))
            parts.append(f'[BIS]({meta[ch]["url"]+key}) · редакция с {effective}')
            if body:
                parts.append(literal(fill(body,width=100,break_long_words=False,break_on_hyphens=False)))
            for r in grouped.pop(ref,[]):
                parts.append(card(r,chapter_links=True))
        # Unnumbered templates and subparagraphs have separate anchors. Never
        # attribute a whole table to an arbitrary preceding numbered paragraph.
        for ref in list(grouped):
            if ref[:5]==ch:
                parts.append("## "+ref+" · отдельная привязка")
                parts.extend(card(r,chapter_links=True) for r in grouped.pop(ref))
        (destination/(ch+".md")).write_text("\n\n".join(parts)+"\n",encoding="utf-8")
    if grouped or count!=3460 or set(docs)!=set(meta):
        raise ValueError("Incomplete Basel reader")
    return dict(chapters=len(docs),paragraphs=count)


def _handbook(records):
    by_chapter = defaultdict(list)
    for item in records:
        by_chapter[item["chapter"]].append(item)
    intro = ["# Формулы Basel · DataGuard", CREDIT,
             "Справочник для проверки трактовок. Все записи сохраняются без активации мониторинга. "
             "Напечатанные примеры, обозначения и условия размечены отдельно.",
             "Обозначения · `pct` — проценты, `abs` — модуль, `mean` — среднее. "
             "Одинаковые буквы в разных пунктах могут обозначать разные величины.",
             "## Главы с записями", " · ".join(f"[{ch}](#{ch}) ({len(items)})"
                                             for ch,items in by_chapter.items())]
    for ch,items in by_chapter.items():
        intro.append(f'<a name="{ch}"></a>\n\n## {ch}')
        intro.extend(card(r) for r in items)
    return "\n\n".join(intro)+"\n"


def export(root=evidence.ROOT.parent, *, chapters=False):
    from . import basel_catalogue
    index = basel_catalogue.catalogue_records()
    records = sorted(index,key=lambda r:(r["page"],r["id"]))
    info = dict(records=len(records),expressions=sum(len(r["expressions"]) for r in records),
                kinds=dict(Counter(r["kind"] for r in records)))
    md = _handbook(records).encode()
    metadata = dict(pdf=basel.PINNED,markdown=evidence.shipped()["markdown"],
                    book_sha256=sha256(md).hexdigest(),records=records,credit=CREDIT)
    raw = json.dumps(metadata,ensure_ascii=False,sort_keys=True,allow_nan=False).encode()
    readme = ("# Справочник расчётов Basel\n\nОткрой `formulas.md` и выбери главу. "
              "В `formulas.json` есть деревья выражений, привязки и примеры. "
              "Для начала найди `CRE31-003` и `DIS20-B00205`. "
              "Списки входов требуют проверки области применения и единиц измерения.\n\n"+CREDIT+"\n").encode()
    public = {"formulas.md":md,"formulas.json":raw,"README.md":readme}
    folder = root/"basel-math"
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as temp:
        temp = Path(temp)
        if chapters:
            info.update(_chapters(temp/"chapters",records))
        zip_name = "basel-formulas.zip"
        with ZipFile(temp/zip_name,"w") as archive:
            for name,content in public.items():
                archive.writestr(ZipInfo(name),content,compress_type=ZIP_DEFLATED)
                if name!="README.md":
                    (temp/name).write_bytes(content)
        if chapters:
            target = folder/"chapters"
            target.mkdir(mode=0o700,exist_ok=True)
            if target.is_symlink():
                raise ValueError("Unexpected chapter link")
            for file in (temp/"chapters").glob("*.md"):
                file.replace(target/file.name)
        for name in ("formulas.md","formulas.json"):
            (temp/name).replace(folder/name)
        (temp/zip_name).replace(root/zip_name)
    return info


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chapters",action="store_true",help="Include the private local chapter reader")
    print(json.dumps(export(chapters=parser.parse_args().chapters),ensure_ascii=False))
