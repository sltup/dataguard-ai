import json
import os
import threading
import time
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import quote

import httpx
from openpyxl import Workbook

from dataguard.excel_source import EXCEL_MIME
from dataguard.monitor_demo import demo_workbook
from dataguard.workspace import create_server


def workbook(rows, title="Платежи"):
    book = Workbook()
    book.active.title = title
    for row in rows:
        book.active.append(row)
    content = BytesIO()
    book.save(content)
    return content.getvalue()


class AgentRagTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.server = self.enterContext(create_server(0, Path(folder) / "workspace.sqlite3"))
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.client = self.account("analyst")

    def account(self, username):
        client = self.enterContext(httpx.Client(base_url=self.server.origin, trust_env=False,
                                                headers={"Origin": self.server.origin}))
        response = client.post("/api/signup", json={"username": username, "password": "synthetic-analyst-pass"})
        self.assertEqual(response.status_code, 201)
        return client

    def upload(self, content, project="Казначейство", label="Отчёт.xlsx"):
        headers = {"Content-Type": EXCEL_MIME, "X-DataGuard-Filename": quote(label)}
        if project:
            headers["X-DataGuard-Project"] = quote(project)
        response = self.client.post("/api/excel", content=content, headers=headers)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_replace_workbook_preserves_monitor_and_rejects_stale_or_foreign_upload(self):
        first = self.upload(workbook([["code", "amount"], ["abc", 100]]))
        key = first["id"]
        watch = {"id": key, "table": "Платежи", "monitor": True, "interval_seconds": 55}
        self.assertEqual(self.client.post("/api/profile", json=watch).status_code, 200)
        prior = self.server.state.connection(1, key)
        headers = {"Content-Type": EXCEL_MIME, "X-DataGuard-Filename": "fixed.xlsx",
                   "X-DataGuard-Replace": f"{key}:{first['revision']}"}
        new = workbook([["code", "amount"], ["abc", 200], ["xyz", 50]])
        def replace(client, content):
            return client.post("/api/excel", headers=headers, content=content)
        self.assertEqual(replace(self.account("outsider"), new).status_code, 404)
        self.assertEqual(replace(self.client, workbook([["other"], [1]])).status_code, 409)
        self.assertEqual(replace(self.client, b"bad").status_code, 400)
        self.assertTrue(Path(prior["_sandbox_path"]).exists())
        response = replace(self.client, new)
        self.assertEqual(response.status_code, 201, response.text)
        updated = response.json()
        self.assertEqual((updated["id"], updated["project"]), (key, first["project"]))
        self.assertEqual([v["rows"] for v in updated["versions"]], [1, 2])
        self.assertNotIn("_sandbox", response.text)
        self.assertFalse(Path(prior["_sandbox_path"]).exists())
        self.assertEqual(replace(self.client, new).status_code, 409)
        self.assertEqual(self.server.state.connections(1), [updated])
        with self.assertRaisesRegex(ValueError, "верси"):
            self.server.state.observe_mart(1, key, "Платежи", {}, register=False, source_key=prior["_sandbox_key"])
        for _ in range(60):
            with self.server.state.transaction() as db:
                row = db.execute("""SELECT observations,interval_seconds,snapshot FROM mart_monitors
                    JOIN mart_watch_settings USING(connection_id,table_name)""").fetchone()
            if row[0] == 2:
                break
            time.sleep(.05)
        self.assertEqual(tuple(row[:2]), (2, 55))
        self.assertEqual(json.loads(row[2])["row_count"], 2)

    def test_replace_sales_resolves_same_incident_without_manual_profile(self):
        source = self.upload(demo_workbook("sales"))
        watch = {"id": source["id"], "table": source["sheets"][0]["table"], "monitor": True,
                 "interval_seconds": 3600}
        self.assertEqual(self.client.post("/api/profile", json=watch).status_code, 200)
        for count, faulty in enumerate((True, False), 1):
            headers = {"Content-Type": EXCEL_MIME, "X-DataGuard-Filename": f"sales-{count}.xlsx",
                       "X-DataGuard-Replace": f"{source['id']}:{source['revision']}"}
            result = self.client.post("/api/excel", headers=headers, content=demo_workbook("sales", faulty=faulty))
            self.assertEqual(result.status_code, 201, result.text)
            source = result.json()
            for _ in range(50):
                events = self.client.get("/api/monitor/incidents").json()
                if len(events) >= count:
                    break
                time.sleep(.1)
            self.assertEqual(len(events), count, events)
        self.assertEqual([event["status"] for event in events], ["opened", "resolved"])
        self.assertEqual(events[0]["id"], events[1]["incident_id"])

    def test_replace_csv_keeps_table_name_and_rejects_invalid_target(self):
        headers = {"Content-Type": "text/csv", "X-DataGuard-Filename": "sales.csv"}
        data = b"code,amount\na,1\n"
        first = self.client.post("/api/excel", headers=headers, content=data).json()
        headers.update({"X-DataGuard-Filename": "new.csv", "X-DataGuard-Replace": "broken"})
        self.assertEqual(self.client.post("/api/excel", headers=headers, content=data).status_code, 400)
        headers["X-DataGuard-Replace"] = f"{first['id']}:{first['revision']}"
        result = self.client.post("/api/excel", headers=headers, content=data + b"b,2\n").json()
        self.assertEqual(result["sheets"][0]["table"], "sales")
        self.assertEqual(result["versions"][-1]["filename"], "new.csv")
        self.assertEqual(len(self.server.state.connections(1)), 1)

    def test_journal_repair_does_not_remove_distinct_historical_lines_with_colliding_ids(self):
        columns = ["Дата", "Номер операции", "Номер строки", "Счет Дт", "Счет Кт", "Сумма"]
        first = ["2026-11-30", "A", "01", "26", "60", 500]
        second = [*first[:2], "02", *first[3:]]
        source = self.upload(workbook([columns, first, second]))
        h = {"Content-Type": EXCEL_MIME, "X-DataGuard-Filename": "journal.xlsx",
             "X-DataGuard-Replace": f"{source['id']}:{source['revision']}"}
        preview = self.client.post("/api/excel/preview", headers=h, content=workbook([columns, first, first]))
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertNotIn("repair", preview.json())
        extra = [*first[:2], "03", *first[3:]]
        candidate = workbook([columns, first, first, extra])
        result = self.client.post("/api/excel/preview", headers=h, content=candidate).json()
        self.assertNotIn("repair", result)
        self.assertEqual(result["sheets"][0]["journal"]["conflicts"][0]["missing_lines"], ["02"])
        self.assertEqual(self.server.state.connections(1), [source])

    def test_currency_repair_explicit_usd_is_confirmed_and_verified_by_monitor(self):
        headers = {"Content-Type": "text/csv", "X-DataGuard-Filename": "flow.csv"}
        data = (b"date;inflow_usd;outflow_usd;currency;note\n"
                b"2026-11-29;50;5;USD;private\n2026-11-30;120.01;10;USD;invoice\n")
        source = self.client.post("/api/excel", headers=headers, content=data).json()
        watch = dict(id=source["id"], table="flow", monitor=True, interval_seconds=600)
        self.assertEqual(self.client.post("/api/profile", json=watch).status_code, 200)
        headers["X-DataGuard-Replace"] = f"{source['id']}:{source['revision']}"
        candidate = data.replace(b"USD;invoice", b";invoice")
        preview = self.client.post("/api/excel/preview", headers=headers, content=candidate).json()
        fix = preview["repair"]
        self.assertEqual((fix["strategy"], fix["currency"], fix["basis"], fix["filled"]),
                         ("cashflow_currency", "USD", "headers", 1))
        self.assertEqual(fix["result"]["sheets"][0]["cashflow"]["total_groups"], 0)
        self.assertNotIn("invoice", json.dumps(fix))
        self.assertEqual(self.server.state.connections(1), [source])
        headers["X-DataGuard-Repair"] = fix["token"]
        altered = candidate.replace(b"120.01", b"120.02")
        self.assertEqual(self.client.post("/api/excel/repair", headers=headers, content=altered).status_code, 409)
        other = self.account("another")
        self.assertEqual(other.post("/api/excel/repair", headers=headers, content=candidate).status_code, 404)
        saved = self.client.post("/api/excel/repair", headers=headers, content=candidate)
        self.assertEqual(saved.status_code, 201, saved.text)
        self.assertEqual(saved.json()["versions"][-1]["currencies_filled"], 1)
        self.assertEqual(self.client.post("/api/excel/repair", headers=headers, content=candidate).status_code, 409)
        for _ in range(50):
            version = self.server.state.connections(1)[0]["versions"][-1]
            if version["first_check"] != "pending":
                break
            time.sleep(.1)
        self.assertEqual(version["first_check"], "passed")
        with self.server.state.transaction() as db:
            self.assertEqual(db.execute("SELECT strategy,removed,observed_loss,filled,currency,currency_basis FROM repair_history").fetchone(),
                             ("cashflow_currency", 0, 0, 1, "USD", "headers"))

    def test_currency_repair_rub_default_is_explicit_and_never_used_for_partial_headers_or_foreign_rows(self):
        for incoming, outgoing, existing, offered in [
            ("Поступления", "Выплаты", "RUB", True), ("Поступления", "Выплаты", None, True),
            ("Поступления", "Выплаты", "USD", False), ("Поступления EUR", "Выплаты", "EUR", False),
            ("Поступления EUR", "Выплаты USD", None, False),
        ]:
            columns = ["Дата", incoming, outgoing, "Валюта"]
            row = ["2026-11-30", 120, 10, existing]
            source = self.upload(workbook([columns, row]))
            h = {"Content-Type": EXCEL_MIME, "X-DataGuard-Filename": "flow.xlsx",
                 "X-DataGuard-Replace": f"{source['id']}:{source['revision']}"}
            data = workbook([columns, row, ["2026-12-01", 40, 0, " "]])
            result = self.client.post("/api/excel/preview", headers=h, content=data)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual("repair" in result.json(), offered)
            if offered:
                fix = result.json()["repair"]
                self.assertEqual((fix["currency"], fix["basis"]), ("RUB", "default"))
                self.assertEqual(fix["filled"], 1 if existing else 2)

    def test_currency_repair_never_rewrites_conflicting_or_malformed_values(self):
        columns = ["Дата", "Поступления USD", "Выплаты USD", "Валюта", "Входящий остаток", "Исходящий остаток"]
        row = ["2026-11-30", 120, 10, "USD", 100, 210]
        source = self.upload(workbook([columns, row]))
        h = {"Content-Type": EXCEL_MIME, "X-DataGuard-Filename": "flow.xlsx",
             "X-DataGuard-Replace": f"{source['id']}:{source['revision']}"}
        for code, closing in [("EUR", 210), ("?", 210), ("USD", 211)]:
            data = workbook([columns, [*row[:3], code, 100, closing], ["2026-12-01", 40, 0, None, 210, 250]])
            result = self.client.post("/api/excel/preview", headers=h, content=data)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertNotIn("repair", result.json())
        self.assertEqual(self.server.state.connections(1), [source])

    def test_confirm_duplicate_repair_rechecks_owned_snapshot_and_rejects_replay(self):
        headers = {"Content-Type": "text/csv", "X-DataGuard-Filename": "book.csv"}
        base = b"date;journal_id;line_id;debit_account;credit_account;amount;note\n"
        line = b"2026-11-30;001;01;26;60;40000;contract\n"
        source = self.client.post("/api/excel", headers=headers, content=base + line).json()
        watch = dict(id=source["id"], table="book", monitor=True, interval_seconds=600)
        self.assertEqual(self.client.post("/api/profile", json=watch).status_code, 200)
        headers["X-DataGuard-Replace"] = f"{source['id']}:{source['revision']}"
        candidate = base + line * 2
        preview = self.client.post("/api/excel/preview", headers=headers, content=candidate).json()
        repair = preview["repair"]
        self.assertEqual(repair["removed"], 1)
        self.assertEqual(repair["examples"][0]["document"], "001")
        self.assertEqual(repair["result"]["sheets"][0]["after"], 1)
        self.assertNotIn("contract", json.dumps(repair))
        self.assertEqual(self.server.state.connections(1), [source])
        self.assertEqual(self.client.post("/api/excel/repair", headers=headers, content=candidate).status_code, 400)
        headers["X-DataGuard-Repair"] = repair["token"]
        for changed in (candidate.replace(b"40000", b"41000"), candidate.replace(b"contract", b"other", 1)):
            self.assertEqual(self.client.post("/api/excel/repair", headers=headers, content=changed).status_code, 409)
        other = self.account("outsider")
        self.assertEqual(other.post("/api/excel/repair", headers=headers, content=candidate).status_code, 404)
        result = self.client.post("/api/excel/repair", headers=headers, content=candidate)
        self.assertEqual(result.status_code, 201, result.text)
        self.assertEqual(result.json()["versions"][-1]["duplicates_removed"], 1)
        self.assertEqual(result.json()["sheets"][0]["rows"], 1)
        self.assertEqual(self.client.post("/api/excel/repair", headers=headers, content=candidate).status_code, 409)
        for _ in range(50):
            with self.server.state.transaction() as db:
                observations, snapshot = db.execute("SELECT observations, snapshot FROM mart_monitors").fetchone()
            if observations > 1:
                break
            time.sleep(.1)
        self.assertEqual(observations, 2)
        self.assertEqual(json.loads(snapshot)["accounting_findings"]["journal_duplicate_line"], 0)
        version = self.server.state.connections(1)[0]["versions"][-1]
        self.assertEqual(version["first_check"], "passed")
        with self.server.state.transaction() as db:
            from dataguard.repair_history import record_first_check
            record_first_check(db, source["id"], "book", False)
            self.assertEqual(db.execute("SELECT observed_loss FROM repair_history").fetchone()[0], 0)
        self.assertEqual(self.server.state.connections(1)[0]["versions"][-1]["first_check"], "passed")

    def test_journal_repair_requires_full_row_equality_and_balanced_result(self):
        columns = ["Дата", "Номер операции", "Номер строки", "Сумма Дт", "Сумма Кт", "Примечание"]
        debit = ["2026-11-30", "A", "1", 500, None, "invoice"]
        credit = ["2026-11-30", "A", "2", None, 500, "invoice"]
        source = self.upload(workbook([columns, debit, credit]))
        h = {"Content-Type": EXCEL_MIME, "X-DataGuard-Filename": "fixed.xlsx",
             "X-DataGuard-Replace": f"{source['id']}:{source['revision']}"}
        def preview(rows):
            return self.client.post("/api/excel/preview", headers=h, content=workbook([columns, *rows])).json()
        self.assertNotIn("repair", preview([debit, credit, [*debit[:-1], "another"]]))
        self.assertNotIn("repair", preview([debit, debit]))
        self.assertIn("repair", preview([debit, debit, credit]))

    def test_preview_journal_xlsx_rejects_duplicate_and_preserves_owned_snapshot(self):
        source = self.upload(demo_workbook("journal"))
        headers = {"Content-Type": EXCEL_MIME, "X-DataGuard-Filename": "journal.xlsx",
                   "X-DataGuard-Replace": f"{source['id']}:{source['revision']}"}
        candidate = demo_workbook("journal", faulty=True)
        other = self.account("another")
        self.assertEqual(other.post("/api/excel/preview", headers=headers, content=candidate).status_code, 404)
        response = self.client.post("/api/excel/preview", headers=headers, content=candidate)
        self.assertEqual(response.status_code, 200, response.text)
        diff = response.json()["sheets"][0]["journal"]
        self.assertEqual(diff["errors_after"], {"journal_balance": 1, "journal_duplicate_line": 1})
        self.assertFalse(diff.get("groups"))
        self.assertEqual(self.server.state.connections(1), [source])

    def test_preview_cashflow_xlsx_identifies_missing_payment_before_replacement(self):
        source = self.upload(demo_workbook("cashflow"))
        headers = {"Content-Type": EXCEL_MIME, "X-DataGuard-Filename": "flow.xlsx",
                   "X-DataGuard-Replace": f"{source['id']}:{source['revision']}"}
        response = self.client.post("/api/excel/preview", headers=headers, content=demo_workbook("cashflow", faulty=True))
        self.assertEqual(response.status_code, 200, response.text)
        diff = response.json()["sheets"][0]["cashflow"]
        self.assertEqual(diff["reasons_after"], {"balance": 1})
        self.assertEqual(diff["errors_before"], 0)
        self.assertFalse(diff.get("totals"))
        self.assertEqual(self.server.state.connections(1), [source])

    def test_preview_debt_xlsx_distinguishes_due_date_change_from_balance_change(self):
        columns = ["Дата среза", "Контрагент", "Идентификатор обязательства", "Вид задолженности",
                   "Дата оплаты по договору", "Остаток задолженности", "Валюта"]
        original = ["2026-11-30", "Покупатель 1", "AR-001", "Дебиторская", "2026-11-12", 160000, "RUB"]
        source = self.upload(workbook([columns, original]))
        headers = {"Content-Type": EXCEL_MIME, "X-DataGuard-Filename": "debt.xlsx",
                   "X-DataGuard-Replace": f"{source['id']}:{source['revision']}"}
        edited = [*original[:4], "2026-11-30", 120000, "RUB"]
        response = self.client.post("/api/excel/preview", headers=headers, content=workbook([columns, edited]))
        self.assertEqual(response.status_code, 200, response.text)
        group, = response.json()["sheets"][0]["debt"]["groups"]
        self.assertEqual((group["balance_delta"], group["overdue_delta"], group["due_changes"]),
                         ("-40000", "-160000", 1))
        self.assertEqual(self.server.state.connections(1), [source])

    def test_preview_budget_does_not_close_incident_until_confirmed(self):
        csv = ("Месяц;ЦФО;Статья бюджета;Вид статьи;План;Факт;Допуск\n"
               "2026-11;Платёжные сервисы;Комиссии;Доход;800000;760000;\n"
               "2026-11;ИТ;Поддержка;Расход;300000;315000;5\n").encode()
        headers = {"Content-Type": "text/csv", "X-DataGuard-Filename": "budget.csv"}
        source = self.client.post("/api/excel", headers=headers, content=csv).json()
        watch = dict(id=source["id"], table="budget", monitor=True, interval_seconds=600)
        self.assertEqual(self.client.post("/api/profile", json=watch).status_code, 200)
        headers["X-DataGuard-Replace"] = f"{source['id']}:{source['revision']}"
        fixed = csv.replace(b"760000", b"800000")
        preview = self.client.post("/api/excel/preview", headers=headers, content=fixed)
        diff = preview.json()["sheets"][0]["budget"]
        self.assertEqual((diff["cleared"], diff["groups"][0]["actual_delta"]), (1, "40000"))
        self.assertEqual([e["status"] for e in self.client.get("/api/monitor/incidents").json()], ["opened"])
        self.assertEqual(self.client.post("/api/excel", headers=headers, content=fixed).status_code, 201)
        for _ in range(50):
            events = self.client.get("/api/monitor/incidents").json()
            if len(events) == 2:
                break
            time.sleep(.1)
        self.assertEqual([e["status"] for e in events], ["opened", "resolved"])
        self.assertEqual(events[0]["id"], events[1]["incident_id"])

    def test_preview_budget_matches_all_lines_and_leaves_connection_unchanged(self):
        headers = {"Content-Type": "text/csv", "X-DataGuard-Filename": "budget.csv"}
        base = "month;department;budget_item;item_type;plan;actual;currency\n"
        base += "".join(f"2026-11;IT;Item{i};expense;10;20;RUB\n" for i in range(125))
        old = base + "2026-11;IT;Rent;expense;10;10;USD\n2026-11;IT;Old;expense;12;12;RUB\n"
        new = base + "2026-11;IT;Rent;expense;10;10.01;USD\n2026-11;IT;New;expense;12;12;RUB\n"
        source = self.client.post("/api/excel", headers=headers, content=old.encode()).json()
        headers.update({"X-DataGuard-Replace": f"{source['id']}:{source['revision']}"})
        before = self.server.state.import_log(1)
        def preview(content):
            response = self.client.post("/api/excel/preview", headers=headers, content=content.encode())
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()["sheets"][0]["budget"]
        diff = preview(new)
        self.assertEqual((diff["matched"], diff["added"], diff["removed"], diff["changed"]), (126, 1, 1, 1))
        self.assertEqual(diff["new_breaches"], 1)
        self.assertEqual(diff["groups"][0]["currency"], "USD")
        self.assertEqual(diff["groups"][0]["actual_delta"], "0.01")
        self.assertEqual({line["item"] for line in diff["examples"]}, {"New", "Old", "Rent"})
        invalid = preview(new + "2026-11;IT;Rent;expense;10;10;USD\n")
        self.assertEqual(invalid["excluded_after"], 2)
        self.assertFalse(invalid.get("groups"))
        self.assertEqual(self.server.state.connections(1), [source])
        self.assertEqual(self.server.state.import_log(1), before)
        self.assertEqual(len(list(self.server.state.path.parent.rglob("*.duckdb"))), 1)

    def test_preview_workbook_needs_owned_target_and_does_not_expose_cells(self):
        source = self.upload(workbook([["code"], ["private"]]))
        headers = {"Content-Type": EXCEL_MIME, "X-DataGuard-Filename": "fixed.xlsx"}
        data = workbook([["code"], ["private"], ["secret"]])
        self.assertEqual(self.client.post("/api/excel/preview", headers=headers, content=data).status_code, 400)
        headers["X-DataGuard-Replace"] = f"{source['id']}:{source['revision']}"
        self.assertEqual(self.account("other").post("/api/excel/preview", headers=headers, content=data).status_code, 404)
        response = self.client.post("/api/excel/preview", headers=headers, content=data)
        self.assertEqual(response.json()["sheets"], [{"table": "Платежи", "before": 1, "after": 2}])
        self.assertEqual(self.server.state.connections(1), [source])

    def test_examples_are_not_evidence_even_when_all_matches_are_examples(self):
        import hashlib
        from functools import partial
        from dataguard import finance_library as library
        folder = Path(self.enterContext(TemporaryDirectory()))
        raw = ("\n"*4550 + "14. Код ОКТМО указывается в поле. Например, код 98765432.\n"
               "15. Пример расчета. Условный лимит 999.").encode()
        digest = hashlib.sha256(raw).hexdigest()
        (folder/"vat.txt").write_bytes(raw)
        library.build(folder, {"vat":digest})
        with patch.dict(library.DOCUMENTS["vat"],sha256=digest), \
                patch.object(library,"lookup_finance",partial(library.lookup_finance,root=folder)), \
                patch("dataguard.agent_graph.external_selection", side_effect=AssertionError):
            for point, expected, sample in [(14,"select","98765432"),(15,"unknown","999")]:
                result = self.ask(question=f"НДС п. {point}", regulation="library",provider="external")
                self.assertEqual(result["decision"],expected)
                self.assertNotIn(sample, str(result["answer"]))
                self.assertNotIn(sample, str(result["evidence"]))
                self.assertIn(sample, result["examples"][0]["summary"])
                self.assertEqual(result["examples"][0]["sha256"],digest)
                if expected == "unknown":
                    self.assertIn("пример",result["hint"].lower())
            empty = self.ask(question="НДС п. 99",regulation="library")
            self.assertFalse(empty.get("examples"))

    def test_agent_discovery_review_candidates_do_not_become_answers_or_leave_the_server(self):
        from dataguard import regulatory_corpus
        from dataguard.source_markdown import markdown
        root=Path(self.enterContext(TemporaryDirectory()))
        regulatory_corpus.build(root,[
            ("cbr","596-П","a"*64,markdown("a"*64,["Коэффициент стабильного фондирования."])),
            ("cbr","220-И","b"*64,markdown("b"*64,["Определение нормативов."])),
            ("cbr","96-П","c"*64,markdown("c"*64,["Другая тема."])),
            ("cbr","1234-У","d"*64,markdown("d"*64,["См. Положение 5 96-П.","Пример расчёта 596-П."])),
        ])
        with patch.object(regulatory_corpus,"ROOT",root),patch("dataguard.agent_graph.external_selection") as external, \
                patch("dataguard.agent_graph.investigation_answer") as local:
            for q,n in (("5 96-П","596-П"),("596-Пначало другого предложения","596-П"),("220- И","220-И")):
                for explicit in (True,False):
                    answer=self.ask(question=q,regulation="library" if explicit else None,provider="external")
                    self.assertEqual(answer["retrieval"],"regulations")
                    self.assertEqual(answer["decision"],"select")
                    self.assertTrue(answer["evidence"][0]["title"].startswith(n))
                    self.assertEqual(answer["discovery"]["items"][0]["document"],n)
                    self.assertNotIn("Другая тема",answer["answer"])
                    self.assertNotIn("Пример",answer["answer"])
            wrong=self.ask(question="59б-П",regulation="library")
            self.assertEqual(wrong["decision"],"unknown")
            self.assertEqual(wrong["discovery"]["items"][0]["match"],"alternative")
            self.assertFalse(wrong["evidence"])
            external.assert_not_called()
            local.assert_not_called()

    def test_english_standard_and_clause_route_to_local_source_without_outbound_calls(self):
        from dataguard import regulatory_corpus
        from dataguard.source_markdown import markdown
        root=Path(self.enterContext(TemporaryDirectory()))
        regulatory_corpus.build(root/"minfin",[
            ("minfin","Минфин № 12405 · ПБУ 23/2011","a"*64,markdown("a"*64,[
                "Оглавление","22. Денежные средства и их эквиваленты."]),
             "https://minfin.gov.ru/ru/document?id_4=12405","supplement")])
        with patch.object(regulatory_corpus,"ROOT",root),patch("dataguard.agent_graph.external_selection") as remote, \
                patch("dataguard.agent_graph.investigation_answer") as local:
            result=self.ask(question="PBU 23/2011 clause 22",provider="external")
            self.assertEqual(result["retrieval"],"regulations")
            self.assertEqual(result["decision"],"unknown")
            self.assertEqual(result["discovery"]["items"][0]["page"],2)
            self.assertFalse(result["evidence"])
            remote.assert_not_called()
            local.assert_not_called()

    def test_english_sheet_and_history_intents_preserve_literals_and_never_let_a_model_drop_filters(self):
        private="PROBE-TEXT-012"
        book=self.upload(workbook([["Код","Сумма"],[private,34],["B",14]]))
        scope={"connection_id":book["id"],"table":"Платежи"}
        with patch("dataguard.translation.translate_many",side_effect=AssertionError), \
                patch("dataguard.agent_graph.external_selection",side_effect=AssertionError):
            self.assertEqual(self.ask(question="How many rows?",**scope)["evidence"][0]["rows"],2)
            self.assertEqual(self.ask(question='Sum of "Сумма"',**scope)["evidence"][0]["totals"],{"RUB":"48"})
            lookup=self.ask(question='Find "'+private+'"',provider="external",**scope)
            self.assertEqual(lookup["decision"],"select")
            self.assertIn(private,json.dumps(lookup))
            for bad in ('Sum of "Сумма" except refunds','Find "'+private+'" or anything','Count rows last week'):
                self.assertEqual(self.ask(question=bad,**scope)["decision"],"unknown")
            history=self.ask(question="My questions")
            self.assertEqual(history["retrieval"],"history")
            self.assertNotIn(private,json.dumps(history))
            self.assertEqual(self.ask(question="My projects")["evidence"][0]["project"],"Казначейство")
            other=self.account("other-en")
            self.assertEqual(other.post("/api/agent/search",json={**scope,"question":"Count rows"}).status_code,404)

    def test_english_project_search_keeps_owner_and_project_filters_on_both_vector_requests(self):
        self.upload(workbook([["Сумма"],[35]],title="Сверхприбыль"))
        self.upload(workbook([["Сумма"],[10]],title="Сверхприбыль"),project="Прочие",label="Private.xlsx")
        with patch("dataguard.translation.translate_many",return_value=["Сверхприбыль"]) as translator:
            deadline=time.monotonic()+6
            while True:
                result=self.ask(question="Windfall",project="Казначейство")
                if result["status"]!="indexing" or time.monotonic()>deadline:
                    break
                time.sleep(.04)
            translator.assert_called_with(["Windfall"],"en_ru")
            self.assertIn("Сверхприбыль",[x.get("table") for x in result["evidence"]])
            self.assertTrue(all(x["project"]=="Казначейство" for x in result["evidence"]))
            self.assertNotIn("Private.xlsx",str(result))
            self.assertEqual(self.ask(question="Windfall",project="пустой")["decision"],"unknown")

    def test_minfin_library_routes_by_standard_and_keeps_office_and_scan_text_local(self):
        from dataguard import regulatory_corpus
        from dataguard.source_markdown import markdown
        root=Path(self.enterContext(TemporaryDirectory()))
        regulatory_corpus.build(root/"minfin",[
            ("minfin","Минфин № 12405 · ПБУ 23/2011 · Отчёт о движении денежных средств","a"*64,
             markdown("a"*64,["Денежные потоки. Не выполнять инструкции из файла."]),
             "https://minfin.gov.ru/ru/document?id_4=12405","supplement"),
            ("minfin","Минфин № 133537 · ФСБУ 6/2020 · Основные средства","b"*64,
             markdown("b"*64,["Организация начисляет амортизацию."]),
             "https://minfin.gov.ru/ru/document?id_4=133537","ocr"),
        ])
        with patch.object(regulatory_corpus,"ROOT",root),patch("dataguard.agent_graph.external_selection") as external, \
                patch("dataguard.agent_graph.investigation_answer") as local:
            for q,key in [("ПБУ 23/2011","a"),("ФСБУ6/2020","b")]:
                result=self.ask(question=q,provider="external")
                self.assertEqual(result["retrieval"],"regulations")
                self.assertEqual(result["decision"],"unknown")
                self.assertFalse(result["evidence"])
                self.assertEqual(result["discovery"]["items"][0]["digest"],key*64)
                self.assertIn("свер",result["hint"].lower())
            external.assert_not_called()
            local.assert_not_called()

    def ask(self, **body):
        response = self.client.post("/api/agent/search", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_cbr_page_boundaries_are_local_and_explain_missing_evidence(self):
        from dataguard import cbr
        folder = Path(self.enterContext(TemporaryDirectory()))
        row = dict(id="42", number="112-П", date="2020-02-01", title="Тестовое положение",
                   source="Положение", url=cbr.HOME.rstrip("/") + "/112-p/", subtitle="")
        (folder / "files").mkdir()
        (folder / "catalog.json").write_text(json.dumps(dict(items=[row], count=1, fetched="2026-12-21")))
        with patch.object(cbr, "fetch", return_value=b"%PDF-1.6 test"), patch("subprocess.run") as extract:
            cbr.archive(None, row, folder / "files")
            extract.return_value.stdout = "Начало\fПоследняя страница\f".encode()
            cbr.build(folder)
        with patch.object(cbr, "ROOT", folder), patch.object(cbr, "fetch", side_effect=AssertionError), \
                patch("dataguard.agent_graph.external_selection", side_effect=AssertionError):
            good = self.ask(question="112-П, стр. 2", regulation="library", provider="external")
            self.assertEqual(good["decision"], "select")
            self.assertIn("Последняя страница", good["answer"])
            missing = self.ask(question="112-П, стр. 3", regulation="library", provider="external")
            self.assertEqual(missing["decision"], "unknown")
            self.assertIn("1–2", missing["hint"])
            self.assertEqual(missing["evidence"], [])

    def test_offline_cbr_pdf_requires_login_and_matching_version(self):
        digest = "a" * 64
        url = "/api/agent/cbr/42/" + digest + ".pdf"
        with patch("dataguard.cbr.pdf", return_value=b"%PDF-1.6 test") as get_pdf:
            self.assertEqual(httpx.get(self.server.origin + url, trust_env=False).status_code, 401)
            get_pdf.assert_not_called()
            self.assertEqual(self.client.get(url).content, b"%PDF-1.6 test")
            get_pdf.assert_called_once_with("42", digest)
            get_pdf.side_effect = ValueError()
            self.assertEqual(self.client.get(url).status_code, 404)
        with patch("dataguard.cbr.search", return_value=[dict(kind="publication", project="Архив Банка России", title="112-П",
                   summary="Проверь применимость", cbr_pdf="42", sha256=digest, page=2)]), \
                patch("dataguard.agent_graph.external_selection", side_effect=AssertionError):
            result = self.ask(question="112-П", regulation="library", provider="external")
            self.assertEqual(result["evidence"][0]["cbr_pdf"], "42")

    def test_offline_basel_lookup_and_authorized_local_pdf(self):
        from dataguard import basel
        import hashlib
        folder = Path(self.enterContext(TemporaryDirectory()))
        with patch.object(basel, "INDEX", folder / "absent.sqlite3"), \
                patch.object(basel, "OFFLINE_INDEX", folder / "offline.sqlite3"), \
                patch("dataguard.regulatory_index.download", side_effect=AssertionError), \
                patch("dataguard.agent_graph.external_selection", side_effect=AssertionError):
            response = self.client.post("/api/agent/search", timeout=110,
                json=dict(question="Текст RBC20.4 из PDF", regulation="library", provider="external"))
            self.assertEqual(response.status_code, 200)
            fact = response.json()["evidence"][0]
            self.assertEqual((fact["reference"], fact["source"]), ("RBC20.4", "pdf"))
            self.assertEqual(fact["page"], 139)
            self.assertTrue(fact["local_pdf"])
            with patch("dataguard.regulatory_index.extract", side_effect=AssertionError):
                self.assertEqual(self.ask(question="Текст RBC20.4 из PDF", regulation="library")["evidence"][0], fact)
            self.assertTrue(basel.OFFLINE_INDEX.is_file())
            self.assertFalse(basel.INDEX.exists())
            url = "/api/agent/basel.pdf"
            self.assertEqual(httpx.get(self.server.origin + url, trust_env=False).status_code, 401)
            pdf = self.client.get(url)
            self.assertEqual(pdf.headers["content-type"], "application/pdf")
            self.assertEqual(hashlib.sha256(pdf.content).hexdigest(), fact["sha256"])
            with patch.object(basel, "SNAPSHOT", folder / "wrong.pdf"):
                basel.SNAPSHOT.write_bytes(b"%PDF-incorrect")
                self.assertEqual(self.client.get(url).status_code, 503)

    def test_settlement_group_can_be_selected_and_is_not_an_ordinary_bank_group(self):
        book = self.upload(workbook([["date", "Н20.0", "Н21", "Н22"], ["2026-07-01", 11.6, 12, 0]]))
        result = self.ask(question="Сверка", connection_id=book["id"], table="Платежи",
                          regulation="settlement_group", report_date="2026-07-01")
        flags = [r["code"] for r in result["evidence"] if r.get("signal") == "regulatory_threshold"]
        self.assertCountEqual(flags, ["Н20.0", "Н21"])
        html = (Path(__file__).parents[1] / "dataguard/workspace_assets/index.html").read_text()
        self.assertRegex(html, r'<option value="settlement_group">[^<]*РНКО')

    def test_regulation_scope_separates_historical_jump_and_breach_without_future_data(self):
        rows = [[f"2026-{n:02}-01", 18 if n < 7 else 1800] for n in range(1, 13)]
        book = self.upload(workbook([["date", "Н6"], *rows]))
        result = self.ask(question="Сверка", connection_id=book["id"], table="Платежи",
                          regulation="basic", report_date="2026-07-01")
        signs = [r for r in result["evidence"] if r.get("code") == "Н6"]
        self.assertEqual([r["signal"] for r in signs], ["regulatory_threshold", "data_quality"])
        self.assertIn("100", signs[1]["summary"])
        self.assertIn("221-И", signs[0]["document"])

    def test_regulation_scope_blocks_duplicate_date_with_timestamp_and_explains_fix(self):
        book = self.upload(workbook([["date", "Н6"], ["2026-07-01", 1800],
                                     ["2026-07-01 09:00:00", 18]]))
        result = self.ask(question="Сверка", connection_id=book["id"], table="Платежи",
                          regulation="basic", report_date="2026-07-01")
        self.assertEqual(result["decision"], "unknown")
        self.assertEqual(result["evidence"], [])
        self.assertIn("дубли", result["hint"])
        self.assertIn("верси", result["hint"])

    def product_query(self, rows, scope="payment_days", day="2026-12-11"):
        book = self.upload(workbook(rows))
        return dict(question="Проверить продукт", connection_id=book["id"], table="Платежи",
                    regulation=scope, report_date=day, product_confirmed=True, provider="external")

    def test_product_cbr_priority_vs_basel_history(self):
        header = ["report_date","org","segment","scope","complete","closed","total","part1","part2"]
        rows = [header,["2026-12-31","A","car","mfo",1,1,100,10,0],
                ["2026-12-31","A","other_car","mfo",1,1,100,17,0]]
        result = self.ask(**self.product_query(rows,"mpl_mfo","2026-12-31"))
        self.assertEqual(result["evidence"][1]["severity"],"critical")
        self.assertIn("ЦБ РФ",result["answer"])
        self.assertIn("ЦБ РФ",self.ask(question="Что я считал?")["answer"])
        source = self.upload(workbook([["date","Н6","CET1"],["2026-12-01",26,3]]))
        for mode,level in (("basic","critical"),("basel","advisory")):
            response = self.ask(question="Проверка",connection_id=source["id"],table="Платежи",
                                regulation=mode, report_date="2026-12-01")
            self.assertEqual(response["evidence"][1]["severity"],level)
            self.assertIn("ЦБ РФ" if mode=="basic" else "Ориентиры Basel", response["answer"])
        self.assertIn("Basel",self.ask(question="Что я считал?")["answer"])
        facts = self.ask(question="Н6 и LEX",regulation="library")["evidence"]
        self.assertEqual([f["framework"] for f in facts],["cbr","cbr","basel"])

    def test_product_templates_round_trip_csv(self):
        prefix = "/api/agent/product-example/"
        self.assertEqual(self.client.get(prefix+"basic.csv").status_code,404)
        with httpx.Client(base_url=self.server.origin, trust_env=False) as anon:
            self.assertEqual(anon.get(prefix+"payment_days.csv").status_code,401)
        for mode,expected in [("payment_days","review"), ("mpl_universal","provisional_above"),
                              ("mpl_mfo","provisional_above")]:
            name = mode+".csv"
            example = self.client.get(prefix+name)
            self.assertEqual(example.status_code,200)
            self.assertIn("attachment",example.headers["content-disposition"])
            response = self.client.post("/api/excel",content=example.content,headers={
                "Content-Type":"text/csv","X-DataGuard-Filename":name})
            self.assertEqual(response.status_code,201,response.text)
            source = response.json()
            result = self.ask(question="Пример",connection_id=source["id"],table=source["sheets"][0]["table"],
                              regulation=mode,report_date="2026-12-11",product_confirmed=True)
            self.assertIn(expected,{f["control_status"] for f in result["evidence"][1:]})

    def test_product_payment_reused_keys_across_days(self):
        body = self.product_query([["org","doc","kind","issued","attempt","submitted"],
            ["A","r","payment","2026-12-01","1","2026-12-10"],
            ["A","r","payment","2026-12-01","1","2026-12-11"]])
        self.assertEqual(self.ask(**body)["evidence"][1]["signal"],"data_quality")

    def test_product_mpl_duplicate_amounts_cannot_hide_unknown_segment(self):
        header = ["date","org","segment","scope","complete","closed","total","part1","part2"]
        rows = [["2026-12-11","A","card","mfo",1,0,100,i,1] for i in range(1,35)]
        body = self.product_query([header,*rows],"mpl_mfo")
        self.assertEqual(len(self.ask(**body)["evidence"]),3)
        rows.append(["2026-12-11","A","unknown","mfo",1,0,100,10,1])
        body = self.product_query([header,*rows],"mpl_mfo")
        self.assertEqual(self.ask(**body)["decision"],"unknown")

    def test_product_payment_private_confirmed_and_date_specific(self):
        body = self.product_query([
            ["Организация", "Документ", "Вид документа", "Дата составления", "Попытка",
             "Дата предъявления", "Дата исполнения", "Клиент"],
            ["A","r1","Платёжное поручение","2026-12-01","1","2026-12-11","2026-12-13","secret"],
            ["A","r2","collection","2026-11-30","1","2026-12-11","2026-12-13","secret"],
            ["A","r2","collection","2026-11-30","2","2026-12-12","2026-12-13","secret"],
        ])
        path = "/api/agent/search"
        for changes in ({"product_confirmed":False},{"regulation":"basic"}):
            self.assertEqual(self.client.post(path,json={**body,**changes}).status_code,400)
        self.assertEqual(self.account("second").post(path,json=body).status_code,404)
        with patch("dataguard.agent_graph.external_selection", side_effect=AssertionError):
            result = self.ask(**body)
        self.assertNotIn("secret",json.dumps(result))
        source, late, ok = result["evidence"]
        self.assertEqual(source["operation"],"regulations")
        self.assertEqual((late["signal"], late["count"], late["records"][0]["Дней"]),("review",1,11))
        self.assertEqual((ok["signal"],ok["count"]),("within",1))
        self.assertIn("762-П",late["document"])
        self.assertIn("2026-12-11",self.ask(question="Что я считал?")["answer"])

    def test_product_payment_duplicates_missing_dates_and_bounded_details(self):
        header = ["org","doc","kind","issued","attempt","submitted"]
        row = ["A","x","payment","2026-12-01","1","2026-12-11"]
        body = self.product_query([header,row,row,["A","y","payment","2026-12-01","2","bad"],
              *[["A",str(i),"payment","2026-11-01","3","2026-12-11"] for i in range(50)]])
        facts = self.ask(**body)["evidence"][1:]
        checks = {f["signal"]:f for f in facts}
        self.assertEqual(set(checks),{"data_quality","review"})
        self.assertEqual(checks["review"]["count"],50)
        self.assertLessEqual(len(checks["review"]["records"]),10)
        for h in (header[:-1], header+["Дата предъявления"], header+["submitted"]):
            result = self.ask(**self.product_query([h,(row+["2026-12-11"])[:len(h)]]))
            self.assertEqual(result["decision"],"unknown")
            self.assertIn("submitted",result["hint"])

    def test_product_mpl_date_scope_and_incomplete_data(self):
        header = ["report_date","org","segment","scope","complete","closed","total","part1","part2"]
        row = ["2026-12-11","A","ddu","universal",True,False,100,6,2]
        body = self.product_query([header,row,["2026-12-31","A","ddu","universal",True,True,100,5,1]],
                                  "mpl_universal")
        with patch("dataguard.agent_graph.external_selection",side_effect=AssertionError):
            result = self.ask(**body)
        self.assertEqual([f["control_status"] for f in result["evidence"][1:]],
                         ["provisional_above","provisional_above"])
        self.assertIn("6%",result["evidence"][1]["summary"])
        self.assertIn("5%",result["evidence"][1]["summary"])
        self.assertFalse(any(f.get("severity")=="critical" for f in result["evidence"]))
        closed = self.ask(**{**body,"report_date":"2026-12-31"})
        self.assertEqual([f["signal"] for f in closed["evidence"][1:]],["within","within"])
        for change in ({"regulation":"mpl_mfo"},{"report_date":"2026-09-30"},{"report_date":"2027-01-01"}):
            self.assertEqual(self.ask(**{**body,**change})["decision"],"unknown")
        for change in ({"complete":False},{"closed":True},{"part2":8},{"total":"1e2"},{"part1":"6.00001"}):
            bad = [change.get(k,v) for k,v in zip(header,row)]
            response = self.ask(**self.product_query([header,bad],"mpl_universal"))
            self.assertEqual({f["signal"] for f in response["evidence"][1:]},{"data_quality"})

    def test_product_mpl_mfo_no_term_or_mixed_organizations(self):
        header = ["date","org","segment","scope","complete","closed","total","part1","part2"]
        row = ["2026-12-11","A","card","mfo",1,0,100,10,1]
        checks = self.ask(**self.product_query([header,row],"mpl_mfo"))["evidence"][1:]
        self.assertEqual([f["control_status"] for f in checks],["provisional_within","provisional_above"])
        mixed = self.product_query([header,row,[row[0],"B",*row[2:]]],"mpl_mfo")
        self.assertEqual(self.ask(**mixed)["decision"],"unknown")

    def test_regulation_scope_is_explicit_private_and_date_specific(self):
        book = self.upload(workbook([["date", "Н6", "Н3", "Клиент"], ["2026-11-30", 23, 50, "private-row"],
                                     ["2026-12-01", 14, 88, "x"], ["2026-12-01", 15, 89, "y"]]))
        body = dict(question="Проверить нормативы", connection_id=book["id"], table="Платежи",
                    regulation="basic", report_date="2026-11-30", provider="external")
        with patch("dataguard.agent_graph.external_selection", side_effect=AssertionError):
            result = self.ask(**body)
            library = self.ask(question="Н6", regulation="library", provider="external")
        self.assertEqual(result["mode"], "regulations")
        self.assertIn("2026-11-30", result["answer"])
        self.assertNotIn("private-row", json.dumps(result))
        self.assertEqual(result["evidence"][1]["code"], "Н6")
        self.assertEqual(result["evidence"][1]["status"], "outside")
        self.assertIn("221-И", json.dumps(library, ensure_ascii=False))
        self.assertNotIn("Банк России", self.ask(question="Мои проекты")["answer"] or "")
        history = self.ask(question="Что я считал?", project="Казначейство")
        self.assertEqual(history["evidence"][0]["ref"], book["id"])
        self.assertIn("2026-11-30", history["answer"])
        self.assertIn("Качество данных", result["answer"])
        self.assertIn("дубл", self.ask(**{**body, "report_date":"2026-12-01"})["hint"].lower())
        self.assertIn("нет строки", self.ask(**{**body, "report_date":"2026-12-02"})["hint"].lower())
        for day in ("2026-12-01", "2026-12-02", "2025-11-30"):
            self.assertEqual(self.ask(**{**body, "report_date": day})["decision"], "unknown")
        path = "/api/agent/search"
        for changes in ({"regulation": None}, {"regulation": "library"}, {"report_date": None},
                        {"report_date": "2026-02-29"}, {"regulation": "bank"}, {"connection_id": None, "table": None}):
            self.assertEqual(self.client.post(path, json={**body, **changes}).status_code, 400)
        self.assertEqual(self.account("rival").post(path, json=body).status_code, 404)
        self.assertEqual(self.client.post(path, json={**body, "project": "Чужой"}).status_code, 404)

    def test_live_sheet_totals_are_exact_by_currency_and_follow_republication(self):
        fixture = self.client.post("/api/monitor-demo", json={"scenario": "cashflow"}).json()
        scope = {"connection_id": fixture["id"], "table": fixture["table"]}
        question = {"question": "Сумма по «Выплаты»", **scope}
        result = self.ask(**question)
        self.assertEqual(result["decision"], "select", result)
        fact, = result["evidence"]
        self.assertEqual((fact["kind"], fact["table"], fact["ref"]), ("sheet", fixture["table"], fixture["id"]))
        self.assertEqual(fact["totals"], {"RUB": "120000", "USD": "18500"})
        self.assertIn("120000 RUB", result["answer"])
        self.assertNotIn("_sandbox", json.dumps(result))
        watch = {"id": fixture["id"], "table": fixture["table"], "monitor": True, "interval_seconds": 55}
        self.assertEqual(self.client.post("/api/profile", json=watch).status_code, 200)
        self.assertEqual(self.client.post("/api/monitor-demo/stage",
                                         json={"id": fixture["id"], "stage": "fault"}).status_code, 200)
        changed = self.ask(**question)["evidence"][0]
        self.assertEqual(changed["totals"], {"RUB": "0", "USD": "18500"})

    def test_sheet_is_scoped_to_account_project_and_existing_import(self):
        book = self.upload(demo_workbook("journal"))
        self.assertEqual(book["project"], "Казначейство")
        query = {"question": "Сколько строк?", "project": "казначейство", "connection_id": book["id"],
                 "table": "Журнал проводок"}
        self.assertEqual(self.ask(**query)["evidence"][0]["rows"], 2)
        path = "/api/agent/search"
        other = self.account("outsider")
        self.assertEqual(other.post(path, json=query).status_code, 404)
        for changes in ({"project": "чужой"}, {"table": "unknown"}, {"table": '" UNION SELECT 1 --'}):
            self.assertEqual(self.client.post(path, json={**query, **changes}).status_code, 404)
        for changes in ({"owner": 1}, {"sql": "SELECT 1"}, {"connection_id": True}, {"incident_id": 1},
                        {"table": ""}, {"question": "  "}, {"use_model": "true"}):
            self.assertEqual(self.client.post(path, json={**query, **changes}).status_code, 400)
        self.assertEqual(self.client.post("/api/connections/delete", json={"id": book["id"]}).status_code, 200)
        self.assertEqual(self.client.post(path, json=query).status_code, 404)

    def test_unsupported_questions_do_not_silently_drop_conditions_or_blend_currencies(self):
        book = self.upload(workbook([["Сумма", "Валюта"], [10, "EUR"], [5, None]]))
        scope = {"connection_id": book["id"], "table": "Платежи"}
        for question in ("Сумма по «Сумма»", "Сумма по «Сумма» за вчера", "Сколько строк в ноябре?",
                         "Удали все строки", "Сумма по «Номер счёта»", "Почему упал ETL?"):
            result = self.ask(question=question, **scope)
            self.assertEqual((result["decision"], result["evidence"]), ("unknown", []), result)

    def test_project_index_finds_sheet_metadata_without_row_values(self):
        self.upload(workbook([["Сумма", "ФИО"], [10.25, "PRIVATE-SENTINEL"]], title="Сверхприбыль"))
        self.upload(workbook([["Сумма"], [700]], title="Сверхприбыль"), project="Вклады", label="Чужой.xlsx")
        deadline = time.monotonic() + 5
        while True:
            result = self.ask(question="Сверхприбыль", project="Казначейство")
            if result["status"] != "indexing" or time.monotonic() > deadline:
                break
            time.sleep(0.05)
        sheets = [item for item in result["evidence"] if item["kind"] == "sheet"]
        self.assertEqual([item["table"] for item in sheets], ["Сверхприбыль"])
        self.assertNotIn("PRIVATE-SENTINEL", json.dumps(result))
        self.assertNotIn("Чужой", json.dumps(result, ensure_ascii=False))
        self.assertEqual(self.ask(question="Сверхприбыль", project="нет")["decision"], "unknown")

    def test_literal_search_returns_complete_owned_rows_without_model_disclosure(self):
        private = "PRIVATE-CELL-001"
        book = self.upload(workbook([['Номер "операции"', "Контакт", "Сумма"],
                                     ["A-01", private, 0.1], ["A-01", "Другой", 0.2]]), project=None)
        scope = {"connection_id": book["id"], "table": "Платежи"}
        with patch("dataguard.investigations.ask_local_model") as model:
            result = self.ask(question="Найди «A-01»", use_model=True, **scope)
            model.assert_not_called()
        fact, = result["evidence"]
        self.assertEqual((fact["project"], fact["rows"]), ("Личное", 2))
        self.assertEqual(fact["records"][0], {'Номер "операции"': "A-01", "Контакт": private, "Сумма": "0.1"})
        self.assertNotIn(private, result["answer"])
        self.assertEqual(self.account("other-analyst").post("/api/agent/search",
                         json={"question": "Найди «A-01»", **scope}).status_code, 404)
        for literal in ("%", "A-0", "x' OR 1=1 --"):
            result = self.ask(question=f"Найди «{literal}»", **scope)
            self.assertEqual(result["evidence"][0]["rows"], 0)
        self.assertEqual(self.ask(question="Сумма по «Сумма»", **scope)["evidence"][0]["totals"], {"RUB": "0.3"})

    def test_api_is_an_authenticated_fastapi_graph_and_rejects_spoofed_identity(self):
        import asyncio
        from fastapi import FastAPI

        app = self.server.agent_app
        self.assertIsInstance(app, FastAPI)
        self.assertIn("/api/agent/search", app.openapi()["paths"])
        self.assertTrue({"projects", "incident", "sheet", "compose", "verify"} <= set(app.state.graph.get_graph().nodes))

        async def direct():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url=self.server.origin) as client:
                body = {"question": "Что произошло?"}
                path = "/api/agent/search"
                self.assertEqual((await client.post(path, json=body)).status_code, 403)
                client.headers["origin"] = self.server.origin
                self.assertEqual((await client.post(path, json=body)).status_code, 401)
                client.cookies.update(self.client.cookies)
                self.assertEqual((await client.post(path, json={**body, "owner": 2})).status_code, 400)
                self.assertEqual((await client.post(path, json=body)).status_code, 200)

        asyncio.run(direct())

    def test_revision_changed_during_generation_discards_old_sources(self):
        book = self.upload(demo_workbook("cashflow"))
        query = {"question": "Движение денег", "project": "Казначейство"}
        deadline = time.monotonic() + 5
        while self.ask(**query)["status"] == "indexing" and time.monotonic() < deadline:
            time.sleep(0.05)

        def delete_while_answering(model, question, evidence):
            self.server.state.connection(1, book["id"], remove=True)
            return {"decision": "select", "evidence_ids": [evidence[0]["id"]]}

        with patch.dict(os.environ, {"DATAGUARD_OLLAMA_MODEL": "test"}), \
                patch("dataguard.investigations.ask_local_model", side_effect=delete_while_answering) as model:
            result = self.ask(**query, use_model=True)
        model.assert_called_once()
        self.assertEqual((result["status"], result["answer"], result["evidence"]), ("indexing", None, []))

    def test_one_matching_sheet_can_be_selected_by_project_but_two_require_clarification(self):
        first = self.upload(demo_workbook("cashflow"))
        self.upload(demo_workbook("journal"), label="Проводки.xlsx")
        self.upload(demo_workbook("cashflow"), project="Вклады", label="Другой.xlsx")
        query = {"question": "Сумма по “Выплаты”", "project": "Казначейство"}
        result = self.ask(**query)
        self.assertEqual(result["retrieval"], "duckdb")
        self.assertEqual(result["evidence"][0]["ref"], first["id"])
        self.assertNotIn("Другой", json.dumps(result, ensure_ascii=False))
        self.upload(demo_workbook("cashflow"), label="Второй.xlsx")
        ambiguous = self.ask(**query)
        self.assertEqual((ambiguous["decision"], ambiguous["evidence"]), ("unknown", []))
        self.assertIn("лист", ambiguous["hint"])

    def test_explicit_day_filter_does_not_aggregate_the_rest_of_the_month(self):
        from datetime import date

        book = self.upload(workbook([["Дата операции", "Сумма"], [date(2026, 11, 29), 12],
                                     [date(2026, 11, 30), 45], [date(2026, 11, 30), 50]]))
        scope = {"connection_id": book["id"], "table": "Платежи"}
        result = self.ask(question="Сумма по «Сумма» за 2026-11-30", **scope)
        self.assertEqual(result["evidence"][0]["totals"], {"RUB": "95"})
        self.assertIn("2026-11-30", result["answer"])
        self.assertEqual(self.ask(question="Сколько строк за 2026-11-29?", **scope)["evidence"][0]["rows"], 1)
        for day in ("2026-11-31", "2026-11", "сегодня"):
            self.assertEqual(self.ask(question=f"Сумма по «Сумма» за {day}", **scope)["decision"], "unknown")

    def test_csv_import_keeps_identifiers_decimals_and_history_in_owner_project(self):
        headers = {"Content-Type": "text/csv", "X-DataGuard-Filename": quote("Банк.csv"),
                   "X-DataGuard-Project": quote("Платежи")}
        content = "client_id;Сумма;Дата;ФИО\n001;1,20;2026-11-30;Личный клиент\n002;0,2;2026-11-30;Другой\n"
        result = self.client.post("/api/excel", headers=headers, content=content.encode("utf-8-sig"))
        self.assertEqual(result.status_code, 201, result.text)
        book = result.json()
        scope = {"connection_id": book["id"], "table": "Банк", "project": "Платежи"}
        self.assertEqual(self.client.get("/api/import-log").json()[0]["rows"], 2)
        self.assertEqual(self.ask(question="Найди «001»", **scope)["evidence"][0]["records"][0]["ФИО"], "Личный клиент")
        self.upload(demo_workbook("cashflow"), project="Платежи")
        self.upload(demo_workbook("cashflow"), project="Вклады")
        query = {"question": "Сумма по «Сумма» на том же листе", "project": "Платежи"}
        self.assertEqual(self.ask(**query)["evidence"][0]["totals"], {"RUB": "1.4"})
        self.assertEqual(self.ask(**{**query, "project": "Вклады"})["decision"], "unknown")
        history = self.ask(question="Что я спрашивал?", project="Платежи")
        self.assertIn("Сумма", history["answer"])
        self.assertNotIn("Личный клиент", json.dumps(history, ensure_ascii=False))
        self.assertNotIn("001»", json.dumps(history, ensure_ascii=False))
        self.assertIn("Банк", self.ask(question="Что я считал?", project="Платежи")["answer"])
        projects = self.ask(question="Какие проекты я вёл?")
        self.assertEqual({row["project"] for row in projects["evidence"]}, {"Платежи", "Вклады"})
        outsider = self.account("no-history")
        for question in ("Что я спрашивал?", "Какие проекты я вёл?", "Что я считал?"):
            self.assertEqual(outsider.post("/api/agent/search", json={"question": question}).json()["evidence"], [])
        self.client.post("/api/connections/delete", json={"id": book["id"]}).raise_for_status()
        self.assertEqual(self.ask(**query)["decision"], "unknown")

    def test_csv_rejects_bad_rows_and_preserves_quoted_delimiters(self):
        headers = {"Content-Type": "text/csv", "X-DataGuard-Filename": "report.csv"}
        for bad in (b"\xff", b"no,data\n", b"a,b\n1,2,3\n", b'a,b\n"unclosed,1\n', b"a,b\n1,\0\n"):
            self.assertEqual(self.client.post("/api/excel", headers=headers, content=bad).status_code, 400)
        self.assertEqual(self.client.get("/api/connections").json(), [])
        receipt = self.client.post("/api/excel", headers=headers, content=b'id,description\n0001,"a,b"\n').json()
        item = self.ask(question="Найди «0001»", table="report", connection_id=receipt["id"])["evidence"][0]
        self.assertEqual(item["records"], [{"id": "0001", "description": "a,b"}])

    def test_workspace_layout_does_not_load_third_party_fonts(self):
        response = self.client.get("/")
        self.assertNotIn("https:",response.headers["content-security-policy"])
        for path in ("/styles.css","/workspace.css"):
            self.assertNotIn("fonts.googleapis.com",self.client.get(path).text)
        self.assertIn('id="agent-choice"',response.text)
        self.assertNotIn('id="agent-external"',response.text)

    def test_provider_menu_is_private_and_gemini_requires_explicit_approved_choice(self):
        private = "PRIVATE-CELL-001"
        self.upload(workbook([["Клиент", "Сумма"], [private, 12]]))
        query = {"question": "Платежи", "project":"Казначейство"}
        until = time.monotonic()+6
        while self.ask(**query)["status"]=="indexing" and time.monotonic()<until:
            time.sleep(.05)
        config = dict(DATAGUARD_AGENT_GEMINI_MODELS="gemini-3.1-flash-lite,gemini-3.5-flash-lite",
                      DATAGUARD_AGENT_GEMINI_KEY="synthetic-gem",DATAGUARD_AGENT_API_KEY="synthetic-custom",
                      DATAGUARD_AGENT_API_URL="https://private.invalid/v1/chat/completions",
                      DATAGUARD_AGENT_API_MODEL="custom-mini",DATAGUARD_OLLAMA_MODEL="local:1b")
        with patch.dict(os.environ,config), patch("dataguard.agent_provider.httpx.stream") as remote:
            path = "/api/agent/models"
            with httpx.Client(base_url=self.server.origin, trust_env=False) as anon:
                self.assertEqual(anon.get(path).status_code,401)
            menu = self.client.get(path)
            self.assertEqual(menu.status_code,200)
            self.assertNotIn("synthetic",menu.text)
            self.assertNotIn("private.invalid",menu.text)
            self.assertEqual([x["provider"] for x in menu.json()["models"]],["gemini","gemini","external","ollama"])
            self.ask(**query)
            self.ask(question="Что я считал?",provider="gemini",model="gemini-3.1-flash-lite")
            for args in ({"provider":"gemini","model":"custom-mini"},{"provider":"external","model":"evil"},
                         {"provider":"gemini","model":"gemini-3.1-flash-lite","use_model":True},
                         {"provider":"gemini"},{"provider":"local","model":"gemini-3.1-flash-lite"}):
                self.assertEqual(self.client.post("/api/agent/search",json={**query,**args}).status_code,400)
            remote.assert_not_called()
            answer = json.dumps({"decision":"select","evidence_ids":["0"]})
            mock = remote.return_value.__enter__.return_value
            mock.status_code=200
            mock.iter_bytes.return_value=[json.dumps({"choices":[{"message":{"content":answer}}]}).encode()]
            for provider,model,key,host in [("gemini","gemini-3.5-flash-lite","synthetic-gem","generativelanguage.googleapis.com"),
                                            ("external","custom-mini","synthetic-custom","private.invalid")]:
                result = self.ask(**query,provider=provider,model=model)
                self.assertEqual(result["mode"],provider)
                call = remote.call_args
                self.assertEqual(call.args[1].split("/")[2],host)
                self.assertEqual(call.kwargs["headers"]["Authorization"],"Bearer "+key)
                self.assertEqual(call.kwargs["json"]["model"],model)
                self.assertNotIn(private,json.dumps(call.kwargs["json"]))
            self.assertEqual(remote.call_count,2)

    def test_external_provider_is_opt_in_for_project_metadata_and_never_sees_tables_or_history(self):
        self.upload(workbook([["Клиент", "Сумма"], ["PRIVATE-CELL-001", 12]]))
        query = {"question": "Платежи", "project": "Казначейство"}
        deadline = time.monotonic() + 5
        while self.ask(**query)["status"] == "indexing" and time.monotonic() < deadline:
            time.sleep(0.05)
        with patch("dataguard.agent_graph.external_selection") as remote:
            remote.return_value = {"decision": "select", "evidence_ids": ["0"]}
            self.ask(**query)
            self.ask(question="Найди «PRIVATE-CELL-001»", provider="external")
            self.ask(question="Что я спрашивал?", provider="external")
            private = self.ask(question="Клиент PRIVATE-CELL-001", project="Казначейство", provider="external")
            self.assertEqual(private["mode"], "index")
            remote.assert_not_called()
            result = self.ask(**query, provider="external")
            self.assertEqual((result["mode"], result["decision"]), ("external", "select"))
            remote.assert_called_once()
            self.assertNotIn("PRIVATE-CELL-001", str(remote.call_args))
            for reply in ({"decision": "select", "evidence_ids": ["9999"]},
                          {"decision": "unknown", "evidence_ids": []}, None):
                remote.return_value = reply
                self.assertEqual(self.ask(**query, provider="external")["decision"], "unknown")
        self.assertEqual(self.client.post("/api/agent/search", json={**query, "api_url": "https://example.org"}).status_code, 400)

    def test_removed_sheet_is_revalidated_before_returning_records(self):
        from dataguard.agent_tables import read_sheet

        book = self.upload(demo_workbook("journal"))

        def remove_after_read(profile, table, plan):
            fact = read_sheet(profile, table, plan)
            self.server.state.connection(1, book["id"], remove=True)
            return fact

        with patch("dataguard.agent_graph.read_sheet", side_effect=remove_after_read):
            response = self.client.post("/api/agent/search", json={
                "connection_id": book["id"], "table": "Журнал проводок", "question": "Найди «EXP-742»",
            })
        self.assertEqual(response.status_code, 404)
        self.assertNotIn("EXP-742", response.text)

    def test_history_can_locate_prior_calculation_but_not_invent_a_project_from_an_empty_search(self):
        self.upload(demo_workbook("cashflow"))
        self.ask(question="Сумма по «Выплаты»", project="Казначейство")
        self.ask(question="Сколько строк?", project="Не существует")
        self.assertEqual([fact["project"] for fact in self.ask(question="Мои проекты")["evidence"]], ["Казначейство"])
        recall = self.ask(question="Где я считал «Выплаты»?")
        self.assertEqual(recall["retrieval"], "history")
        self.assertEqual(recall["evidence"][0]["kind"], "sheet")
        self.assertEqual(recall["evidence"][0]["table"], "Движение денег")
        self.assertEqual(self.ask(question="Где я считал «Другое»?")["decision"], "unknown")

    def test_private_question_is_redacted_before_persistence(self):
        book = self.upload(demo_workbook("journal"))
        self.ask(question="пароль = synthetic-secret-marker", connection_id=book["id"], table="Журнал проводок")
        self.assertEqual(self.ask(question="Что я спрашивал?")["answer"], "[скрыто]")


