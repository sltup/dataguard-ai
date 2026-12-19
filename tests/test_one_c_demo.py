import csv
import json
import os
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import test_live_monitoring as live
from dataguard import one_c_demo as demo


class ReconciliationTest(unittest.TestCase):
    def test_all_snapshots_match_handwritten_acceptance_table(self):
        with (demo.ROOT / "expected.csv").open(encoding="utf-8") as file:
            expected = list(csv.DictReader(file, delimiter=";"))
        self.assertCountEqual([(e["client"], e["case"]) for e in expected], list(demo.cases()))
        for row in expected:
            with self.subTest(case=row["case"]):
                report = demo.replay(row["client"], row["case"])
                self.assertEqual(report["status"], row["status"])
                self.assertEqual(report["break_at"] or "", row["break_at"])
                self.assertEqual(len(report["differences"]), int(row["differences"]))
                for side in ("bank", "one_c", "dwh"):
                    self.assertEqual(report["sources"].get(side, {}).get("closing"),
                                     int(row[side]) if row[side] else None)

    def test_loss_and_compensating_duplicate(self):
        lost = demo.replay("north", "lost")
        self.assertEqual(lost["status"], "mismatch")
        self.assertEqual(lost["break_at"], "one_c_dwh")
        self.assertEqual([lost["sources"][k]["closing"] for k in ("bank", "one_c", "dwh")],
                         [115000000, 115000000, 127000000])
        self.assertEqual(lost["delta"], 12000000)
        self.assertEqual([(i["number"], i["kind"]) for i in lost["differences"]], [("102", "missing")])
        hidden = demo.replay("north", "offset")
        self.assertEqual(hidden["status"], "mismatch")
        self.assertEqual(hidden["delta"], 0)
        fixed = demo.replay("north", "offset_fixed")
        self.assertEqual(fixed["status"], "matched")
        self.assertEqual(fixed["sources"]["bank"], hidden["sources"]["bank"])
        self.assertEqual(hidden["sources"]["bank"], hidden["sources"]["dwh"])
        self.assertEqual({(i["number"], i["kind"]) for i in hidden["differences"]},
                         {("103", "missing"), ("104", "duplicate")})

    def test_not_posted_and_incomplete_never_clean(self):
        unposted = demo.replay("north", "unposted")
        self.assertEqual(unposted["break_at"], "bank_one_c")
        self.assertEqual(unposted["differences"][0]["kind"], "unposted")
        self.assertEqual(unposted["sources"]["one_c"], unposted["sources"]["dwh"])
        incomplete = demo.replay("north", "incomplete")
        self.assertEqual(incomplete["status"], "incomplete")
        self.assertIsNone(incomplete["delta"])
        self.assertIsNone(incomplete["break_at"])
        self.assertEqual(demo.replay("north", "clean")["status"], "matched")

    def test_bank_contract_execution_date_exact_money_and_boundaries(self):
        data = demo.bank_file("north", "clean")
        text = data.decode("cp1251")
        self.assertIn("1CClientBankExchange", text)
        self.assertIn("Дата=29.11.2026", text)
        for encoding, name in (("cp866", "DOS"), ("cp1251", "Windows")):
            statement = demo.parse_statement(text.replace("Windows", name).encode(encoding))
            self.assertEqual(statement["opening"], 100000000)
            self.assertEqual(statement["rows"][0].day, "2026-11-30")
        for bad in (text.replace("КонецФайла", ""), text.replace("КонецДокумента", "", 1),
                    text.replace("Сумма=", "Сумма=0.01\r\nСумма=", 1),
                    text.replace("Сумма=120000.00", "Сумма=120000.001"),
                    text.replace("ДатаСписано=30.11.2026", "ДатаСписано=01.12.2026", 1),
                    text.replace("КонечныйОстаток=1150000.00", "КонечныйОстаток=1149999.99"),
                    text.replace("Windows", "UTF-8"), text.replace("Платежное поручение", "Другой тип")):
            with self.subTest(fragment=bad[-30:]), self.assertRaises(ValueError):
                demo.parse_statement(bad.encode("cp1251"))

    def test_cross_client_input_and_missing_csv_record_are_rejected(self):
        statement = demo.parse_statement(demo.bank_file("north", "clean"))
        for raw in (demo.one_c_file("vector", "clean"), demo.one_c_file("north", "clean").splitlines()[0]):
            with self.assertRaises(ValueError):
                demo.read_ledger(raw, statement["account"], "north")
        self.assertNotIn(statement["account"], json.dumps(demo.replay("north", "lost")))

    def test_scoped_clients_and_exported_files(self):
        other = demo.replay("vector", "clean")
        self.assertEqual(other["status"], "matched")
        self.assertNotEqual(other["sources"]["dwh"]["closing"], 115000000)
        with self.assertRaises(ValueError):
            demo.replay("vector", "lost")
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            demo.export(root)
            case = root / "north" / "lost"
            self.assertEqual((case / "bank.txt").read_bytes(), demo.bank_file("north", "lost"))
            self.assertIn("102", (case / "one_c.csv").read_text())
            self.assertTrue((root / "dwh.sql").is_file())
            self.assertEqual(json.loads((case / "result.json").read_text()), demo.replay("north", "lost"))
            with self.assertRaises(FileExistsError):
                demo.export(root)

    @unittest.skipUnless(os.getenv("DATAGUARD_TEST_ONE_C_PG"), "optional isolated PostgreSQL test")
    def test_postgres_and_duckdb_agree(self):
        import psycopg2
        with closing(psycopg2.connect(os.environ["DATAGUARD_TEST_ONE_C_PG"])) as db:
            with db.cursor() as cursor:
                cursor.execute(demo.SQL.read_text())
                for client, case in demo.cases():
                    self.assertEqual(demo.replay(client, case, postgres=cursor), demo.replay(client, case))


