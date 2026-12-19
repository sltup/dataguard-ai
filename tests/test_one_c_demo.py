import base64
import csv
import http.client
import json
import os
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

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
            self.assertNotIn(";102;", (case / "dwh.csv").read_text())
            for client, scenario in demo.cases():
                if scenario != "incomplete":
                    from dataguard.one_c_files import reconcile
                    files = root / client / scenario
                    account, report = reconcile(client, *((files / f).read_bytes()
                                       for f in ("bank.txt", "one_c.csv", "dwh.csv")))
                    self.assertEqual(account, demo.BANK[client][0])
                    expected = demo.replay(client, scenario)
                    for key in ("status", "sources", "break_at", "delta"):
                        self.assertEqual(report[key], expected[key])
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

    def clients(self, cookie):
        status, _, info = self.call("one-c/demo/start", {}, cookie)
        self.assertEqual(status, 200, info)
        return info["clients"]

    def member(self, key, action, cookie=None, username="other_analyst", **extra):
        return self.call("one-c/demo/members", {
            "client_id": key, "action": action, "username": username, **extra}, cookie or self.owner)

    def test_membership_is_per_client_and_only_owner_can_manage(self):
        north, vector = self.clients(self.owner)
        key = north["id"]
        self.assertEqual(self.call("one-c/demo/members", {"client_id": key, "username": "other_analyst",
                                                        "action": "add"})[0], 401)
        self.assertEqual(self.member(key, "add", username="monitor_demo")[0], 400)
        self.assertEqual(self.member(key, "add", username="not_registered")[0], 404)
        self.assertEqual(self.member(key, "add", role="owner")[0], 400)
        self.assertEqual(self.member(key, "add", self.other)[0], 404)
        for _ in range(2):
            self.assertEqual(self.member(key, "add", username="OTHER_ANALYST")[0], 200)
        own = self.clients(self.owner)[0]
        self.assertEqual(own["members"], ["other_analyst"])
        self.assertEqual(own["role"], "owner")
        # A first login with an existing assignment still gets its own two private fixtures.
        clients = self.clients(self.other)
        self.assertEqual(len(clients), 3)
        self.assertNotIn(vector["id"], str(clients))
        shared, = [c for c in clients if c["role"] == "member"]
        self.assertEqual((shared["id"], shared["owner"]), (key, "monitor_demo"))
        self.assertNotIn("members", shared)
        self.assertTrue(shared["can_change_case"])
        self.assertEqual(self.member(key, "remove", self.other)[0], 404)
        request = {"client_id": key, "case": "clean"}
        status, _, result = self.call("one-c/demo/check", request, self.other)
        self.assertEqual(status, 200)
        self.assertNotIn("members", result)
        self.assertEqual(result["role"], "member")
        self.assertEqual(result["incident"]["status"], "resolved")
        self.assertEqual(self.clients(self.owner)[0]["revision"], result["revision"])
        self.assertEqual(self.clients(self.other)[0]["report"]["case"], "lost")
        self.assertEqual(self.call("connections", cookie=self.other)[2], [])
        self.assertEqual(self.member(key, "remove")[0], 200)
        self.assertNotIn(key, str(self.clients(self.other)))
        self.assertEqual(self.call("one-c/demo/check", request, self.other)[0], 404)
        self.assertEqual(self.clients(self.owner)[0]["members"], [])

    def test_member_can_rerun_control_without_changing_its_data(self):
        _, control = self.clients(self.owner)
        self.assertEqual(self.member(control["id"], "add")[0], 200)
        request = {"client_id": control["id"], "case": "clean"}
        with patch("dataguard.one_c_api.replay", wraps=demo.replay) as execute:
            status, _, result = self.call("one-c/demo/check", request, self.other)
            self.assertEqual(status, 200)
            execute.assert_called_once_with("vector", "clean")
        self.assertEqual(result["report"], control["report"])
        self.assertEqual(result["revision"], control["revision"])
        self.assertEqual(self.call("one-c/demo/check", {**request, "case": "offset"}, self.other)[0], 400)

    def test_revoke_then_regrant_cannot_commit_a_stale_check(self):
        north, _ = self.clients(self.owner)
        key = north["id"]
        self.assertEqual(self.member(key, "add")[0], 200)
        def revoke_during_read(code, case):
            self.assertEqual(self.member(key, "remove")[0], 200)
            self.assertEqual(self.member(key, "add")[0], 200)
            return demo.replay(code, case)
        with patch("dataguard.one_c_api.replay", side_effect=revoke_during_read):
            status, _, result = self.call("one-c/demo/check", {"client_id": key, "case": "clean"}, self.other)
        self.assertEqual(status, 409)
        self.assertNotIn("report", result)
        self.assertEqual(self.clients(self.owner)[0]["revision"], north["revision"])

    def test_live_access_updates_never_stream_reports_or_usernames(self):
        north, _ = self.clients(self.owner)
        key = north["id"]
        with closing(http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)) as stream:
            stream.request("GET", "/api/monitor/events?after=0", headers={"Cookie": self.other})
            events = stream.getresponse()
            self.assertEqual(events.status, 200)
            for action in ("add", "check", "remove"):
                if action == "check":
                    self.assertEqual(self.call("one-c/demo/check", {"client_id": key, "case": "clean"}, self.owner)[0], 200)
                else:
                    self.assertEqual(self.member(key, action)[0], 200)
                for line in events:
                    if line.startswith(b"event: "):
                        self.assertEqual(line.strip(), b"event: one-c-changed")
                        self.assertRegex(events.readline().strip(), rb"^data: [0-9]+$")
                        break
                else:
                    self.fail("No access change was delivered.")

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


