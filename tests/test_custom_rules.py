import base64
import io
import os
import shutil
import unittest
import zipfile
from contextlib import nullcontext
from unittest.mock import Mock, patch

import test_live_monitoring as live
from dataguard import custom_rules as rules


COLUMNS = [("amount", "DECIMAL(18,2)"), ("day", "DATE"), ("code", "VARCHAR")]
TEXT = "Доля пропусков в «amount» не более 5%"


class RuleTest(unittest.TestCase):
    def test_intermediate_section_check_does_not_invent_reported_totals(self):
        from dataguard.finance_controls import evaluate
        day="2025-12-31"
        row=dict(entity_id="org",date=day,r1100=300,r1200=200,r1300=100,r1400=175,r1500=225)
        report=evaluate([row],"commercial","balance",day)
        self.assertEqual(report["status"],"unknown")
        self.assertEqual(report["checks"],[])
        self.assertEqual(report["diagnostic"],{"kind":"sections_only","matched":1,"differed":0})
        report=evaluate([dict(row,r1500=224)],"commercial","balance",day)
        self.assertEqual(report["diagnostic"]["differed"],1)
        self.assertEqual(report["breaches"],0)

    def test_additional_disclosed_payment_prevents_false_mismatch(self):
        from dataguard.finance_controls import evaluate
        day="2025-12-31"
        # A separate line for other taxes is outside the standard five-field template.
        row=dict(entity_id="org",date=day,r4120=-368655165,r4121=-130330482,r4122=-56996461,
                 r4123=-160223458,r4124=-590677,r4126=-11942142,r4129=-8571945)
        result=evaluate([row],"commercial","flow",day)
        self.assertEqual((result["status"],result["breaches"]),("unknown",0))
        self.assertIn("4126",result["detail"])
        # A nonstandard line may be a component or a breakdown. Never sum it implicitly.
        same=evaluate([dict(row,r4120=-356713023)],"commercial","flow",day)
        self.assertEqual(same["status"],"unknown")
    def test_balance_same_scope_and_consistent_units_or_no_result(self):
        from dataguard.finance_controls import evaluate
        day="2025-12-31"
        def verify(rows, **kw):
            return evaluate(rows, "commercial", "balance", day, **kw)
        first=dict(entity_id="groupA", date=day, code="1600", amount=100, currency="RUB", unit="thousand")
        second=dict(first,code="1700")
        result=verify([first,second])
        self.assertEqual(result["status"],"pass")
        for change in (dict(currency="USD"),dict(unit="RUB"),dict(version="other"),dict(unit=None)):
            report=verify([first,dict(second,**change)])
            self.assertEqual(report["status"],"unknown",change)
            self.assertFalse(report["checks"])
            self.assertNotIn("groupA",str(report))
        replacement=[dict(r,unit="different") for r in (first,second)]
        self.assertEqual(verify(replacement,baseline=result["baseline"])["status"],"unknown")
        check,=result["checks"]
        self.assertEqual(check["property_id"],"balance.identity")
        self.assertIn("актива",check["title"].lower())
        self.assertIn("пассив",check["title"].lower())
        self.assertNotIn("1600 = 1700",str(check))

    def test_named_balance_binding_prevents_many_to_one_and_ambiguous_values(self):
        from dataguard.finance_controls import evaluate
        day="2025-12-31"
        def verify(**values):
            return evaluate([dict(entity_id="firm",date=day,**values)],"commercial","balance",day)
        self.assertEqual(verify(assets_total="500",liabilities_and_equity="501")["status"],"breach")
        self.assertEqual(verify(assets_total=1,r1600=2,r1700=2)["status"],"unknown")
        self.assertEqual(verify(assets_total=2,liabilities=2)["status"],"unknown")

    def test_examples_distinguish_direction_and_never_approve_nonfinite_values(self):
        spec = rules.interpret(TEXT, COLUMNS, "duckdb")
        self.assertIn("6% — нарушение", spec["examples"])
        self.assertIn("4% — допустимо", spec["examples"])
        numeric = rules.interpret("Значение «amount» >= 0", [("amount", "DOUBLE")], "duckdb")
        self.assertIn("NaN", numeric["policy"])
        import duckdb
        db = duckdb.connect()
        self.addCleanup(db.close)
        db.execute("CREATE TABLE mart AS SELECT 'NaN'::DOUBLE AS amount UNION ALL SELECT 'Infinity'::DOUBLE")
        with patch.object(rules, "source_cursor", return_value=nullcontext(db)):
            found = rules.evaluate({"engine": "duckdb", "schema": "main"}, "", "mart", numeric)
        self.assertEqual(found["status"], "breach")
        self.assertIn("2 из 2", found["detail"])

    def test_strict_scope_and_interpretation(self):
        for text in ("Пропусков должно быть немного", TEXT[:-1], TEXT + " кроме VIP", TEXT + "\n" + TEXT,
                     TEXT + "; DELETE", "Количество строк > 1,5", "Количество строк > -1",
                     "Значение «code» >= 10", "Значение «am\nount» <= 7", "Значение «amount» < 7%", "Доля NULL в «amount» > 101%",
                     "Доля NULL в «AMOUNT» <= 2%", "Количество строк ≥ 1e4"):
            with self.subTest(text=text):
                self.assertEqual(rules.interpret(text, COLUMNS, "duckdb")["status"], "clarify")
        for day, field in (("", ""), ("2026-02-29", "day"), ("2026-03-01", "code")):
            self.assertEqual(rules.interpret(TEXT, COLUMNS, "impala", field, day)["status"], "clarify")
        spec = rules.interpret(TEXT, COLUMNS, "duckdb")
        self.assertEqual(spec["status"], "ready")
        self.assertTrue(spec["boundary_ok"])
        self.assertIn("NULL", spec["summary"])
        self.assertFalse(rules.interpret("Значение «amount» > -2,5", COLUMNS, "duckdb")["boundary_ok"])

    def test_whitespace_in_names_preserved_and_decimal_not_rounded(self):
        spec = rules.interpret("Значение «loan  amount» >= 0,001", [("loan amount", "BIGINT")], "duckdb")
        self.assertEqual(spec["status"], "clarify")
        spec = rules.interpret("Значение «amount» >= 0,000000001", COLUMNS, "duckdb")
        self.assertEqual(spec["limit"], "0.000000001")

    def test_advisor_has_veto_only(self):
        with patch.dict(os.environ, DATAGUARD_OLLAMA_MODEL="local"):
            for answer in (None, {"kind": "unknown"}, {"kind": "rows"}, {"kind": "null_share", "sql": "x"}):
                with patch.object(rules, "local_json", return_value=answer):
                    self.assertEqual(rules.interpret(TEXT, COLUMNS, "duckdb", advise=True)["status"], "clarify")
            with patch.object(rules, "local_json", return_value={"kind": "null_share"}) as model:
                self.assertEqual(rules.interpret(TEXT, COLUMNS, "duckdb", advise=True)["status"], "ready")
                self.assertEqual(rules.interpret(TEXT + " кроме VIP", COLUMNS, "duckdb", advise=True)["status"], "clarify")
                model.assert_called_once()

    def test_document_extraction_and_bounds(self):
        self.assertEqual(rules.extract("txt", TEXT.encode()), TEXT)
        def doc(body):
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr("word/document.xml", ('<w:document xmlns:w="http://schemas.openxmlformats.org/'
                    'wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>' + body +
                    '</w:t></w:r></w:p></w:body></w:document>'))
            return out.getvalue()
        self.assertEqual(rules.extract("docx", doc(TEXT)), TEXT)
        for fmt, data in (("exe", b"aaa"), ("docx", b"not zip"), ("txt", b"\x00"), ("pdf", b"abc"),
                          ("txt", b"a"*100000), ("docx", doc("a"*3000000)),
                          ("docx", doc("abc</w:t><w:del/><w:t>")), ("docx", doc("abc</w:t><w:noBreakHyphen/><w:t>12"))):
            with self.assertRaises(ValueError):
                rules.extract(fmt, data)

    @unittest.skipUnless(shutil.which("pdftotext"), "Poppler unavailable")
    def test_pdf_text(self):
        stream = b"BT /F1 14 Tf 40 700 Td (amount >= 10) Tj ET"
        objects = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Count 1/Kids[3 0 R]>>",
                   b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Resources<</Font<</F1 4 0 R>>>>/Contents 5 0 R>>",
                   b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
                   b"<</Length %d>>\nstream\n%s\nendstream" % (len(stream), stream)]
        data = b"%PDF-1.4\n"
        xref = b"xref\n0 6\n0000000000 65535 f \n"
        for i, obj in enumerate(objects, 1):
            xref += b"%010d 00000 n \n" % len(data)
            data += b"%d 0 obj\n%s\nendobj\n" % (i, obj)
        data += xref + b"trailer\n<</Root 1 0 R/Size 6>>\nstartxref\n%d\n%%%%EOF" % len(data)
        self.assertEqual(rules.extract("pdf", data), "amount >= 10")

    def test_impala_refuses_unproven_pruning_before_data_read(self):
        profile = {"engine": "impala", "schema": "risk"}
        spec = rules.interpret(TEXT, COLUMNS, "impala", "day", "2026-12-01")
        for plan in ("", "partitions=3/4", "partitions=1/1", "partitions=1/10\nSCAN HDFS [other]"):
            with self.subTest(plan=plan), self.assertRaises(ValueError):
                self.evaluate(profile, spec, plan)
            self.assertEqual(self.cursor.execute.call_count, 1)
        result = self.evaluate(profile, spec, "partitions=1/50000")
        self.assertEqual(result["status"], "pass")
        sql = self.cursor.execute.call_args.args[0]
        self.assertIn("COUNT(", sql)
        self.assertIn("WHERE " + chr(96) + "day" + chr(96) + " = DATE '2026-12-01'", sql)
        self.assertNotIn("SELECT *", sql)
        for call in self.cursor.execute.call_args_list:
            self.assertEqual(call.kwargs["configuration"]["SCAN_BYTES_LIMIT"], str(256 * 1024**2))

    def evaluate(self, profile, spec, plan, counts=(100, 95)):
        self.cursor = Mock()
        self.cursor.fetchmany.return_value = [("00:SCAN HDFS [risk.mart]",), (plan,)]
        self.cursor.fetchone.return_value = counts
        with patch.object(rules, "source_cursor", return_value=nullcontext(self.cursor)), \
             patch.object(rules, "read_columns", return_value=COLUMNS):
            return rules.evaluate(profile, "", "mart", spec)

    def test_wide_schema_discovers_partition_without_widening_sample(self):
        from dataguard.table_source import profile_table
        connection = Mock()
        cursor = connection.cursor.return_value
        columns = [(f"c{i}", "bigint") for i in range(500)] + [("business_day", "date")]
        cursor.fetchmany.side_effect = lambda limit: columns[:limit] if cursor.execute.call_count == 1 else []
        with patch("dataguard.table_source.open_source", return_value=connection):
            report = profile_table({"engine": "impala", "schema": "risk", "auth": "GSSAPI"}, "", "loans", 10)
        self.assertIn({"name": "business_day", "type": "date"}, report.get("rule_columns", []))
        self.assertEqual(len(report["columns"]), 64)
        self.assertNotIn("business_day", cursor.execute.call_args.args[0])
        self.assertLessEqual(cursor.fetchmany.call_args_list[0].args[0], 2048)

    def test_natural_clauses_are_fully_consumed(self):
        for clause, kind in (("В витрине должно быть не менее 20 строк", "rows"),
                             ("В колонке «amount» допускается не более 5% пропусков", "null_share"),
                             ("Сумма в «amount» не ниже 0", "clarify"),
                             ("Значение «amount» не должно быть меньше 0", "value")):
            result = rules.interpret(clause, COLUMNS, "duckdb")
            self.assertEqual(result.get("kind", result["status"]), kind)
            self.assertEqual(rules.interpret(clause + " только в рублях", COLUMNS, "duckdb")["status"], "clarify")

    def test_one_impala_plan_and_scan_for_three_checks_with_reused_counts(self):
        profile = {"engine": "impala", "schema": "risk"}
        specs = [rules.interpret(text, COLUMNS, "impala", "day", "2026-12-01")
                 for text in (TEXT, TEXT.replace("5%", "4%"), "Количество строк > 20")]
        cursor = Mock()
        cursor.fetchmany.return_value = [("00:SCAN HDFS [risk.loans]",), ("  partitions=1/80 files=2",)]
        cursor.fetchone.return_value = (100, 95)
        with patch.object(rules, "source_cursor", return_value=nullcontext(cursor)), \
             patch.object(rules, "read_columns", return_value=COLUMNS) as metadata:
            results = rules.evaluate_batch(profile, "", "loans", specs)
            self.assertEqual([x["status"] for x in results], ["pass", "breach", "pass"])
            metadata.assert_called_once()
            self.assertEqual(cursor.execute.call_count, 2)
            query = cursor.execute.call_args.args[0]
            self.assertEqual(query.count("COUNT("), 2)
            self.assertEqual(query.count(" WHERE "), 1)
            cursor.reset_mock()
            with self.assertRaises(ValueError):
                rules.evaluate_batch(profile, "", "loans", [specs[0], dict(specs[1], day="2026-12-02")])
            cursor.execute.assert_not_called()

    def test_bad_field_does_not_invalidate_other_checks_or_fall_back_to_rescans(self):
        specs = [rules.interpret(text, COLUMNS, "duckdb") for text in (TEXT, "Количество строк > 1")]
        cursor = Mock()
        cursor.fetchone.return_value = (3,)
        with patch.object(rules, "source_cursor", return_value=nullcontext(cursor)), \
             patch.object(rules, "read_columns", return_value=[("amount", "TEXT")]):
            results = rules.evaluate_batch({"engine": "duckdb", "schema": "main"}, "", "loans", specs)
            self.assertEqual([x["status"] for x in results], ["error", "pass"])
            cursor.execute.assert_called_once()
            self.assertNotIn("amount", cursor.execute.call_args.args[0])

    def test_impossible_counters_never_resolve_an_incident(self):
        spec = rules.interpret(TEXT, COLUMNS, "duckdb")
        for counts in ((3, 4), (3, -1), (-1, 0), (0, None), (3,)):
            with self.subTest(counts=counts), self.assertRaises(ValueError):
                self.evaluate({"engine": "duckdb", "schema": "main"}, spec, "", counts)

    def test_exact_ratio_and_schema_drift(self):
        spec = rules.interpret(TEXT, COLUMNS, "duckdb")
        p = {"engine": "duckdb", "schema": "main"}
        self.assertEqual(self.evaluate(p, spec, "", (10**18, 95*10**16-1))["status"], "breach")
        self.assertEqual(self.evaluate(p, spec, "", (0, 0))["status"], "unknown")
        with patch.object(rules, "source_cursor", return_value=nullcontext(Mock())), \
             patch.object(rules, "read_columns", return_value=[("amount", "TEXT")]):
            with self.assertRaises(ValueError):
                rules.evaluate(p, "", "mart", spec)


