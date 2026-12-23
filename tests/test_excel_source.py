import http.client
import importlib.util
import json
import threading
import time as clock
import unittest
from contextlib import closing
from datetime import date, datetime, timezone
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote
from xml.sax.saxutils import escape
from uuid import uuid4
from zipfile import ZipFile

from dataguard.accounting import analyze_sheet, detect_sheet
from dataguard.excel_source import EXCEL_MIME, import_workbook
from dataguard.table_source import profile_monthly_reporting, profile_table
from dataguard.workspace import create_server


HAS_EXCEL = all(importlib.util.find_spec(name) for name in ("duckdb", "openpyxl", "defusedxml", "pytz"))
MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
OFFICE_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE_REL = "http://schemas.openxmlformats.org/package/2006/relationships"


def fixture_xlsx():
    """Make a small OOXML fixture with an uncached formula and a hidden sheet."""
    data = BytesIO()
    rows = []
    for index, values in enumerate([
        ["date", "client_id", "revenue", "valid_from", "valid_to", "recorded_at", "superseded_at", "product_type", "revenue"],
        [date(2026, 8, 31), "001", 100.25, date(2026, 8, 31), None, datetime(2026, 9, 2), None, "mortgage", 100],
        [date(2026, 9, 30), "001", 400.25, date(2026, 9, 30), None, datetime(2026, 10, 2), None, "mortgage", "formula"],
    ], start=1):
        cells = []
        for column, value in zip("ABCDEFGHI", values, strict=True):
            ref = f'{column}{index}'
            if value is None:
                continue
            if value == "formula":
                cells.append(f'<c r="{ref}"><f>1+2</f><v></v></c>')
            elif isinstance(value, date):
                cells.append(f'<c r="{ref}" t="d"><v>{value.isoformat()}</v></c>')
            elif isinstance(value, str):
                cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{escape(value)}</t></is></c>')
            else:
                cells.append(f'<c r="{ref}"><v>{value}</v></c>')
        rows.append(f'<row r="{index}">{"".join(cells)}</row>')
    with ZipFile(data, "w") as archive:
        archive.writestr("[Content_Types].xml", """
            <Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
                <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
                <Default Extension="xml" ContentType="application/xml"/>
                <Override PartName="/xl/workbook.xml"
                          ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
            </Types>""")
        archive.writestr("_rels/.rels",
                         f'<Relationships xmlns="{PACKAGE_REL}"><Relationship Id="rId1" Type="{OFFICE_REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        archive.writestr("xl/workbook.xml", f"""<workbook xmlns="{MAIN}" xmlns:r="{OFFICE_REL}"><sheets>
            <sheet name="Кредиты %" sheetId="1" r:id="rId1"/>
            <sheet name="Скрытый лист" sheetId="2" state="hidden" r:id="rId2"/>
        </sheets></workbook>""")
        archive.writestr("xl/_rels/workbook.xml.rels", f"""<Relationships xmlns="{PACKAGE_REL}">
            <Relationship Id="rId1" Type="{OFFICE_REL}/worksheet" Target="worksheets/sheet1.xml"/>
            <Relationship Id="rId2" Type="{OFFICE_REL}/worksheet" Target="worksheets/sheet2.xml"/>
        </Relationships>""")
        archive.writestr("xl/worksheets/sheet1.xml",
                         f'<worksheet xmlns="{MAIN}"><dimension ref="A1:A1"/><sheetData>{"".join(rows)}</sheetData></worksheet>')
        archive.writestr("xl/worksheets/sheet2.xml", f'<worksheet xmlns="{MAIN}"><sheetData/></worksheet>')
    return data.getvalue()


@unittest.skipUnless(HAS_EXCEL, "install the optional spreadsheet import dependencies")
class ExcelSourceTest(unittest.TestCase):
    def test_accounting_omits_incomplete_groups_and_handles_signed_cashflow(self):
        journal_columns = [(name, "text") for name in ("journal_id", "currency", "debit_amount", "credit_amount")]
        journal = analyze_sheet(detect_sheet(journal_columns), journal_columns, [
            ("one", "USD", 100, None), ("one", None, None, 100),
        ], complete=True)
        checks = {item["id"]: item for item in journal["checks"]}
        self.assertEqual(checks["journal_balance"]["evaluated"], 0)
        self.assertEqual(checks["journal_row_inputs"]["violations"], 1)

        flow_columns = [(name, "text") for name in ("Дата", "Сумма ДДС")]
        flow = analyze_sheet(detect_sheet(flow_columns), flow_columns, [
            ("2026-09-10", "9,50"), ("2026-09-10", "-2.25"), ("2026-09-11", None),
        ], complete=True)
        self.assertEqual(flow["accounting"]["periods"][0]["net"], "7.25")
        self.assertEqual(flow["checks"][0]["violations"], 1)

        flow_columns = [(name, "text") for name in ("Дата", "Поступления", "Выплаты")]
        flow = analyze_sheet(detect_sheet(flow_columns), flow_columns, [
            ("2026-09-11", None, None), ("2026-09-12", 0, None),
        ], complete=True)
        self.assertEqual(flow["checks"][0]["violations"], 1)
        self.assertEqual(flow["accounting"]["periods"][0]["net"], "0")

    def test_imports_journal_and_cashflow_and_checks_the_whole_sheet(self):
        from openpyxl import Workbook

        workbook = Workbook()
        journal = workbook.active
        journal.title = "Лист 12"
        journal.append(["Номер операции", "Номер строки", "Дата проводки", "Сумма Дт", "Сумма Кт"])
        journal.append(["private-doc", 1, "01.09.2026", "1 000,50", None])
        journal.append(["private-doc", 2, "01.09.2026", None, 1000.50])
        journal.append(["private-doc-2", 1, "01.09.2026", 30, None])
        journal.append(["private-doc-2", 1, "01.09.2026", None, 20])
        cashflow = workbook.create_sheet("Лист 15")
        cashflow.append(["Дата операции", "Валюта", "Поступления", "Выплаты", "Входящий остаток", "Исходящий остаток"])
        cashflow.append([date(2026, 9, 1), "RUB", "100,25", 10, 0, "90,25"])
        cashflow.append([date(2026, 9, 2), "USD", 20, 1, 0, 7])
        cashflow.append([date(2026, 9, 3), None, 200, 1, 0, 199])
        content = BytesIO()
        workbook.save(content)
        with TemporaryDirectory() as place:
            path = Path(place) / "accounting.duckdb"
            tables = import_workbook(content.getvalue(), path)
            profile = {"engine": "duckdb", "auth": "LOCAL", "schema": "main",
                       "_sandbox_path": str(path), "sheets": tables}
            report = profile_table(profile, "", journal.title, 1)
            self.assertTrue(report["sample"]["limited"])
            self.assertEqual(report["product"]["id"], "accounting_journal")
            self.assertEqual(report["accounting"]["rows"], 4)
            self.assertTrue(report["accounting"]["complete"])
            self.assertTrue(report["accounting"]["currency_defaulted"])
            checks = {item["id"]: item for item in report["checks"]}
            self.assertEqual(checks["journal_balance"]["evaluated"], 2)
            self.assertEqual(checks["journal_balance"]["violations"], 1)
            self.assertEqual(checks["journal_duplicate_line"]["violations"], 1)
            self.assertNotIn("private-doc", json.dumps(report))

            report = profile_table(profile, "", cashflow.title, 1)
            self.assertEqual(report["product"]["id"], "accounting_cashflow")
            self.assertEqual(report["accounting"]["periods"], [
                {"month": "2026-09", "currency": "RUB", "inflow": "100.25", "outflow": "10", "net": "90.25"},
                {"month": "2026-09", "currency": "USD", "inflow": "20", "outflow": "1", "net": "19"},
            ])
            checks = {item["id"]: item for item in report["checks"]}
            self.assertEqual(checks["cashflow_row_inputs"]["violations"], 1)
            self.assertEqual(checks["cashflow_balance"]["violations"], 1)

    def test_import_preserves_numeric_types_and_uses_existing_analytics(self):
        from duckdb import connect

        with TemporaryDirectory() as place:
            path = Path(place) / "book.duckdb"
            tables = import_workbook(fixture_xlsx(), path)
            self.assertEqual([(t["table"], t["rows"], t["columns"]) for t in tables], [("Кредиты %", 2, 9)])
            with connect(str(path), read_only=True) as db:
                row = db.execute('SELECT client_id, revenue, recorded_at, revenue_2 FROM "Кредиты %" ORDER BY date DESC').fetchone()
                self.assertEqual(row[0], "001")
                self.assertEqual(str(row[1]), "400.25")
                self.assertEqual(row[2], datetime(2026, 10, 2, tzinfo=timezone.utc))
                self.assertIsNone(row[3])
            profile = {"engine": "duckdb", "auth": "LOCAL", "schema": "main", "_sandbox_path": str(path)}
            report = profile_table(profile, "", "Кредиты %", 300)
            self.assertEqual(report["product"]["product_id"], "mortgage")
            self.assertEqual(report["monthly_reporting"]["schema_issues"], [])
            result = profile_monthly_reporting(
                profile, "", table="Кредиты %", metric="revenue", client_id="001",
                target=date(2026, 9, 30), as_of=datetime(2026, 10, 2, tzinfo=timezone.utc),
            )
            self.assertEqual(result["points"][-1]["value"], "400.25")

    def test_structured_sources_share_typed_sandbox_and_do_not_mix_paths(self):
        from dataguard.structured_source import import_records
        from dataguard.excel_source import open_sandbox
        rows = [{"client_id":"001","product":{"product_type":"mortgage","outstanding_principal":-0.01}},
                {"client_id":"002","product":{"product_type":"mortgage","outstanding_principal":240}}]
        with TemporaryDirectory() as place:
            path = Path(place)/"db.duckdb"
            for kind, body in (
                ("json",json.dumps({"rows":rows})),
                ("jsonl","\n".join(map(json.dumps,rows))),
                ("ndjson","\n".join(map(json.dumps,rows))),
                ("xml",'<rows><row client_id="001"><product><product_type>mortgage</product_type>'
                       '<outstanding_principal>-0.01</outstanding_principal></product></row>'
                       '<row client_id="002"><product><product_type>mortgage</product_type>'
                       '<outstanding_principal>240</outstanding_principal></product></row></rows>')):
                sheets = import_records(kind,body.encode(),path,"records")
                self.assertEqual(sheets[0]["rows"],2)
                self.assertEqual(sheets[0]["paths"]["outstanding_principal"],["product","outstanding_principal"])
                with closing(open_sandbox(path, read_only=True)) as db:
                    self.assertEqual(db.execute("SELECT client_id FROM records ORDER BY 1").fetchall(),[("001",),("002",)])
                info = profile_table({"engine":"duckdb", "auth":"LOCAL", "schema":"main","_sandbox_path":str(path)}, "", "records", 10)
                self.assertEqual(info["product"]["id"],"loans")
                self.assertEqual(info["checks"][0]["violations"],1)
            sheets = import_records("json",b'[{"a":{"x":1},"b":{"x":2}}]',path,"records")
            self.assertEqual(sheets[0]["headers"],["a.x","b.x"])

    def test_structured_sources_reject_ambiguous_malformed_and_unsafe_input_before_storage(self):
        from dataguard.structured_source import import_records
        for kind,bad in [("json",'[{"x":1,"x":2}]'),("json",'[{"x":NaN}]'),("json",'[{"x":1e9999}]'),
                         ("json",'[{"x":1,"X":2}]'),("json",'[{"a.b":1,"a":{"b":2}}]'),
                         ("json",'{"rows":[{"x":1}],"other":[{"y":2}]}'),("json",'[{"x":[1,2]}]'),
                         ("jsonl",'{"x":"sensitive-marker"}\n{bad}'),("json",'{"x":'*40+'1'+'}'*40),
                         ("xml",'<!DOCTYPE r [<!ENTITY x "sensitive-marker">]><r><a>&x;</a></r>'),
                         ("xml",'<r><row><a>1</a><a>2</a></row></r>'),
                         ("xml",'<r><row>mixed<a>1</a></row></r>')]:
            with self.subTest(kind=kind,bad=bad), TemporaryDirectory() as place:
                path = Path(place)/"db.duckdb"
                with self.assertRaises(ValueError) as fault:
                    import_records(kind,bad.encode(),path,"records")
                self.assertNotIn("sensitive-marker",str(fault.exception))
                self.assertFalse(path.exists())

    def test_invalid_archive_creates_no_database(self):
        with TemporaryDirectory() as place:
            path = Path(place) / "book.duckdb"
            with self.assertRaisesRegex(ValueError, "xlsx"):
                import_workbook(b"not an Excel file", path)
            self.assertFalse(path.exists())

    def test_upload_profiles_owned_sheet_and_logs_import_without_values(self):
        with TemporaryDirectory() as place, create_server(0, Path(place) / "state.sqlite3") as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            self.addCleanup(worker.join)
            try:
                def call(path, body=None, cookie=None, filename=None):
                    headers = {"Origin": f"http://127.0.0.1:{server.server_port}"}
                    if cookie:
                        headers["Cookie"] = cookie
                    if filename:
                        mime = "application/json" if filename.endswith(".json") else EXCEL_MIME
                        headers.update({"Content-Type": mime, "X-DataGuard-Filename": quote(filename)})
                    elif body is not None:
                        headers["Content-Type"] = "application/json"
                        body = json.dumps(body)
                    with closing(http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as connection:
                        connection.request("POST" if body is not None else "GET", path, body=body, headers=headers)
                        response = connection.getresponse()
                        raw = response.read()
                        if response.getheader("Content-Type") == "application/vnd.apache.parquet":
                            return response.status, response.getheader("Content-Disposition"), raw
                        return response.status, response.getheader("Set-Cookie"), json.loads(raw)

                def signup(name):
                    status, header, _ = call("/api/signup", {"username": name, "password": "excel-qa-password"})
                    self.assertEqual(status, 201)
                    return header.split(";", 1)[0]

                def wait_for_job(job_id, cookie):
                    deadline = clock.monotonic() + 4
                    while clock.monotonic() < deadline:
                        _, _, result = call(f"/api/jobs/{job_id}", cookie=cookie)
                        if result["status"] in {"succeeded", "failed"}:
                            self.assertEqual(result["status"], "succeeded", result)
                            return result
                        clock.sleep(0.02)
                    self.fail("Background job did not finish.")

                owner, other = signup("excel_owner"), signup("excel_other")
                uploader = signup("structured_owner")
                code, _, obj = call("/api/excel", b'[{"product_type":"mortgage","outstanding_principal":-5}]',
                                    uploader, "loans.json")
                self.assertEqual(code, 201, obj)
                target = {"id":obj["id"], "table":"loans", "monitor":True,"interval_seconds":3600}
                self.assertEqual(call("/api/profile",target,owner)[0],404)
                self.assertEqual(call("/api/profile",target,uploader)[2]["checks"][0]["violations"],1)
                self.assertEqual(call("/api/connections/delete",{"id":obj["id"]},uploader)[0],200)
                payload = fixture_xlsx()
                self.assertEqual(call("/api/excel", payload, filename="Книга.xlsx")[0], 401)
                status, _, entry = call("/api/excel", payload, owner, "Книга.xlsx")
                self.assertEqual(status, 201, entry)
                self.assertEqual(entry["engine"], "duckdb")
                self.assertFalse(any(key.startswith("_") for key in entry))
                body = {"id": entry["id"], "table": "Кредиты %"}
                self.assertEqual(call("/api/tables", {"id": entry["id"]}, owner)[2]["tables"], ["Кредиты %"])
                self.assertEqual(call("/api/profile", body, owner)[2]["sample"]["rows"], 2)
                self.assertEqual(call("/api/profile", body, other)[0], 404)
                daily = call("/api/mart-history", {
                    **body, "date": "2026-09-30", "day_column": "date", "mean_column": "revenue", "history_days": 35,
                }, owner)
                self.assertEqual(daily[0], 200, daily[2])
                self.assertFalse(daily[2]["missing_target"])
                request = {**body, "metric": "revenue", "date": "2026-09-30", "as_of": "2026-10-15T00:00:00Z"}
                cohort = call("/api/monthly-cohort", request, owner)
                self.assertEqual(cohort[0], 200, cohort[2])
                self.assertEqual(cohort[2]["coverage"]["comparable_pairs"], 1)
                status, _, job = call("/api/jobs/monthly-cohort", {**request, "request_id": str(uuid4())}, owner)
                self.assertEqual(status, 202, job)
                saved = wait_for_job(job["id"], owner)
                self.assertEqual(saved["result"]["coverage"]["comparable_pairs"], 1)
                self.assertEqual(call(f"/api/jobs/{job['id']}/parquet", cookie=owner)[0], 404)
                status, _, export_job = call("/api/jobs/monthly-cohort", {
                    **request, "parquet": True, "request_id": str(uuid4()),
                }, owner)
                self.assertEqual(status, 202)
                export = wait_for_job(export_job["id"], owner)
                self.assertFalse(export["cached"])
                self.assertEqual(export["result"]["parquet"]["rows"], 1)
                parquet_url = f"/api/jobs/{export_job['id']}/parquet"
                status, disposition, raw = call(parquet_url, cookie=owner)
                self.assertEqual(status, 200)
                self.assertTrue(disposition.startswith("attachment;"))
                self.assertEqual((raw[:4], raw[-4:]), (b"PAR1", b"PAR1"))
                self.assertEqual(call(parquet_url, cookie=other)[0], 404)
                _, _, cached_export = call("/api/jobs/monthly-cohort", {
                    **request, "parquet": True, "request_id": str(uuid4()),
                }, owner)
                self.assertTrue(cached_export["cached"])
                self.assertEqual(call(f"/api/jobs/{cached_export['id']}/parquet", cookie=owner)[2], raw)
                artifact = next(Path(place).glob("state.sqlite3.reports/*/*.parquet"))
                artifact.unlink()
                self.assertEqual(call(parquet_url, cookie=owner)[0], 404)
                _, _, rebuilt = call("/api/jobs/monthly-cohort", {
                    **request, "parquet": True, "request_id": str(uuid4()),
                }, owner)
                rebuilt = wait_for_job(rebuilt["id"], owner)
                self.assertFalse(rebuilt["cached"])
                self.assertEqual(call(f"/api/jobs/{rebuilt['id']}/parquet", cookie=owner)[2], raw)
                self.assertEqual(call("/api/excel", b"bad", owner, "невалидная.xlsx")[0], 400)
                self.assertEqual(len(call("/api/connections", cookie=owner)[2]), 1)
                audit = call("/api/import-log", cookie=owner)[2]
                self.assertEqual([event["status"] for event in audit], ["rejected", "imported"])
                self.assertEqual(call("/api/import-log", cookie=other)[2], [])
                self.assertNotIn("400.25", json.dumps(audit))
                sandbox_files = list(Path(place).glob("state.sqlite3.excel/*/*.duckdb"))
                self.assertEqual(len(sandbox_files), 1)
                self.assertEqual(call("/api/connections/delete", {"id": entry["id"]}, other)[0], 404)
                self.assertTrue(sandbox_files[0].is_file())
                self.assertEqual(call("/api/connections/delete", {"id": entry["id"]}, owner)[0], 200)
                self.assertFalse(sandbox_files[0].exists())
                status, _, reimported = call("/api/excel", payload, owner, "Копия.xlsx")
                self.assertEqual(status, 201, reimported)
                status, _, cache_hit = call("/api/jobs/monthly-cohort", {
                    **request, "id": reimported["id"], "request_id": str(uuid4()),
                }, owner)
                self.assertEqual(status, 202)
                self.assertEqual(cache_hit["status"], "succeeded", cache_hit)
                self.assertTrue(cache_hit["cached"])
                self.assertEqual(call(f"/api/jobs/{cache_hit['id']}", cookie=owner)[2]["result"], saved["result"])
                self.assertEqual(call(f"/api/jobs/{cache_hit['id']}", cookie=other)[0], 404)
            finally:
                server.shutdown()


class BudgetTest(unittest.TestCase):
    fields = ("Месяц", "ЦФО", "Статья бюджета", "Вид статьи", "План", "Факт", "Допуск, %", "Валюта")

    def analyze(self, rows, fields=None, complete=True):
        columns = [(name, "text") for name in (fields or self.fields)]
        layout = detect_sheet(columns)
        self.assertIsNotNone(layout)
        return analyze_sheet(layout, columns, rows, complete=complete)

    def test_budget_distinguishes_income_expenses_and_does_not_net_departments(self):
        report = self.analyze([
            ("2026-11", "Продажи", "Реклама", "Расход", "100,00", "105,01", "5%", "руб."),
            ("30.11.2026", "ИТ", "Лицензии", "Расходы", 100, "94.99", "", "RUB"),
            ("2026-11", "Продажи", "Сервис", "Доход", 100, 95, 5, "EUR"),
            ("2026-11", "Продажи", "Комиссия", "Доходы", 100, "99.99", None, "USD"),
            ("2026-12", "ИТ", "Техника", "Расход", 0, 10, 5, "RUB"),
            ("2026-12", "ИТ", "Прочее", "Прочее", 1, 200, None, "RUB"),
        ])
        self.assertEqual(report["product"]["id"], "finance_budget")
        budget = report["budget"]
        items = {x["item"]: x for x in budget["items"]}
        self.assertEqual(items["Реклама"]["variance"], "5.01")
        self.assertEqual(items["Реклама"]["variance_pct"], "5.01")
        self.assertEqual(items["Реклама"]["status"], "breach")
        self.assertEqual(items["Лицензии"]["status"], "within")
        self.assertEqual(items["Сервис"]["status"], "within")
        self.assertEqual(items["Комиссия"]["status"], "breach")
        self.assertEqual(items["Техника"]["status"], "breach")
        self.assertIsNone(items["Техника"]["variance_pct"])
        self.assertEqual(items["Прочее"]["status"], "unknown")
        total = next(t for t in budget["totals"] if t["currency"] == "RUB" and t["month"] == "2026-11")
        self.assertEqual((total["plan"], total["actual"], total["variance"], total["breaches"]), ("200", "200", "0", 1))
        check = next(c for c in report["checks"] if c["id"] == "budget_variance")
        self.assertEqual((check["evaluated"], check["violations"]), (5, 3))

    def test_budget_refuses_ambiguous_columns_and_excludes_duplicate_or_invalid_cells(self):
        columns = lambda fields: [(name, "text") for name in fields]
        for names in [self.fields[:2] + self.fields[3:], self.fields + ("budget_amount",),
                      self.fields + ("Валюта отчёта",), ("План", "Факт", "Дата")]:
            self.assertIsNone(detect_sheet(columns(names)))
        row = ("2026-10", "Центр", "Аренда", "Расход", 100, 120, 0, "RUB")
        report = self.analyze([row, row, ("2026-10", "Юг", "Связь", "Расход", 500, None, 0, "RUB"),
                               ("2026-10", "Запад", "Сырьё", "Расход", 50, 180, "-1%", "USD")])
        self.assertEqual(report["budget"]["items"], [])
        self.assertEqual(report["budget"]["excluded"], 4)
        checks = {x["id"]: x for x in report["checks"]}
        self.assertEqual(checks["budget_duplicate"]["violations"], 1)
        self.assertEqual(checks["budget_inputs"]["violations"], 2)
        self.assertEqual(checks["budget_variance"]["evaluated"], 0)
        self.assertEqual(self.analyze([row], complete=False)["budget"]["totals"], [])
        self.assertEqual(self.analyze([row], self.fields[:4] + ("План EUR", "Факт USD") + self.fields[6:])["budget"]["items"], [])

    def test_csv_budget_full_sheet_default_rubles_and_no_guessing_from_item(self):
        from dataguard.excel_source import import_csv
        raw = ("report_month;department;budget_item;budget_amount;actual_amount\n"
               "2026-10;Ops;Travel;100;129,50\n2026-10;HR;Payroll;150;141\n").encode()
        with TemporaryDirectory() as place:
            path = Path(place) / "finance.duckdb"
            sheets = import_csv(raw, path, "X42")
            profile = {"engine":"duckdb", "auth":"LOCAL", "schema":"main", "_sandbox_path":str(path), "sheets":sheets}
            info = profile_table(profile, "", sheets[0]["table"], 1)
            self.assertTrue(info["sample"]["limited"])
            self.assertEqual(info["mart"]["product_id"], "finance_budget")
            self.assertEqual(len(info["budget"]["items"]), 2)
            self.assertTrue(all(i["currency"] == "RUB" and i["status"] == "unknown" for i in info["budget"]["items"]))
            self.assertEqual(info["budget"]["totals"][0]["variance"], "20.5")


    def test_native_excel_percentage_is_a_rate_and_not_one_hundredth_of_it(self):
        from openpyxl import Workbook
        book = Workbook()
        tab = book.active
        tab.append(list(self.fields))
        tab.append(["2026-10", "Центр", "Аренда", "Расход", 100, 105, 0.05, "RUB"])
        tab["G2"].number_format = "0.00%"
        raw = BytesIO()
        book.save(raw)
        with TemporaryDirectory() as place:
            path = Path(place) / "budget.duckdb"
            sheets = import_workbook(raw.getvalue(), path)
            profile = {"engine":"duckdb", "auth":"LOCAL", "schema":"main", "_sandbox_path":str(path), "sheets":sheets}
            item = profile_table(profile, "", tab.title, 1)["budget"]["items"][0]
            self.assertEqual((item["tolerance_pct"], item["status"]), ("5", "within"))


    def test_management_result_is_scoped_and_withheld_for_incomplete_data(self):
        rows = [("2026-10", "Центр", "Аренда", "Расход", 100, 120, None, "RUB"),
                ("2026-10", "Центр", "Услуги", "Доход", 135, "149.01", None, "RUB"),
                ("2026-10", "Юг", "Сервис", "Доход", 110, 150, None, "EUR"),
                ("2026-11", "Юг", "Связь", "Расход", 5, 6, None, "EUR")]
        budget = self.analyze(rows)["budget"]
        self.assertEqual(budget["results"], [{"month":"2026-10", "currency":"RUB",
                                               "plan":"35", "actual":"29.01", "variance":"-5.99"}])
        self.assertFalse(self.analyze(rows, complete=False)["budget"]["results"])
        self.assertFalse(self.analyze(rows + [rows[0]])["budget"]["results"])
        self.assertFalse(self.analyze(rows + [("2026-10", "Центр", "Прочее", "", 0, 100, 0, "RUB")])["budget"]["results"])


class DebtTest(unittest.TestCase):
    fields = ("Дата среза", "Контрагент", "Идентификатор обязательства", "Вид задолженности",
              "Дата оплаты по договору", "Остаток задолженности", "Валюта")

    def report(self, rows, complete=True, fields=None):
        columns = [(name, "text") for name in (fields or self.fields)]
        layout = detect_sheet(columns)
        self.assertIsNotNone(layout)
        return analyze_sheet(layout, columns, rows, complete=complete)

    def test_age_buckets_as_of_each_snapshot_and_currency(self):
        def line(key, due, value, direction="Дебиторская", currency="RUB", as_of="2026-11-30", client="Север"):
            return (as_of, client, key, direction, due, value, currency)
        rows = [line("1", "2026-11-30", 100), line("2", "2026-11-29", 20),
                line("3", "2026-10-31", 30), line("4", "2026-10-30", 31),
                line("5", "2026-10-01", 60), line("6", "2026-09-30", 61),
                line("7", "2026-09-01", 90), line("8", "2026-08-31", 91, client="Юг"),
                line("9", "2026-12-01", 10), line("10", "2026-01-01", 0),
                line("1", "2026-11-30", 50, "Кредиторская"),
                line("1", "2026-11-29", 12, currency="EUR"),
                line("1", "2026-11-30", 25, as_of="2026-12-01")]
        report = self.report(rows)
        self.assertEqual(report["product"]["id"], "finance_debt")
        series = {(x["date"], x["currency"], x["kind"]): x for x in report["debt"]["groups"]}
        group = series["2026-11-30", "RUB", "receivable"]
        self.assertEqual(group["buckets"], ["110", "50", "91", "151", "91"])
        self.assertEqual((group["balance"], group["overdue"], group["open_count"]), ("493", "383", 9))
        self.assertEqual(group["counterparties"][0], {"name":"Север","balance":"402","overdue":"292"})
        self.assertEqual(series["2026-11-30", "RUB", "payable"]["overdue"], "0")
        self.assertEqual(series["2026-11-30", "EUR", "receivable"]["overdue"], "12")
        self.assertEqual(series["2026-12-01", "RUB", "receivable"]["overdue"], "25")
        self.assertEqual(report["debt"]["excluded"], 0)

    def test_invalid_duplicate_and_partial_data_do_not_produce_financial_totals(self):
        row = ("2026-11-30", "Север", "001", "Дебиторская", "2026-11-20", 150, "RUB")
        rows = [row, row, ("2026-11-30", "Север", "002", "Кредиторская", "2026-11", 100, "RUB"),
                ("2026-11-30", "Север", "003", "Прочее", "2026-11-20", 300, "RUB")]
        report = self.report(rows)
        self.assertEqual(report["debt"]["groups"], [])
        self.assertEqual(report["debt"]["excluded"], 4)
        checks = {x["id"]: x for x in report["checks"]}
        self.assertEqual(checks["debt_duplicate"]["violations"], 1)
        self.assertEqual(checks["debt_inputs"]["violations"], 2)
        self.assertFalse(self.report([row], complete=False)["debt"]["groups"])
        for names in (self.fields + ("due_date",), self.fields + ("Контрагент_2",), self.fields[1:]):
            self.assertIsNone(detect_sheet([(name, "text") for name in names]))

    def test_full_csv_profile_and_zero_balance(self):
        from dataguard.excel_source import import_csv
        raw = ("snapshot_date;counterparty;obligation_id;debt_type;due_date;outstanding_balance\n"
               "2026-11-30;Север;0001;receivable;2026-10-01;110,50\n"
               "2026-11-30;Юг;0002;payable;2026-11-29;0\n").encode()
        with TemporaryDirectory() as place:
            path = Path(place) / "debts.duckdb"
            sheets = import_csv(raw, path, "Долги")
            profile = {"engine":"duckdb", "auth":"LOCAL", "schema":"main", "_sandbox_path":str(path), "sheets":sheets}
            result = profile_table(profile, "", sheets[0]["table"], 1)
            self.assertTrue(result["sample"]["limited"])
            self.assertTrue(result["accounting"]["complete"])
            self.assertTrue(result["accounting"]["currency_defaulted"])
            groups = {x["kind"]: x for x in result["debt"]["groups"]}
            self.assertEqual(groups["receivable"]["overdue"], "110.5")
            self.assertEqual(groups["payable"]["open_count"], 0)


class SalesTest(unittest.TestCase):
    fields = ("Месяц", "Группа продукции", "Выручка", "Себестоимость продаж", "Валовая прибыль", "Валюта")

    def analyze(self, rows, complete=True):
        columns = [(name, "text") for name in self.fields]
        layout = detect_sheet(columns)
        self.assertIsNotNone(layout)
        return analyze_sheet(layout, columns, rows, complete=complete)

    def test_weighted_margin_and_monthly_drivers_only_with_previous_month(self):
        rows = [("2026-12", "А", "100", 50, 50, "RUB"), ("2026-12", "Б", 900, 600, 300, "RUB"),
                ("2027-01", "А", "200,25", 190, "10.25", "RUB"), ("2027-01", "Б", 900, 620, 280, "RUB"),
                ("2027-01", "Б", 0, 10, -10, "EUR"), ("2027-03", "Б", 200, 190, 10, "RUB")]
        report = self.analyze(rows)
        self.assertEqual(report["product"]["id"], "finance_sales")
        series = {(x["month"], x["currency"]): x for x in report["sales"]["periods"]}
        jan = series["2027-01","RUB"]
        self.assertEqual((jan["revenue"],jan["profit"],jan["margin"]), ("1100.25","290.25","26.38"))
        self.assertEqual((jan["revenue_delta"],jan["profit_delta"]), ("100.25","-59.75"))
        self.assertEqual(jan["drivers"][0], {"name":"А","change":"-39.75"})
        self.assertIsNone(series["2027-03","RUB"]["profit_delta"])
        self.assertIsNone(series["2027-01","EUR"]["margin"])
        self.assertEqual(series["2026-12","RUB"]["margin"], "35")

    def test_sales_rejects_bad_totals_and_partial_or_ambiguous_sheet(self):
        row = ("2026-11", "Услуги", 100, 80, 20, "RUB")
        for rows, code in [([row,row],"sales_duplicate"), ([row[:4]+(21,"RUB")],"sales_profit"),
                           ([row[:3]+(None,20,"RUB")],"sales_inputs")]:
            report = self.analyze(rows)
            self.assertFalse(report["sales"]["periods"])
            self.assertEqual(next(x for x in report["checks"] if x["id"]==code)["violations"], 1)
        self.assertFalse(self.analyze([row], complete=False)["sales"]["periods"])
        for extra in ("revenue", "Выручка_2", "currency"):
            self.assertIsNone(detect_sheet([(x,"text") for x in self.fields + (extra,)]))

    def test_sales_csv_no_reported_profit(self):
        from dataguard.excel_source import import_csv
        raw = b"report_month;product_group;revenue;cogs\n2026-10;A;100;90\n2026-10;B;300;160\n"
        with TemporaryDirectory() as place:
            path = Path(place) / "sales.duckdb"
            sheets = import_csv(raw, path, "X")
            profile = {"engine":"duckdb", "auth":"LOCAL", "schema":"main", "_sandbox_path":str(path), "sheets":sheets}
            info = profile_table(profile, "", sheets[0]["table"], 1)
            period = info["sales"]["periods"][0]
            self.assertEqual((period["currency"],period["profit"]), ("RUB","150"))