class OneCWorkspaceTest(unittest.TestCase):
    setUp = live.LiveMonitoringTest.setUp
    call = live.LiveMonitoringTest.call
    signup = live.LiveMonitoringTest.signup

    def test_private_demo_idempotency_and_recovery(self):
        self.assertEqual(self.call("one-c/demo/start", {})[0], 401)
        def start(cookie):
            status, _, info = self.call("one-c/demo/start", {}, cookie)
            self.assertEqual(status, 200, info)
            return info["clients"]
        north, vector = start(self.owner)
        self.assertEqual([north["label"], vector["label"]], ["Север", "Вектор"])
        self.assertEqual(vector["report"]["status"], "matched")
        self.assertEqual(start(self.owner), [north, vector])
        foreign = start(self.other)[0]
        self.assertNotEqual(foreign["id"], north["id"])
        def post(case, key=north["id"], cookie=self.owner, **extra):
            status, _, result = self.call("one-c/demo/check", {"client_id": key, "case": case, **extra}, cookie)
            return status, result
        self.assertEqual(post("lost", cookie=self.other)[0], 404)
        self.assertEqual(post("lost", key=vector["id"])[0], 400)
        self.assertEqual(post("lost", owner=2)[0], 400)
        self.assertEqual(post("../other")[0], 400)
        status, lost = post("lost")
        self.assertEqual(status, 200)
        self.assertEqual(lost["incident"]["status"], "opened")
        self.assertEqual(post("lost")[1], lost)
        unavailable = post("incomplete")[1]
        self.assertEqual(unavailable["incident"], lost["incident"])
        recovered = post("clean")[1]
        self.assertEqual(recovered["incident"]["id"], lost["incident"]["id"])
        self.assertEqual(recovered["incident"]["status"], "resolved")
        self.assertEqual(post("clean")[1], recovered)
        self.assertEqual(start(self.owner), [recovered, vector])
        self.assertEqual(start(self.other)[0], foreign)
        offset = post("offset")[1]
        self.assertNotEqual(offset["incident"]["id"], lost["incident"]["id"])
        post("incomplete")
        fixed = post("clean")[1]
        self.assertEqual(fixed["report"]["sources"]["bank"], offset["report"]["sources"]["bank"])
        self.assertEqual(fixed["report"]["sources"]["dwh"]["count"], 4)
        self.assertEqual(fixed["incident"]["status"], "resolved")
        self.assertEqual(post("clean")[1], fixed)
