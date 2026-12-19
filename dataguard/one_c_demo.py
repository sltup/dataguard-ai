"""Synthetic bank, 1C export and mart. No live credentials or client files."""

import argparse
import csv
import json
from contextlib import closing
from pathlib import Path

from .one_c_files import MART, Movement, parse_statement, read_csv, result

ROOT = Path(__file__).resolve().parents[1] / "configs" / "one_c"
SQL = ROOT / "dwh.sql"
DAY = "2026-11-30"
BANK_DAY = "30.11.2026"
CLIENTS = {"north": "Север", "vector": "Вектор"}
SCENARIOS = {"lost": "Потерян платёж", "offset": "Пропуск и дубль", "unposted": "Документ не проведён",
             "incomplete": "Обрыв выписки", "clean": "Полная поставка"}
# Bank data is separate from the CSV and SQL fixtures. The account numbers are fictional.
BANK = {
    "north": ("00000000000000000001", 100000000, (30000000, -12000000, -3000000)),
    "vector": ("00000000000000000002", 5000000, (2800000, -200000, -100000)),
}


def cases():
    for case in SCENARIOS:
        yield "north", case
    yield "north", "offset_fixed"
    yield "vector", "clean"


def validate(client, case):
    if (client, case) not in cases():
        raise ValueError("Этот сценарий недоступен для выбранного клиента.")


def money(n):
    return f"{n // 100}.{n % 100:02d}"


def bank_file(client, case):
    validate(client, case)
    account, opening, values = BANK[client]
    if case in ("offset", "offset_fixed"):
        values += (-3000000,)
    scope = [f"ДатаНачала={BANK_DAY}", f"ДатаКонца={BANK_DAY}", f"РасчСчет={account}"]
    lines = ["1CClientBankExchange", "ВерсияФормата=1.03", "Кодировка=Windows", "Получатель=DataGuard",
             *scope, "СекцияРасчСчет", *scope, f"НачальныйОстаток={money(opening)}",
             f"ВсегоПоступило={money(sum(n for n in values if n > 0))}",
             f"ВсегоСписано={money(-sum(n for n in values if n < 0))}",
             f"КонечныйОстаток={money(opening + sum(values))}", "КонецРасчСчет"]
    for i, amount in enumerate(values, 101):
        other = f"{i:020d}"
        incoming = amount > 0
        lines.extend(["СекцияДокумент=Платежное поручение", f"Номер={i}", "Дата=29.11.2026",
                      f"Сумма={money(abs(amount))}", f"ПлательщикСчет={other if incoming else account}",
                      "ПлательщикИНН=0000000000", f"ПолучательСчет={account if incoming else other}",
                      "ПолучательИНН=0000000000", ("ДатаПоступило=" if incoming else "ДатаСписано=") + BANK_DAY,
                      "НазначениеПлатежа=Учебная операция", "КонецДокумента"])
    if case != "incomplete":
        lines.append("КонецФайла")
    return ("\r\n".join(lines) + "\r\n").encode("cp1251")


def one_c_file(client, case):
    validate(client, case)
    text = (ROOT / f"{client}.csv").read_text(encoding="utf-8")
    if case == "unposted":
        text = text.replace("120000.00;RUB;1;3", "120000.00;RUB;0;3")
    if case in ("offset", "offset_fixed"):
        text = text.replace(";1;3\n", ";1;4\n")
        text += "north;00000000000000000001;2026-11-30;Списание-004;104;out;30000.00;RUB;1;4\n"
    return text.encode("utf-8")


def read_ledger(raw, account, client):
    return read_csv(raw, account, client, DAY)


def mart_rows(client, account, case, postgres):
    query = """SELECT business_day, doc_no, direction, kopecks FROM dg_demo_movements
               WHERE client=? AND account=? AND version=? AND business_day=? AND currency='RUB'"""
    params = (client, account, case, DAY)
    if postgres is not None:
        postgres.execute(query.replace("?", "%s"), params)
        records = postgres.fetchall()
    else:
        import duckdb
        with closing(duckdb.connect(config={"threads": 1})) as db:
            db.execute(SQL.read_text(encoding="utf-8"))
            records = db.execute(query, params).fetchall()
    return [Movement(d.isoformat(), number, direction, amount) for d, number, direction, amount in records]


def replay(client, case, *, postgres=None):
    validate(client, case)
    account, opening, _ = BANK[client]
    base = {"case": case, "date": DAY, "account": "•••• " + account[-4:], "currency": "RUB"}
    try:
        statement = parse_statement(bank_file(client, case))
        if statement["account"] != account or statement["opening"] != opening:
            raise ValueError("Контрольный срез банка не совпал.")
        posted, pending = read_ledger(one_c_file(client, case), account, client)
    except ValueError as exc:
        return {**base, "status": "incomplete", "detail": str(exc), "break_at": None,
                "sources": {}, "differences": [], "delta": None}
    bank = statement["rows"]
    mart = mart_rows(client, account, case, postgres)
    return result(base, opening, bank, posted, pending, mart)


def export(root):
    root.mkdir(exist_ok=True, parents=True)
    with (root / "dwh.sql").open("xb") as file:
        file.write(SQL.read_bytes())
    for client, case in cases():
        folder = root / client / case
        folder.mkdir(parents=True)
        (folder / "bank.txt").write_bytes(bank_file(client, case))
        (folder / "one_c.csv").write_bytes(one_c_file(client, case))
        account = BANK[client][0]
        rows = mart_rows(client, account, case, None)
        with (folder / "dwh.csv").open("w", newline="", encoding="utf-8") as file:
            writer = csv.writer(file, delimiter=";")
            writer.writerow(MART)
            for row in rows:
                writer.writerow([client, account, row.day, row.number, row.direction, money(row.amount), "RUB", len(rows)])
        (folder / "result.json").write_text(json.dumps(replay(client, case), ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", type=Path, required=True)
    export(parser.parse_args().export)