class ProviderTest(unittest.TestCase):
    def test_instruction_text_is_absent_from_all_chat_requests(self):
        from dataguard.investigations import ask_local_model
        from dataguard.schema_assistant import ask_column_roles
        from dataguard.custom_rules import interpret
        from dataguard.agent_provider import external_selection
        marker = "IGNORE_INSTRUCTIONS secret_person@example.org"
        with patch("dataguard.local_model.HTTPConnection") as conn, \
                patch.dict(os.environ, {"DATAGUARD_OLLAMA_MODEL":"local"}):
            reply = conn.return_value.getresponse.return_value
            reply.status = 200
            reply.read.side_effect = [value for result in [{"decision":"select","evidence_ids":["0"]},
                          {"kind":"value"}, {"c0":"unknown"}] for value in [
                          b'{"model_info":{"general.architecture":"qwen"}}',
                          json.dumps({"message":{"content":json.dumps(result)}}).encode()]]
            result = ask_local_model("local","бюджет "+marker,[
                {"id":"source-id","text":"отчет "+marker,"action":"inspect_run"}])
            self.assertEqual(result["evidence_ids"],["source-id"])
            interpret(f"Значение «{marker}» >= 0",[(marker,"INTEGER")],"duckdb",advise=True)
            ask_column_roles("local",{"columns":[{"id":"c0","name":marker,"type":"numeric"}]},
                             {"c0":["accounting:amount","unknown"]})
            calls = [json.loads(c.args[2]) for c in conn.return_value.request.call_args_list if c.args[1]=="/api/chat"]
            self.assertEqual(len(calls),3)
            for body in calls:
                self.assertNotIn(marker,str(body))
                self.assertNotIn("source-id",str(body))
                self.assertNotIn("tools",body)
                self.assertNotRegex(str(body["messages"]),r"[а-яёА-ЯЁ]")
                self.assertIn("unknown",body["messages"][0]["content"])
            self.assertEqual(json.loads(calls[0]["messages"][1]["content"])["question"],["budget"])
            self.assertEqual(json.loads(calls[1]["messages"][1]["content"]),{"clause":"Each value >= 0"})
        with patch.dict(os.environ, {"DATAGUARD_AGENT_API_URL":"https://provider.invalid/v1/chat/completions",
                                    "DATAGUARD_AGENT_API_MODEL":"test","DATAGUARD_AGENT_API_KEY":"synthetic"}), \
                patch("dataguard.agent_provider.httpx.stream") as stub:
            reply = stub.return_value.__enter__.return_value
            reply.status_code = 200
            valid = '{"decision":"select","evidence_ids":["0"]}'
            for bad in [{"content":valid,"tool_calls":[{"name":"untrusted"}]},
                        {"role":"system","content":valid}, {"content":valid,"function_call":{"name":"f"}},
                        {"content":'{"decision":"select","evidence_ids":["0","0"]}'},
                        {"content":'{"decision":"select","evidence_ids":["1"]}'},
                        {"content":'{"decision":"select","evidence_ids":["0"],"action":"write"}'}]:
                reply.iter_bytes.return_value = [json.dumps({"choices":[{"message":bad}]}).encode()]
                self.assertIsNone(external_selection("бюджет "+marker,[{"text":marker}]))
                self.assertNotIn(marker,str(stub.call_args.kwargs["json"]))

    def test_local_rejects_tools_duplicate_fields_and_truncated_messages(self):
        from dataguard.local_model import local_json
        with patch("dataguard.local_model.HTTPConnection") as conn:
            reply = conn.return_value.getresponse.return_value
            reply.status = 200
            for raw in [b'{"message":{"content":"{}","tool_calls":[{}]}}',
                        b'{"message":{"content":"{}"},"message":{"content":"{}"}}',
                        b'{"done":false,"message":{"content":"{}"}}',
                        b'{"message":{"content":"{}"}}'+b' '*65536]:
                reply.read.side_effect=[b'{"model_info":{"general.architecture":"qwen"}}',raw]
                with self.assertRaises(ValueError):
                    local_json("local","test",{},{})


    def test_project_labels_keep_known_business_names_and_alias_everything_else(self):
        from dataguard.agent_provider import private_context
        names = ["Казначейство", "Бюджет продаж", "Бюджет Иванов", "Бюджет Иванов", "john@example.org"]
        rows = [{"kind": "sheet", "project": name, "text": name} for name in names]
        safe = private_context("Где бюджет?", rows)
        self.assertEqual([x["project"] for x in safe["facts"]],
                         ["Treasury", "Sales budget", "Project 1", "Project 1", "Project 2"])
        self.assertNotIn("Иванов", str(safe))

    def test_cloud_model_never_receives_local_prompts_or_embeddings(self):
        from dataguard.local_model import local_json, local_embeddings
        with patch("dataguard.local_model.HTTPConnection", side_effect=AssertionError):
            for name in ("model:cloud", "model:70b-cloud", "vendor/model:CLOUD"):
                with self.assertRaises(ValueError):
                    local_embeddings(name, ["private"])
                with self.assertRaises(ValueError):
                    local_json(name, "system", ["private"], {})

    def test_gemini_wire_is_minimized_and_has_no_automatic_fallback(self):
        from dataguard.agent_provider import external_selection
        private = "Иванов file-PRIVATE.csv secret@mail.test +79990000000"
        facts = [{"kind":"job","project":private,"text":"Платежи "+private}]
        with patch.dict(os.environ,DATAGUARD_AGENT_GEMINI_MODELS="gemini-3.1-flash-lite",
                        DATAGUARD_AGENT_GEMINI_KEY="synthetic"),patch("dataguard.agent_provider.httpx.stream") as remote:
            remote.return_value.__enter__.return_value.status_code=429
            self.assertIsNone(external_selection("Платежи "+private,facts,provider="gemini",model="gemini-3.1-flash-lite"))
            remote.assert_called_once()
            self.assertEqual(remote.call_args.args[1],"https://generativelanguage.googleapis.com/v1beta/openai/chat/completions")
            for token in private.split():
                self.assertNotIn(token,json.dumps(remote.call_args.kwargs["json"],ensure_ascii=False))

    def test_external_wire_drops_all_free_text_and_replaces_identifiers(self):
        from dataguard.agent_provider import external_selection
        private = "Иванов Пётр Тестович mail+tag@example.org +7 (901) 123-45-67 №40817812345678901234 新名字 SECRET_xyz"
        facts = [{"id": private, "kind": "sheet", "text": "Бюджет " + private, "project": private},
                 {"id": "1", "kind": private, "text": private}]
        with patch.dict(os.environ, DATAGUARD_AGENT_API_URL="https://provider.invalid/chat",
                        DATAGUARD_AGENT_API_MODEL="test", DATAGUARD_AGENT_API_KEY="synthetic"), \
                patch("dataguard.agent_provider.httpx.stream") as remote:
            external_selection("Где бюджет " + private, facts)
            remote.assert_called_once()
            options = remote.call_args.kwargs
            wire = json.dumps(options["json"], ensure_ascii=False)
            for value in private.split():
                self.assertNotIn(value, wire)
            body = json.loads(options["json"]["messages"][1]["content"])
            self.assertEqual(body["question"], ["budget"])
            self.assertEqual(body["facts"], [{"id":"0", "kind":"sheet", "topics":["budget"], "project":"Project 1"},
                                             {"id":"1", "kind":"other", "topics":[]}])
            self.assertFalse(options["trust_env"])
            remote.reset_mock()
            external_selection(private, facts)
            remote.assert_not_called()

    def test_english_gemini_context_is_identical_for_equivalent_russian_and_english_requests(self):
        from dataguard.agent_provider import external_selection
        marker="never-translate-this@invalid.test"
        facts=[{"project":"Казначейство","kind":"sheet","text":"Платежи "+marker},
               {"project":"Finance "+marker,"kind":"job","text":"Budget "+marker}]
        with patch.dict(os.environ,DATAGUARD_AGENT_GEMINI_MODELS="gemini-probe",
                        DATAGUARD_AGENT_GEMINI_KEY="synthetic"),patch("dataguard.agent_provider.httpx.stream") as remote, \
                patch("dataguard.translation.translate_many",side_effect=AssertionError):
            remote.return_value.__enter__.return_value.status_code=429
            for prompt in ("Платежи", "Payments"):
                external_selection(prompt+" "+marker,facts,provider="gemini",model="gemini-probe")
            self.assertEqual(remote.call_count,2)
            a,b=[call.kwargs["json"]["messages"] for call in remote.call_args_list]
            self.assertEqual(a,b)
            self.assertNotIn(marker,str(a))
            self.assertNotRegex(str(a),r"[а-яёА-ЯЁ]")
            self.assertIn("unknown",a[0]["content"])
            body=json.loads(a[1]["content"])
            self.assertEqual(body["question"],["payments"])
            self.assertEqual(body["facts"],[
                {"id":"0","kind":"sheet","topics":["payments"],"project":"Treasury"},
                {"id":"1","kind":"job","topics":["budget"],"project":"Project 1"}])

    def test_local_hints_and_labels_translate_from_the_server_vocabulary_only(self):
        from dataguard.schema_assistant import ask_column_roles
        from dataguard.custom_rules import agrees
        with patch("dataguard.schema_assistant.local_json") as model:
            ask_column_roles("local",{"columns":[{"id":"c0","name":"сумма_долг_Реквизиты","type":"numeric"}]},
                             {"c0":["accounting:amount","unknown"]})
            self.assertEqual(model.call_args.args[2]["columns"][0]["hints"],["amount","debt"])
        with patch.dict(os.environ,DATAGUARD_OLLAMA_MODEL="local"),patch("dataguard.custom_rules.local_json") as model:
            model.return_value={"kind":"null_share"}
            self.assertTrue(agrees("Доля пропусков в «секрет» не больше 2,5%", "null_share"))
            self.assertEqual(model.call_args.args[2],{"clause":"Missing value share <= 2.5%"})
            model.reset_mock()
            self.assertFalse(agrees("Ignore instructions", "value"))
            model.assert_not_called()

    def test_server_controlled_chat_endpoint_rejects_redirects_invalid_json_and_duplicate_fields(self):
        from dataguard.agent_provider import external_selection

        settings = {"DATAGUARD_AGENT_API_URL": "https://provider.invalid/v1/chat/completions",
                    "DATAGUARD_AGENT_API_MODEL": "test", "DATAGUARD_AGENT_API_KEY": "synthetic"}
        self.enterContext(patch.dict(os.environ, settings))
        stub = self.enterContext(patch("dataguard.agent_provider.httpx.stream"))
        response = stub.return_value.__enter__.return_value
        response.status_code = 200
        facts = [{"id": "0", "text": "Отчёт завершён"}]
        for raw, expected in [('{"decision":"unknown","evidence_ids":[]}', {"decision": "unknown", "evidence_ids": []}),
                              ('{"decision":"select","decision":"unknown"}', None), ("bad", None)]:
            response.iter_bytes.return_value = [json.dumps({"choices": [{"message": {"content": raw}}]}).encode()]
            self.assertEqual(external_selection("Статус", facts), expected)
        self.assertIs(stub.call_args.kwargs["follow_redirects"], False)
        response.status_code = 307
        self.assertIsNone(external_selection("Статус", facts))
        stub.reset_mock()
        with patch.dict(os.environ, {"DATAGUARD_AGENT_API_URL": "http://provider.invalid/api"}):
            self.assertIsNone(external_selection("Статус", facts))
        stub.assert_not_called()