class ApiTest(unittest.TestCase):
    setUp = live.LiveMonitoringTest.setUp
    call = live.LiveMonitoringTest.call
    signup = live.LiveMonitoringTest.signup

    def test_finance_mapped_balance_and_monitoring_keep_the_same_property(self):
        self.prepare()
        book = self.server.state.import_excel(1, "sheet.csv",
            b"unit_key;stamp;uses;funding\nQ;2025-12-31;501;500\nR;2025-12-31;499;500\n")
        fields=dict(entity_id="unit_key",date="stamp",assets_total="uses",liabilities_and_equity="funding")
        body=dict(id=book["id"],table=book["sheets"][0]["table"],organization="commercial",
                  form="balance",day="2025-12-31",fields=fields)
        self.assertEqual(self.call("rules/finance",body,self.other)[0],404)
        status,_,draft=self.call("rules/finance",body,self.owner)
        self.assertEqual(status,200)
        self.assertEqual(draft["result"]["breaches"],2)
        self.assertEqual(draft["result"]["checks"][0]["property_id"],"balance.identity")
        self.assertTrue(draft["token"])
        self.assertEqual(self.call("rules/confirm",dict(token=draft["token"],boundary_ok=True,
                            confirmed=True,interval_seconds=60),self.owner)[0],200)
        self.server.rule_worker.check_due()
        item,=self.call("rules",cookie=self.owner)[2]
        self.assertEqual(item["status"],"breach")
        for change in (dict(liabilities_and_equity="uses"),dict(assets_total="not_found"),dict(bad="key")):
            response=self.call("rules/finance",dict(body,fields=dict(fields,**change)),self.owner)
            self.assertEqual(response[0],400)

    def test_finance_rules_scoped_by_period_and_entity_and_never_approve_missing_values(self):
        from dataguard.finance_controls import evaluate
        def row(entity, **values):
            return {"date":"2025-12-31","entity_id":entity,**values}
        def verify(rows):
            return evaluate(rows, "commercial", "balance", "2025-12-31")
        a = row("A",r1100=1,r1200=2,r1600=4,r1700=3)
        b = row("B",r1100=1,r1200=2,r1600=2,r1700=3)
        report = verify([a,b])
        self.assertEqual(report["status"],"breach")
        self.assertEqual(report["breaches"],4)
        self.assertEqual(verify([a,a])["status"],"unknown")
        self.assertEqual(verify([{**a,"date":"2024-12-31"}])["status"],"unknown")
        self.assertEqual(verify([row("A",r1600=None,r1700=0)])["status"],"unknown")
        self.assertEqual(verify([row("A",r1600=1,r1700="1.00000000000000000001")])["status"],"breach")
        for org, form, day in [("budget","balance","2025-12-31"), ("commercial","vat","2026-03-30"),
                               ("commercial","balance","2024-12-31"), ("commercial","f0503737","2025-12-31")]:
            with self.assertRaises(ValueError):
                evaluate([a],org,form,day)

    def test_finance_three_areas_long_form_signs_and_vat_exclusions(self):
        from dataguard.finance_controls import evaluate
        def run(form, org="commercial", day="2025-12-31", **values):
            return evaluate([{"date":day,"entity_id":"01", "code":k,"amount":v} for k,v in values.items()],
                            org,form,day)
        for form, args in [("profits",dict(r2110=10,r2120=-3,r2100=7)),
                           ("flow",dict(r4450=100,r4400=14,r4490=-3,r4500=111)),
                           ("f0503737",dict(r010_c9=90,r200_c9=40,r450_c9=50,r730_c9=0))]:
            org = "autonomous" if form == "f0503737" else "commercial"
            self.assertEqual(run(form,org,**args)["status"],"pass")
            args[next(reversed(args))] += 1
            self.assertEqual(run(form,org,**args)["status"],"breach")
        vat = dict(r118=105,r190=110,r200=0,r210=5,r120=100,r125=35,r130=10,r135=0,
                   r140=0,r150=0,r160=0,r170=0,r180=0,r185=0)
        self.assertEqual(run("vat",day="2026-03-31",**vat)["status"],"pass")
        vat["r200"]=1
        self.assertEqual(run("vat",day="2026-03-31",**vat)["status"],"breach")
        self.assertEqual(run("f0503737","budget",r710_c5=4)["status"],"breach")

    def test_finance_preview_confirmation_and_worker_link_owned_source(self):
        self.prepare()
        book = self.server.state.import_excel(1, "balance.json",
            b'[{"entity_id":"sensitive-A","date":"2025-12-31","r1600":100,"r1700":99}]')
        source = {"id": book["id"], "table":"balance", "organization":"commercial",
                  "form":"balance","day":"2025-12-31"}
        self.assertEqual(self.call("rules/finance",source,self.other)[0],404)
        status,_,draft = self.call("rules/finance",source,self.owner)
        self.assertEqual(status,200,draft)
        self.assertEqual(draft["result"]["status"],"breach")
        self.assertNotIn("sensitive-A",str(draft))
        self.assertTrue(draft["reference"].startswith("https://legalacts.ru/doc/"))
        confirm = dict(token=draft["token"],boundary_ok=True,interval_seconds=600,confirmed=True)
        self.assertEqual(self.call("rules",cookie=self.owner)[2],[])
        self.assertEqual(self.call("rules/confirm",confirm,self.other)[0],404)
        self.assertEqual(self.call("rules/confirm",confirm,self.owner)[0],200)
        self.server.rule_worker.check_due()
        self.assertEqual(self.call("rules",cookie=self.owner)[2][0]["status"],"breach")
        self.assertEqual(len(self.call("monitor/incidents",cookie=self.owner)[2]),1)
        self.assertFalse(self.call("monitor/incidents",cookie=self.other)[2])

    def test_finance_index_offline_search_and_integrity(self):
        from dataguard.finance_library import build, search
        from tempfile import TemporaryDirectory
        from pathlib import Path
        import hashlib
        with TemporaryDirectory() as folder:
            root=Path(folder)
            data="Баланс актив 1600\nБАЛАНС пассив 1700".encode()
            (root/"fsbu.txt").write_bytes(data)
            build(root, {"fsbu":hashlib.sha256(data).hexdigest()})
            matches = search("ФСБУ 1600", root)
            self.assertTrue(matches)
            self.assertIn("1600",matches[0]["summary"])
            self.assertEqual(matches[0]["framework"],"minfin")
            (root/"fsbu.txt").write_bytes(b"bad")
            with self.assertRaises(ValueError):
                build(root, {"fsbu":hashlib.sha256(data).hexdigest()})
            self.assertTrue(search("ФСБУ 1600",root))

    def test_metadata_only_path_never_samples_or_schedules(self):
        for engine in ("impala", "greenplum"):
            with self.subTest(engine=engine):
                status, _, entry = self.call("connections", {
                    "label": engine, "engine": engine, "host": "warehouse.example", "schema": "risk",
                    "username": "reader", "database": "bank",
                }, self.owner)
                self.assertEqual(status, 201)
                source = {"id": entry["id"], "table": "loan_balances"}
                driver = Mock()
                cursor = driver.cursor.return_value
                cursor.fetchmany.return_value = cursor.fetchall.return_value = COLUMNS
                with patch("dataguard.table_source.open_source", return_value=driver) as connect:
                    self.assertEqual(self.call("rules/schema", source, self.other)[0], 404)
                    self.assertEqual(self.call("rules/schema", {**source, "monitor": True}, self.owner)[0], 400)
                    with self.server.jobs.monitor_slot(1, entry, entry["id"]):
                        self.assertEqual(self.call("rules/schema", source, self.owner)[0], 409)
                    connect.assert_not_called()
                    status, _, info = self.call("rules/schema", {**source, "password": "transient-demo"}, self.owner)
                    self.assertEqual(status, 200, info)
                    self.assertEqual([c["name"] for c in info["columns"]], ["amount", "day", "code"])
                    cursor.execute.assert_called_once()
                    query = cursor.execute.call_args.args[0]
                    self.assertIn("DESCRIBE" if engine == "impala" else "information_schema.columns", query)
                    self.assertNotIn("transient-demo", str(info))
                status, _, draft = self.call("rules/preview", {**source, "text": TEXT,
                                             "day_column": "day", "day": "2026-12-01"}, self.owner)
                self.assertEqual((status, draft["status"]), (200, "ready"))
                self.assertTrue(draft["credential_env"])
                self.assertEqual(self.call("rules", cookie=self.owner)[2], [])
                self.assertEqual(self.call("monitors", cookie=self.owner)[2], [])

    def test_metadata_only_path_rejects_empty_or_local_sources(self):
        self.prepare()
        self.assertEqual(self.call("rules/schema", self.source, self.owner)[0], 400)
        _, _, entry = self.call("connections", {"label": "impala", "engine": "impala", "host": "test.example",
                                               "schema": "risk", "username": "reader"}, self.owner)
        with patch("dataguard.table_source.open_source") as connect:
            connect.return_value.cursor.return_value.fetchmany.return_value = []
            self.assertEqual(self.call("rules/schema", {"id": entry["id"], "table": "missing"}, self.owner)[0], 404)
        self.assertEqual(self.server.jobs.active_scopes, set())

    def prepare(self):
        self.server.monitor_stop.set()
        for thread in self.server.rule_worker.threads:
            thread.join()
        book = self.server.state.import_excel(1, "data.csv", b"amount;code\n-1;a\n2;b\n")
        self.source = {"id": book["id"], "table": book["sheets"][0]["table"]}
        self.assertEqual(self.call("profile", self.source, self.owner)[0], 200)

    def preview(self, text="Количество строк > 2"):
        status, _, draft = self.call("rules/preview", {**self.source, "text": text}, self.owner)
        self.assertEqual((status, draft.get("status")), (200, "ready"), draft)
        return dict(token=draft["token"], boundary_ok=draft["boundary_ok"], interval_seconds=60, confirmed=True)

    def test_scheduled_reads_skip_only_known_current_import(self):
        from dataguard import monitoring
        from dataguard.workspace import file_revision
        self.prepare()
        self.server.monitor_worker.join()
        state = self.server.state
        key = self.source["id"]
        self.assertEqual(self.call("profile", {**self.source,"monitor":True,"interval_seconds":60}, self.owner)[0],200)
        self.assertEqual(self.call("rules/confirm", self.preview(), self.owner)[0],200)
        self.server.rule_worker.check_due()
        def tick():
            with state.transaction() as db:
                db.execute("UPDATE mart_watch_settings SET next_at=0")
                db.execute("UPDATE custom_rules SET next_at=0")
            self.server.monitor_worker.check_due()
            self.server.rule_worker.check_due()
            with state.transaction() as db:
                self.assertGreater(db.execute("SELECT min(next_at) FROM mart_watch_settings").fetchone()[0],0)
                self.assertGreater(db.execute("SELECT min(next_at) FROM custom_rules").fetchone()[0],0)
                return (db.execute("SELECT observations, observed_at FROM mart_monitors").fetchone(),
                        db.execute("SELECT status, checked_at FROM custom_rules").fetchone())
        with patch.object(monitoring,"profile_table",wraps=monitoring.profile_table) as read, \
                patch.object(rules,"evaluate",wraps=rules.evaluate) as evaluate:
            initial = tick()
            self.assertEqual(initial,tick())
            read.assert_not_called()
            evaluate.assert_not_called()
            self.assertEqual(initial[1][0],"breach")
            # Same row count, different values, new import ID.
            profile = state.connection(1,key)
            state.import_excel(1,"data.csv",b"amount;code\n0;a\n2;b\n",replace=f"{key}:{file_revision(profile)}")
            fresh = tick()
            self.assertNotEqual(initial,fresh)
            self.assertEqual(fresh,tick())
            self.assertEqual((read.call_count,evaluate.call_count),(1,1))
            source = state.connection(1,key)
            path = state.sandbox_file(1,source["_sandbox_key"])
            parked = path.with_suffix(".offline")
            path.rename(parked)
            try:
                self.assertEqual(tick()[1][0],"error")
            finally:
                parked.rename(path)
            tick()
            self.assertEqual((read.call_count,evaluate.call_count),(3,3))

    def test_external_engines_cannot_claim_file_revisions(self):
        from dataguard.monitoring import confirmed_import
        for engine in ("postgres","greenplum","impala","sqlite"):
            self.assertIsNone(confirmed_import({"engine":engine, "_sandbox_key":"a"*32,
                                                "_sandbox_path":__file__}))

    def test_ownership_explicit_boundary_immutable_and_idempotent(self):
        self.prepare()
        file = {"format": "txt", "data": base64.b64encode(TEXT.encode()).decode()}
        self.assertEqual(self.call("rules/document", file)[0], 401)
        self.assertEqual(self.call("rules/document", file, self.owner)[2]["text"], TEXT)
        self.assertEqual(self.call("rules/preview", {**self.source, "text": TEXT}, self.other)[0], 404)
        self.assertNotIn("token", self.call("rules/preview", {**self.source, "text": "сколько-нибудь"}, self.owner)[2])
        body = self.preview()
        for diff in ({"confirmed": False}, {"boundary_ok": True}, {"interval_seconds": 1}, {"sql": "bad"}):
            self.assertEqual(self.call("rules/confirm", {**body, **diff}, self.owner)[0], 400)
        self.assertEqual(self.call("rules/confirm", body, self.other)[0], 404)
        self.assertEqual(self.call("rules", cookie=self.owner)[2], [])
        self.assertEqual(self.call("rules/confirm", body, self.owner)[0], 200)
        self.assertEqual(self.call("rules/confirm", body, self.owner)[0], 409)
        self.assertEqual(len(self.call("rules", cookie=self.owner)[2]), 1)
        self.assertEqual(self.call("rules", cookie=self.other)[2], [])
        self.assertEqual(self.call("rules/pause", {"token": body["token"]}, self.other)[0], 404)

    def test_busy_source_blocks_ordinary_schedule_too(self):
        self.prepare()
        self.call("profile", {**self.source, "monitor": True, "interval_seconds": 60}, self.owner)
        with self.server.state.transaction() as db:
            db.execute("UPDATE mart_watch_settings SET next_at=0")
        self.server.jobs.active_scopes.add(("source", self.source["id"]))
        with patch("dataguard.monitoring.profile_table") as read:
            self.server.monitor_worker.check_due()
            read.assert_not_called()

    def test_expiry_duplicate_and_isolated_source_slot(self):
        self.prepare()
        body = self.preview()
        with self.server.state.transaction() as db:
            db.execute("UPDATE custom_rules SET expires=0")
        self.assertEqual(self.call("rules/confirm", body, self.owner)[0], 409)
        for status in (200, 409):
            self.assertEqual(self.call("rules/confirm", self.preview(), self.owner)[0], status)
        self.server.jobs.active_scopes.add(("source", self.source["id"]))
        with patch.object(rules, "evaluate") as read:
            self.server.rule_worker.check_due()
            read.assert_not_called()
        self.server.jobs.active_scopes.clear()
        self.server.rule_worker.check_due()
        self.assertEqual(self.call("rules", cookie=self.owner)[2][0]["status"], "breach")

    def test_independent_rules_numeric_and_null_read_the_entire_sheet(self):
        self.prepare()
        for text in ("Значение «amount» >= 0", TEXT):
            self.assertEqual(self.call("rules/confirm", self.preview(text), self.owner)[0], 200)
            self.server.rule_worker.check_due()
        results = self.call("rules", cookie=self.owner)[2]
        self.assertEqual([r["status"] for r in results], ["pass", "breach"])
        self.assertIn("1 из 2", results[1]["detail"])

    def test_due_rules_share_one_read_and_keep_independent_state(self):
        self.prepare()
        for text in (TEXT, "Количество строк > 2", "Значение «amount» >= 0", "Количество строк > 99"):
            body = self.preview(text)
            self.assertEqual(self.call("rules/confirm", body, self.owner)[0], 200)
        with self.server.state.transaction() as db:
            db.execute("UPDATE custom_rules SET next_at=9999999999 WHERE token=?", (body["token"],))
        with patch.object(rules, "execute", wraps=rules.execute) as execute:
            self.server.rule_worker.check_due()
            execute.assert_called_once()
        listing = self.call("rules", cookie=self.owner)[2]
        self.assertEqual([r["status"] for r in listing], ["pending", "breach", "breach", "pass"])
        self.assertEqual(len({r["next_at"] for r in listing[1:]}), 1)
        events = self.call("monitor/incidents", cookie=self.owner)[2]
        self.assertEqual(len({e["incident_id"] for e in events}), 2)

    def test_pause_one_rule_mid_batch_and_never_rescan_after_failure(self):
        self.prepare()
        for text in (TEXT, "Количество строк > 2", "Значение «amount» >= 0"):
            body = self.preview(text)
            self.call("rules/confirm", body, self.owner)
        def fail(*args):
            self.assertEqual(self.call("rules/pause", {"token": body["token"]}, self.owner)[0], 200)
            raise TimeoutError("driver secret")
        with patch.object(rules, "evaluate_batch", side_effect=fail) as batch, patch.object(rules, "evaluate") as single:
            self.server.rule_worker.check_due()
            batch.assert_called_once()
            single.assert_not_called()
        items = self.call("rules", cookie=self.owner)[2]
        self.assertEqual([x["status"] for x in items], ["error", "error", "paused"])
        self.assertEqual([x["failures"] for x in items], [1, 1, 0])
        events = self.call("monitor/incidents", cookie=self.owner)[2]
        self.assertEqual(len(events), 2)
        self.assertNotIn("driver secret", str(items))

    def test_real_duckdb_incidents_retries_and_stale_results(self):
        self.prepare()
        body = self.preview()
        self.call("rules/confirm", body, self.owner)
        run = self.server.rule_worker.check_due
        run()
        def latest():
            return self.call("rules", cookie=self.owner)[2][0]
        def due():
            with self.server.state.transaction() as db:
                db.execute("UPDATE custom_rules SET next_at=0")
        self.assertEqual(latest()["status"], "breach")
        event, = self.call("monitor/incidents", cookie=self.owner)[2]
        detail = self.call("monitor/incidents/" + str(event["id"]), cookie=self.owner)[2]
        self.assertIn("2", str(detail["timeline"][0]["summary"]))
        # Trigger a fresh read before simulating a driver failure on both attempts.
        path = self.server.state.source_profile(1, self.server.state.connection(1,self.source["id"]))["_sandbox_path"]
        os.utime(path, (100,100))
        for _ in range(2):
            due()
            with patch.object(rules, "evaluate", side_effect=TimeoutError("secret_value")):
                run()
        self.assertNotIn("secret_value", str(latest()))
        self.assertEqual(latest()["failures"], 2)
        events = self.call("monitor/incidents", cookie=self.owner)[2]
        self.assertEqual([e["status"] for e in events], ["opened", "opened"])
        due()
        def pause(*args):
            self.call("rules/pause", {"token": body["token"]}, self.owner)
            return {"status": "pass", "detail": "ok"}
        with patch.object(rules, "evaluate", side_effect=pause):
            run()
        self.assertEqual(latest()["status"], "paused")
        self.assertEqual(self.call("monitor/incidents", cookie=self.owner)[2], events)
        self.assertEqual(self.call("rules/resume", {"token": body["token"]}, self.owner)[0], 200)
        with patch.object(rules, "evaluate", return_value={"status": "pass", "detail": "ok"}):
            run()
        self.assertEqual(latest()["failures"], 0)
        self.assertEqual(len(self.call("monitor/incidents", cookie=self.owner)[2]), 4)
        self.assertEqual(self.call("monitor/incidents", cookie=self.other)[2], [])

    def test_cross_product_dry_run_separates_signals_without_creating_tickets(self):
        self.prepare()
        def limit(key,terms,op,threshold,authority="internal",unit="RUB"):
            return dict(id=key,terms=terms,op=op,threshold=threshold,unit=unit,entity="firm",
                        valid_from="2024-01-01",valid_to=None,authority=authority)
        body=dict(day="2024-02-29",rules=[
            limit("a",{"payments.net":"1","treasury.cash":"-1"},">=","0"),
            limit("b",{"treasury.cash":"1","loans.drawn":"-1"},">=","0"),
            limit("c",{"loans.drawn":"1","payments.net":"-1"},">=","0.01"),
            limit("d",{"invoices.orders":"2","payments.legs":"-1"},"=","0",unit="COUNT"),
            limit("e",{"payments.legs":"1"},"=","17",unit="COUNT"),
            limit("f",{"budget.cost":"1"},">","50"),
            limit("g",{"budget.cost":"1"},"<=","50","basel")])
        endpoint="rules/compatibility"
        self.assertIn(self.call(endpoint,body)[0],(401,403))
        code,_,data=self.call(endpoint,body,self.owner)
        self.assertEqual(code,200)
        self.assertEqual(data["findings"],[dict(status="conflict",core=["a","b","c"]),
            dict(status="conflict",core=["d","e"]),dict(status="benchmark_gap",core=["f","g"])])
        self.assertNotIn("treasury",str(data))
        self.assertEqual(self.call("rules/conflicts",cookie=self.owner)[2]["items"],[])
        body["rules"][0]["terms"]={"private_marker":"1"}
        code,_,error=self.call(endpoint,body,self.owner)
        self.assertEqual(code,400)
        self.assertNotIn("private_marker",str(error))

    def test_graph_dry_run_and_owner_bound_candidate_confirmation(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from dataguard import regulatory_corpus as corpus
        from dataguard.source_markdown import markdown
        self.prepare()
        self.assertEqual(self.call("rules/graph")[0],401)
        body=dict(key="cbr:universal:Н6",day="2026-03-31",format="json",payload='{"risk":26}',fields={"Н6":"risk"})
        status,_,check=self.call("rules/try",body,self.owner)
        self.assertEqual(status,200)
        self.assertEqual(check["status"],"outside")
        body.update(payload='{"risk":1234,"risk":"private_marker"}')
        status,_,failure=self.call("rules/try",body,self.owner)
        self.assertEqual(status,400)
        self.assertNotIn("private_marker",str(failure))
        with TemporaryDirectory() as d,patch.object(corpus,"ROOT",Path(d)):
            src=("cbr","590-П","a"*64,markdown("a"*64,["Резерв должен быть выше порога."]))
            corpus.build(Path(d),[src])
            found=self.call("rules/candidates",dict(query="резерв"),self.owner)[2]["items"]
            ref=found[0]["id"]
            spec={**self.source,"text":TEXT,"candidate":ref,"valid_from":"2026-01-01","report_date":"2026-01-31"}
            self.assertEqual(self.call("rules/preview",spec,self.other)[0],404)
            draft=self.call("rules/preview",spec,self.owner)[2]
            self.assertEqual(draft["evidence"]["digest"],"a"*64)
            self.assertEqual(self.call("rules",cookie=self.owner)[2],[])
            confirm=dict(token=draft["token"],boundary_ok=draft["boundary_ok"],interval_seconds=60,confirmed=True)
            corpus.build(Path(d),[("cbr","590-П","b"*64,markdown("b"*64,["Новая редакция"]))])
            self.assertEqual(self.call("rules/confirm",confirm,self.owner)[0],409)
            corpus.build(Path(d),[src])
            self.assertEqual(self.call("rules/confirm",confirm,self.owner)[0],200)
            for cookie,expected in [(self.owner,True),(self.other,False)]:
                data=self.call("rules/graph",cookie=cookie)[2]
                self.assertEqual(any(n.get("candidate")==ref for n in data["nodes"]),expected)
                self.assertNotIn(draft["token"],str(data))

    def test_revision_half_open_slice_recheck_preserves_original_and_isolation(self):
        self.prepare()
        def proposal(text,**extra):
            return self.call("rules/preview",{**self.source,"text":text,"valid_from":"2026-01-01",
                             "valid_to":"2026-04-01","report_date":"2026-01-01",**extra},self.owner)
        def confirm(item):
            return self.call("rules/confirm",dict(token=item["token"],boundary_ok=item["boundary_ok"],
                             confirmed=True,interval_seconds=60),self.owner)[0]
        status,_,first=proposal("Количество строк >= 2")
        self.assertEqual(status,200)
        self.assertEqual(proposal(TEXT,report_date="2026-04-01")[0],400)
        self.assertEqual(proposal(TEXT,valid_from="2026-06-01")[0],400)
        self.assertEqual(confirm(first),200)
        self.server.rule_worker.check_due()
        previous,=self.call("rules",cookie=self.owner)[2]
        self.assertEqual(previous["status"],"pass")
        status,_,next_rule=proposal("Количество строк > 2",replaces=previous["rule_id"])
        self.assertEqual(next_rule["affected"],["2026-01-01"])
        self.assertEqual(self.call("rules",cookie=self.owner)[2][0]["status"],"pass")
        self.assertEqual(confirm(next_rule),200)
        self.server.rule_worker.check_due()
        current,=self.call("rules",cookie=self.owner)[2]
        self.assertEqual(current["status"],"breach")
        self.assertEqual(current["rule_id"],previous["rule_id"])
        history=self.call("rules/history",cookie=self.owner)[2]["items"]
        self.assertEqual([x["status"] for x in history],["breach","pass"])
        self.assertEqual(history[1]["superseded_at"],history[0]["recorded_at"])
        self.assertEqual(history[1]["valid_to"],"2026-04-01")
        self.assertEqual(self.call("rules/history",cookie=self.other)[2]["items"],[])
        self.assertEqual(confirm(next_rule),404)

    def test_conflict_checked_again_under_confirmation_lock(self):
        self.prepare()
        def proposal(text):
            return self.call("rules/preview",{**self.source,"text":text,"valid_from":"2026-01-01",
                    "valid_to":"2027-01-01","report_date":"2026-05-01"},self.owner)[2]
        def confirm(draft):
            return self.call("rules/confirm",dict(token=draft["token"],boundary_ok=draft["boundary_ok"],
                             confirmed=True,interval_seconds=60),self.owner)[0]
        upper=proposal("Количество строк < 10")
        lower=proposal("Количество строк >= 10")
        self.assertEqual(confirm(lower),200)
        self.assertEqual(confirm(upper),200)
        again=proposal("Количество строк < 10")
        self.assertEqual(again["status"],"ready")
        self.assertIn("2026-05-01",again["conflict"])
        self.assertEqual(len(self.call("rules",cookie=self.owner)[2]),2)
        self.assertEqual(self.call("support/tickets",cookie=self.other)[0],403)
        self.assertEqual(self.call("support/tickets",cookie=self.owner)[0],403)
        self.assertEqual(self.call("rules/conflicts",cookie=self.other)[2]["items"],[])
        with self.server.state.transaction() as db:
            db.execute("INSERT INTO support_staff(user_id) VALUES(2)")
        items=self.call("support/tickets",cookie=self.other)[2]["items"]
        ticket,=items
        self.assertNotIn(lower["token"],str(items))
        self.assertNotIn(self.source["table"],str(items))
        self.assertNotIn("connection_id",ticket)
        self.assertEqual(ticket["status"],"open")
        update={"id":ticket["id"],"status":"reviewing","version":1}
        self.assertEqual(self.call("support/update",update,self.owner)[0],403)
        self.assertEqual(self.call("support/update",update,self.other)[0],200)
        self.assertEqual(self.call("support/update",update,self.other)[0],409)
        update.update(version=2,status="check_scope")
        self.assertEqual(self.call("support/update",update,self.other)[0],200)
        self.assertEqual(self.call("rules/conflicts",cookie=self.owner)[2]["items"][0]["status"],"check_scope")
        with self.server.state.transaction() as db:
            db.execute("DELETE FROM support_staff WHERE user_id=2")
        self.assertEqual(self.call("support/tickets",cookie=self.other)[0],403)
        self.assertEqual(self.call("support/update",update,self.other)[0],403)
        self.server.rule_worker.check_due()
        self.assertEqual({x["status"] for x in self.call("rules",cookie=self.owner)[2]},{"pass","breach"})

    def test_support_receives_joint_conflict_without_column_names(self):
        self.prepare()
        book=self.server.state.import_excel(1,"sample.json",b'[{"part_a":60,"part_b":50}]')
        source=dict(id=book["id"],table=book["sheets"][0]["table"])
        self.assertEqual(self.call("profile",source,self.owner)[0],200)
        for condition in ("Значение «part_a» >= 60","Значение «part_b» >= 50","Сумма «part_a» и «part_b» <= 100"):
            proposal=self.call("rules/preview",{**source,"text":condition},self.owner)[2]
            self.assertEqual(proposal["status"],"ready",proposal)
            self.assertEqual(self.call("rules/confirm",dict(token=proposal["token"],
                boundary_ok=True,interval_seconds=60,confirmed=True),self.owner)[0],200)
        ticket,=self.call("rules/conflicts",cookie=self.owner)[2]["items"]
        self.assertEqual(ticket["reason"],"joint_conflict")
        self.assertEqual(len(ticket["rules"]),3)
        self.assertNotIn("part_a",str(ticket))
        self.assertNotIn("part_b",str(ticket))

    def test_changed_evidence_aborts_revision_and_preserves_history(self):
        self.prepare()
        def propose(text, **changes):
            return self.call("rules/preview",dict(**self.source,text=text,valid_from="2026-01-01",
                report_date="2026-01-01",**changes),self.owner)
        def confirm(item):
            return self.call("rules/confirm",dict(token=item["token"],boundary_ok=item["boundary_ok"],
                 confirmed=True,interval_seconds=60),self.owner)[0]
        self.assertEqual(confirm(propose("Количество строк >= 2")[2]),200)
        self.server.rule_worker.check_due()
        previous,=self.call("rules",cookie=self.owner)[2]
        history=self.call("rules/history",cookie=self.owner)[2]
        def change():
            return propose("Количество строк > 2",replaces=previous["rule_id"])
        draft=change()[2]
        self.assertNotIn("plan",draft)
        with patch("dataguard.monitoring.confirmed_import",return_value="b"*64):
            self.assertEqual(confirm(draft),409)
            self.assertEqual(change()[0],409)
        self.assertEqual(history,self.call("rules/history",cookie=self.owner)[2])
        self.assertEqual(self.call("rules",cookie=self.owner)[2][0]["status"],"pass")

    def test_retroactive_change_only_recalculates_covered_dates(self):
        self.prepare()
        book=self.server.state.import_excel(1,"slices.json",b'[{"date":"2026-01-01","amount":7},{"date":"2026-02-01","amount":8},{"date":"2026-03-01","amount":9}]')
        source=dict(id=book["id"],table=book["sheets"][0]["table"])
        self.assertEqual(self.call("profile",source,self.owner)[0],200)
        def preview(day,**kw):
            body=dict(**source,text="Значение «amount» >= 5",day_column="date",day=day,valid_from="2026-01-01")
            body.update(kw)
            return self.call("rules/preview",body,self.owner)[2]
        def approve(item):
            return self.call("rules/confirm",dict(token=item["token"],boundary_ok=True,interval_seconds=60,confirmed=True),self.owner)[0]
        for month in ("01","02","03"):
            self.assertEqual(approve(preview("2026-"+month+"-01")),200)
            self.server.rule_worker.check_due()
        previous={r["report_date"]:r["rule_id"] for r in self.call("rules",cookie=self.owner)[2]}
        change=preview("2026-01-01",text="Значение «amount» >= 10",replaces=previous["2026-01-01"],valid_to="2026-03-01")
        self.assertEqual(change["affected"],["2026-01-01","2026-02-01"])
        self.assertEqual(approve(change),200)
        for _ in range(2):
            self.server.rule_worker.check_due()
        rows=self.call("rules",cookie=self.owner)[2]
        self.assertEqual({r["report_date"]:r["status"] for r in rows},
                         {"2026-01-01":"breach","2026-02-01":"breach","2026-03-01":"pass"})
        self.assertEqual(len(self.call("rules/history",cookie=self.owner)[2]["items"]),5)