class FileWorkspaceTest(unittest.TestCase):
    setUp = live.LiveMonitoringTest.setUp
    call = live.LiveMonitoringTest.call
    signup = live.LiveMonitoringTest.signup
    account = "00000000000000000001"

    def create(self):
        body = {"label": "Север", "code": "north", "account": self.account}
        status, _, info = self.call("one-c/clients", body, self.owner)
        self.assertEqual(status, 200, info)
        self.assertNotIn(self.account, json.dumps(info))
        self.assertEqual(self.call("one-c/clients", body, self.owner)[0], 409)
        self.key = info["id"]

    def grant(self, action, cookie=None):
        return self.call("one-c/members", {"client_id": self.key, "username": "other_analyst",
                                           "action": action}, cookie or self.owner)[0]

    def listing(self, cookie=None):
        return self.call("one-c/clients", None, cookie or self.owner)[2]

    def bundle(self, revision=0, clean=False, next_day=False):
        rows = demo.one_c_file("north", "clean").decode().splitlines()[1:]
        mart = ["client;account;date;number;direction;amount;currency;row_count"]
        for i, line in enumerate(rows):
            if clean or i != 1:
                parts = line.split(";")
                mart.append(";".join(parts[:3] + parts[4:8] + ["3" if clean else "2"]))
        payload = {"client_id": self.key, "revision": revision}
        for key, raw in (("bank", demo.bank_file("north", "clean")), ("one_c", demo.one_c_file("north", "clean")),
                         ("dwh", "\n".join(mart).encode())):
            if next_day:
                raw = raw.replace(b"30.11.2026", b"01.12.2026").replace(b"2026-11-30", b"2026-12-01")
            payload[key] = base64.b64encode(raw).decode()
        return payload

    def send(self, body, cookie=None):
        status, _, data = self.call("one-c/import", body, cookie or self.owner)
        return status, data

    def test_cash_dashboard_counts_latest_version_per_day_and_respects_access(self):
        self.create()
        def overview(cookie=None, query=""):
            return self.call(f"one-c/clients/{self.key}/overview" + query, None, cookie or self.owner)
        self.assertEqual(overview()[0], 200)
        self.assertEqual(overview()[2]["days"], [])
        self.send(self.bundle())
        self.send(self.bundle(1, next_day=True))
        self.send(self.bundle(2, clean=True))
        self.assertEqual(overview(self.other)[0], 404)
        self.assertEqual(self.grant("add"), 200)
        data = overview(self.other)[2]
        self.assertEqual([x["date"] for x in data["days"]], ["2026-11-30","2026-12-01"])
        self.assertEqual(data["summary"], dict(incoming=60000000, outgoing=30000000, net=30000000,
                                             count=6, closing=115000000, unresolved=1, differences=1))
        self.assertNotIn("number", json.dumps(data))
        self.assertNotIn(self.account, json.dumps(data))
        self.assertEqual(overview(query="?month=2026-11")[2]["summary"]["unresolved"], 0)
        self.assertEqual(overview(query="?month=2026-13")[0], 400)
        self.grant("remove")
        self.assertEqual(overview(self.other)[0], 404)

    def test_scoped_three_way_import_and_only_owner_manages_access(self):
        self.create()
        self.assertEqual(self.call("one-c/clients")[0], 401)
        self.assertEqual(self.listing(self.other)["clients"], [])
        self.assertEqual(self.send(self.bundle(), self.other)[0], 404)
        self.assertEqual(self.grant("add"), 200)
        self.assertEqual(self.grant("remove", self.other), 404)
        member = self.listing(self.other)
        self.assertNotIn("members", member["clients"][0])
        status, item = self.send(self.bundle(), self.other)
        self.assertEqual(status, 200, item)
        self.assertEqual(item["role"], "member")
        self.assertEqual(item["report"]["delta"], 12000000)
        self.assertEqual(item["report"]["break_at"], "one_c_dwh")
        self.assertEqual(item["incident"]["status"], "opened")
        self.assertGreater(self.listing(self.other)["revision"], member["revision"])
        self.assertEqual(self.listing()["clients"][0]["report"], item["report"])
        self.assertNotIn(self.account, json.dumps(item))
        self.assertEqual(self.send(self.bundle(1))[1]["revision"], 1)
        self.assertEqual(self.send(self.bundle(0, True))[0], 409)
        self.assertEqual(self.grant("remove"), 200)
        self.assertEqual(self.listing(self.other)["clients"], [])
        self.assertEqual(self.send(self.bundle(1), self.other)[0], 404)

    def test_bad_or_missing_source_does_not_replace_a_day_or_close_incident(self):
        self.create()
        initial = self.send(self.bundle())[1]
        before = self.listing()
        full = self.bundle(1, True)
        for key in ("bank", "one_c", "dwh"):
            self.assertEqual(self.send({k: v for k, v in full.items() if k != key})[0], 400)
            self.assertEqual(self.send({**full, key: "!!!!"})[0], 400)
            self.assertEqual(self.send({**full, key: self.bundle(1, True, True)[key]})[0], 400)
        for old, new in ((b"north", b"other"), (b";3", b";9"), (b"RUB", b"EUR")):
            raw = base64.b64decode(full["dwh"]).replace(old, new)
            self.assertEqual(self.send({**full, "dwh": base64.b64encode(raw).decode()})[0], 400)
        other = dict(full)
        for k in ("bank", "one_c", "dwh"):
            other[k] = base64.b64encode(base64.b64decode(full[k]).replace(self.account.encode(), b"9"*20)).decode()
        self.assertEqual(self.send(other)[0], 400)
        self.assertEqual(self.listing(), before)
        second = self.send(self.bundle(1, True, True))[1]
        self.assertEqual(second["report"]["date"], "2026-12-01")
        self.assertEqual(second["open_days"], ["2026-11-30"])
        path = f"one-c/clients/{self.key}/days/2026-11-30"
        self.assertEqual(self.call(path, None, self.other)[0], 404)
        previous = self.call(path, None, self.owner)[2]
        self.assertEqual(previous["report"], initial["report"])
        self.assertEqual(previous["revision"], 2)
        self.assertEqual(previous["report_revision"], 1)
        fixed = self.send(self.bundle(2, True))[1]
        self.assertEqual(fixed["incident"], {**initial["incident"], "status": "resolved"})
        self.assertEqual(fixed["open_days"], [])
        self.assertEqual(fixed["revision"], 3)

    def test_regrant_during_parse_invalidates_the_write(self):
        self.create()
        self.grant("add")
        from dataguard.one_c_files import reconcile

        def revoke(*args):
            for action in ("remove", "add"):
                self.assertEqual(self.grant(action), 200)
            return reconcile(*args)

        with patch("dataguard.one_c_files.reconcile", side_effect=revoke):
            self.assertEqual(self.send(self.bundle(), self.other)[0], 409)
        self.assertIsNone(self.listing()["clients"][0]["report"])