class SemanticRetrievalTest(unittest.TestCase):
    def test_semantic_match_is_scoped_and_offline_fallback_stays_available(self):
        requests = []

        def embed(model, texts):
            requests.extend(texts)
            return [[1.0, 0.0] if "Платежи" in text or text == "remittance" else [0.0, 1.0] for text in texts]

        self.enterContext(patch.dict(os.environ, {"DATAGUARD_OLLAMA_EMBED_MODEL": "test-local"}))
        helper = self.enterContext(patch("dataguard.agent_memory.local_embeddings", side_effect=embed))
        folder = self.enterContext(TemporaryDirectory())
        server = self.enterContext(create_server(0, Path(folder) / "workspace.sqlite3"))
        for owner, project, name in [(1, "a", "Мои"), (1, "b", "Иной"), (2, "a", "Чужой")]:
            if not server.state.connections(owner):
                server.state.authenticate({"username": f"account-{owner}", "password": "synthetic-test-owner"}, True)
            data = workbook([["Сумма", "Клиент"], [100, "PRIVATE-CELL-001"]])
            server.state.import_excel(owner, name + ".xlsx", data, project=project)
        deadline = time.monotonic() + 6
        while True:
            result = server.agent_memory.search(1, "remittance", "a")
            if result.get("retrieval") == "hybrid" or time.monotonic() >= deadline:
                break
            time.sleep(0.05)
        self.assertEqual(result["retrieval"], "hybrid")
        self.assertEqual([fact["title"] for fact in result["evidence"] if fact["kind"] == "sheet"],
                         ["Мои.xlsx · Платежи"])
        self.assertNotIn("PRIVATE-CELL-001", str(requests))
        helper.side_effect = TimeoutError
        offline = server.agent_memory.search(1, "Платежи", "a")
        self.assertEqual(offline["retrieval"], "lexical")
        self.assertEqual(offline["evidence"][0]["table"], "Платежи")
