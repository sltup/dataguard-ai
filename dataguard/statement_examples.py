"""Generate the statement review register and reproducible, synthetic CSV demonstrations."""
import argparse
import csv
from io import BytesIO, StringIO
from pathlib import Path
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

from . import statement_links as spec, statement_monitor as monitor
from .public_ocr import atomic


def rows(card):
    key=card["key"]
    link=spec.LINKS[key]
    template=card["example"]
    columns=dict.fromkeys(k for row in template for k in row if k.startswith("r"))
    result=[]
    for number,delta in enumerate((0,1,4),start=1):
        for i,source in enumerate(template):
            row=dict(entity_id=f"demo-{number}",date=source["date"],unit="thousands",currency="RUB")
            row.update({name:source.get(name) for name in columns})
            if i==0:
                row["r"+link.left]+=delta
            result.append(row)
    return result


def csv_example(card):
    data=rows(card)
    stream=StringIO(newline="")
    writer=csv.DictWriter(stream,fieldnames=list(data[0]),delimiter=";")
    writer.writeheader()
    writer.writerows(data)
    return stream.getvalue().encode("utf-8-sig")


def register():
    intro="""# Сверка годовой отчётности между формами и периодами

В конце года финансовый отдел собирает баланс, отчёт о финансовых результатах, об изменениях капитала и о движении денег. У НКО есть отдельный сценарий для целевых средств. DataGuard находит суммы для сверки и предлагает, где искать объяснение. Система не даёт правового заключения и не меняет отчётность.

## Как повторить проверку

1. Выполните `python -m dataguard.statement_examples`. В `var/knowledge/statement-examples.zip` появятся этот справочник и 12 учебных CSV. Распакуйте архив.
2. Загрузите `cash.continuity.csv` в песочницу, откройте витрину и запустите анализ. В разделе «Финансовая отчётность» выберите коммерческую организацию, «Сверка форм и годовых остатков», 31 декабря 2025 года и «Преемственность денежных остатков».
3. В первом отчёте на конец 2024 года 930 тыс. ₽. В начале 2025 года у трёх учебных организаций показано 930, 931 и 934 тыс. ₽ соответственно. Предпросмотр покажет одно совпадение, одно возможное округление и одно другое расхождение.
4. Убедитесь, что единицы, состав денег и периметры сравнимы. Укажите интервал и подтвердите мониторинг. Два типа расхождений откроют два отдельных инцидента. Если часть строк исчезнет, сервис предупредит о неполноте и не закроет прежние сигналы.
5. Чтобы увидеть закрытие в учебном примере, после сверки замените файл в том же подключении на проверенный вариант. В реальной работе основанием для исправления служат исходные регистры и пояснения. Совпадение итогов само по себе не доказывает верность данных.

## Какие данные нужны

Поддерживаются полные годовые формы. Каждая запись должна иметь `entity_id`, дату `date` в формате ГГГГ-ММ-ДД и единицу `unit`. Если колонки `currency` нет, используется RUB. Пустая ячейка валюты при наличии колонки требует уточнения. Указанные периметр `perimeter`, область `scope` и деятельность `activity` должны совпадать. Внутри одного года и организации допускается одна версия отчётного набора. Пропущенные значения не заменяются нулями. Расходы и убытки передаются со знаком минус.

| Раскладка | Как задать показатели |
|---|---|
| Одна запись на организацию и дату | `r4450`, `r4500` или `line_4450`, `line_4500` |
| Одна запись на код | `code` и `amount`. Если задана `form`, допустимы balance, profits, equity, flow или funds по принадлежности строки |
| Между годами | Годовой срез и 31 декабря непосредственно предыдущего года. Берётся только та же организация |

Для капитала нужна итоговая графа. Если задана колонка `column`, укажите `total` или «Итого». Подтверждение одной сверки не подключает остальные. Файлы Excel, CSV, JSON, JSONL и XML читаются в песочнице перед запуском. В CSV каждого примера заданы три состояния одной связи. Периоды в таблице обозначают доступную настройку DataGuard.

Если набор содержит признак пересчёта итогов поставщиком `totals_adjustment`, подтвердить сверку можно только при явном отсутствии такой корректировки. Для сопоставления капитала после корректировок за прошлый год с участием 3210 и 3220 в выгрузке с этим признаком нужна первичная форма. Проверьте происхождение полей, не удаляйте признак для обхода предупреждения.

## Что именно сверять
"""
    out=[intro]
    for i,card in enumerate(monitor.catalog(),1):
        key=card["key"]
        link=spec.LINKS[key]
        examples=card["example"]
        org=monitor.ORG[card["organization"]]
        year=int(examples[0]["date"][:4])
        amounts=" + ".join(f"({v})" if v<0 else str(v) for v in link.example_values)
        values=str(examples[0]["r"+link.left])+" ↔ "+amounts
        out.append(f"### {i}. {link.title}\n")
        out.append(f"{org} · {card['since']}–{card['until']} · [Источник для примера]({link.edition(year)})\n")
        out.append(f"В файле `{key}.csv` за {year} год используется привязка **{link.formula}**. "
                   f"Для первой организации получается {values} тыс. ₽. {link.review}\n")
    out.append("## Почему важен год формы\n")
    out.append(f"Сравните [приложение 4 к приказу № 66н]({spec.OLD_CODES}) и "
               f"[приложение 10 к ФСБУ 4/2023]({spec.NEW_CODES}). До смены формата прибыль и убыток "
               "в отчёте об изменениях капитала отражались раздельно. С 2025 года здесь используется "
               "единый подписанный результат. При неоднозначной привязке сначала проверьте редакцию и состав полей.\n")
    out.append(f"[ПБУ 23/2011, п. 22]({spec.CASH_NOTE}) предусматривает раскрытие состава денежных средств и "
               "эквивалентов и их увязку с балансом. Автоматическое сопоставление помогает найти разницу. "
               "Пояснения, изменения классификации, округление и ретроспективный пересчёт требуют проверки человеком.\n")
    return "\n".join(out)


def archive():
    buf=BytesIO()
    with ZipFile(buf,"w") as pack:
        for name,value in [("README.md",register().encode()),*[
                (card["key"]+".csv",csv_example(card)) for card in monitor.catalog()]]:
            pack.writestr(ZipInfo(name),value,compress_type=ZIP_DEFLATED)
    return buf.getvalue()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--docs",action="store_true",help="Rebuild the project manual")
    args=parser.parse_args()
    if args.docs:
        Path("docs/STATEMENT_CHECKS.md").write_text(register())
    folder=Path("var/knowledge")
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    atomic(folder/"statement-examples.zip",archive())
    print(folder/"statement-examples.zip")
