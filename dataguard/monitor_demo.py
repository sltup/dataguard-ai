"""Reproduce failures on owned synthetic Excel imports."""

import os
from datetime import date
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from .excel_source import import_workbook


SCENARIOS = {
    "budget": ("Перерасход при выполненном бюджете", "Бюджет подразделений"),
    "cashflow": ("Пропавший платёж в отчёте ДДС", "Движение денег"),
    "journal": ("Повтор проводки при закрытии дня", "Журнал проводок"),
}


def demo_workbook(scenario, *, faulty=False):
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet.title = SCENARIOS[scenario][1]
    target = date(2026, 11, 30)
    if scenario == "budget":
        sheet.append(["Месяц", "Подразделение", "Статья бюджета", "Вид статьи", "План", "Факт", "Допуск, %"])
        sheet.append([target, "Маркетинг", "Реклама", "Расход", 600000, 720000 if faulty else 600000, 5])
        sheet.append([target, "ИТ", "Лицензии", "Расход", 400000, 280000 if faulty else 400000, 5])
        sheet.append([target, "Продажи", "Сервисные договоры", "Доход", 1500000, 1500000, 0])
    elif scenario == "cashflow":
        sheet.append(["Дата операции", "Валюта", "Поступления", "Выплаты", "Входящий остаток", "Исходящий остаток"])
        sheet.append([target, "RUB", 620000, 0 if faulty else 120000, 800000, 1300000])
        sheet.append([target, "USD", 24000, 18500, 13600, 19100])
    else:
        sheet.append(["Номер операции", "Номер строки", "Дата проводки", "Валюта", "Сумма Дт", "Сумма Кт"])
        sheet.append(["EXP-742", 1, target, "RUB", 43500, None])
        sheet.append(["EXP-742", 1 if faulty else 2, target, "RUB", 43500 if faulty else None, 0 if faulty else 43500])
    content = BytesIO()
    book.save(content)
    return content.getvalue()


def publish_demo(path, scenario, *, faulty):
    target = Path(path)
    with TemporaryDirectory(dir=target.parent) as folder:
        temp = Path(folder) / "next.duckdb"
        import_workbook(demo_workbook(scenario, faulty=faulty), temp)
        os.replace(temp, target)
