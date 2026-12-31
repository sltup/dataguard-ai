"""Dated regulatory approvals, preserved evidence and incident lifetimes, via FastAPI."""
import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlencode

import test_live_monitoring as live
from dataguard import regulatory_corpus as corpus
from dataguard.source_markdown import markdown


class ArchiveTest(unittest.TestCase):
    call = live.LiveMonitoringTest.call
    signup = live.LiveMonitoringTest.signup

    def setUp(self):
        live.LiveMonitoringTest.setUp(self)
        self.server.monitor_stop.set()
        for thread in self.server.rule_worker.threads:
            thread.join()
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.enterContext(patch.object(corpus, "ROOT", self.root))
        # Deliberately fictitious references. Matching text alone cannot change a rule.
        self.sources = [
            (agency, "Тест " + n, n * 64, markdown(n * 64, [word + " — резерв должен соответствовать действующему условию для отчётного среза."]))
            for n, word, agency in (("a", "резервирование", "cbr"), ("b", "изменение", "cbr"),
                                    ("d", "исключение", "minfin"))]
        self.sources += [("cbr", "Тест отмены", "c" * 64, markdown("c" * 64, [
            "Признать утратившим силу пункт о резервировании с 28 февраля 2026 года.",
            "Пример. Признать утратившим силу пункт о резервировании.",
            "Условие о резервировании не утрачивает силу.",
        ]))]
        corpus.build(self.root, self.sources)
        with closing(sqlite3.connect(self.root / "index.sqlite3")) as index:
            self.a, self.b, self.d = [r[0] for r in index.execute("SELECT id FROM fragments ORDER BY digest")]
        book = self.server.state.import_excel(1, "slices.csv", (
            b"date;amount;other\n2026-01-31;8;8\n2026-02-28;9;9\n2026-03-31;7;7\n"))
        self.source = {"id": book["id"], "table": book["sheets"][0]["table"]}
        self.ok("profile", self.source)

    def ok(self, path, body=None):
        status, _, reply = self.call(path, body, self.owner)
        self.assertEqual(status, 200, (path, reply))
        return reply

    def new(self, day, **changes):
        return dict(self.source, **dict(dict(text="Значение «amount» >= 10", day=day,
                    day_column="date", valid_from="2026-01-01", candidate=self.a), **changes))

    def enable(self, day, **changes):
        draft = self.ok("rules/preview", self.new(day, **changes))
        self.assertEqual(draft.get("status"), "ready", draft.get("question"))
        self.ok("rules/confirm", dict(token=draft["token"], boundary_ok=draft["boundary_ok"],
                                     confirmed=True, interval_seconds=60))
        self.server.rule_worker.check_due()
        return next(r for r in self.ok("rules") if r["report_date"] == day)

    def notices(self, item):
        return self.ok("rules/notices", dict(rule_id=item["rule_id"], query="резервировании"))["items"]

    def plan(self, item, when="2026-02-28", **changes):
        notice, = self.notices(item)
        body = dict(rule_id=item["rule_id"], effective_on=when, notice=notice["id"])
        body.update(changes)
        return self.ok("rules/repeal/preview", body)

    def approve(self, plan):
        return self.ok("rules/repeal/confirm", dict(token=plan["token"], confirmed=True))

    def test_change_keeps_both_sources_and_results_after_the_search_index_is_replaced(self):
        day = "2026-02-28"
        original = self.enable(day)
        before = self.ok("rules/history")["items"][0]
        self.enable(day, replaces=original["rule_id"], valid_from=day, candidate=self.b,
                    text="Значение «amount» >= 9")
        corpus.build(self.root, self.sources[2:])
        current, former = self.ok("rules/history")["items"]
        self.assertEqual([current["status"], former["status"]], ["pass", "breach"])
        self.assertEqual(former["archive_reason"], "amended")
        self.assertEqual(former["effective_on"], day)
        self.assertEqual(former["successor_id"], current["edition_id"])
        self.assertEqual(former["superseded_at"], current["recorded_at"])
        self.assertEqual(former["evidence"]["digest"], "a" * 64)
        self.assertEqual(current["evidence"]["digest"], "b" * 64)
        self.assertEqual(former["notice"], current["evidence"])
        self.assertEqual(former["revision"], before["revision"])
        self.assertEqual([event["status"] for event in self.ok("monitor/incidents")], ["opened", "amended"])
        # What the analyst knew then is distinct from which period the new rule covers.
        previous = self.ok("rules/history?" + urlencode({"day": day, "known_at": before["checked_at"]}))
        self.assertEqual(previous["items"], [before])
        self.assertEqual(self.ok("rules/history?archived=true")["items"], [former])
        self.assertEqual(self.ok("rules/history?day=2026-01-31")["items"], [])

    def test_retroactive_repeal_closes_only_its_incidents_keeps_earlier_slices_and_paused_results(self):
        jan, feb, mar = [self.enable(day) for day in ("2026-01-31", "2026-02-28", "2026-03-31")]
        self.ok("rules/pause", {"token": mar["token"]})
        self.enable("2026-02-28", text="Значение «amount» >= 11")
        self.enable("2026-03-31", candidate=self.b)
        self.assertEqual(len(self.ok("monitor/incidents")), 5)
        plan = self.plan(feb)
        self.assertEqual(plan["affected"], ["2026-02-28", "2026-03-31"])
        self.assertEqual(plan["incidents"], 2)
        self.assertEqual(plan["paused"], 1)
        self.assertEqual(len(self.ok("rules")), 5)
        self.assertEqual(self.ok("rules/history?archived=true")["items"], [])
        self.assertEqual(self.approve(plan)["affected"], plan["affected"])
        remaining = self.ok("rules")
        self.assertEqual(len(remaining), 3)
        self.assertIn(jan["rule_id"], [i["rule_id"] for i in remaining])
        for item in (feb, mar):
            self.assertEqual(self.call("rules/resume", {"token": item["token"]}, self.owner)[0], 409)
        archive = self.ok("rules/history?archived=true")["items"]
        self.assertEqual(len(archive), 2)
        for version in archive:
            self.assertEqual(version["archive_reason"], "repealed")
            self.assertEqual(version["effective_on"], "2026-02-28")
            self.assertEqual(version["status"], "breach")
            self.assertEqual(version["evidence"]["id"], self.a)
            self.assertEqual(version["notice"]["digest"], "c" * 64)
            self.assertIsNone(version["successor_id"])
            self.assertNotIn("token", version)
            self.assertNotIn("amount", str(version))
        events = self.ok("monitor/incidents")
        self.assertEqual([e["status"] for e in events], ["opened"] * 5 + ["withdrawn"] * 2)
        self.assertEqual({e["incident_id"] for e in events[-2:]}, {e["id"] for e in events[1:3]})
        for event in events[-2:]:
            detail = self.ok("monitor/incidents/" + str(event["id"]))
            self.assertEqual(detail["status"], "withdrawn")
            self.assertIn("Основание утратило силу", str(detail["timeline"][-1]["summary"]))
        self.assertEqual(self.call("rules/history?archived=true", cookie=self.other)[2]["items"], [])
        self.assertEqual(self.ok("rules/history?day=2026-02-28&archived=true")["items"][0]["rule_id"], feb["rule_id"])
        self.assertEqual(len(self.ok("rules/history")["items"]), 5)
        graph = self.ok("rules/graph")
        self.assertFalse(any(n["id"] == "monitor:" + str(feb["rule_id"]) for n in graph["nodes"]))

    def test_repeal_requires_owner_distinct_evidence_explicit_approval_and_unchanged_impact(self):
        target = self.enable("2026-02-28")
        notice, = self.notices(target)
        self.assertEqual(notice["page"], 1)
        self.assertIn("утратившим силу", notice["text"])
        self.assertIsNone(corpus.citation(self.root, notice["id"]))
        req = dict(rule_id=target["rule_id"], effective_on="2026-02-28", notice=notice["id"])
        url = "rules/repeal/preview"
        self.assertEqual(self.call(url, req, self.other)[0], 404)
        for diff in (dict(notice=self.a), dict(notice=self.d), dict(notice="e" * 64),
                     dict(effective_on="2026-02-29"), dict(effective_on="20260228"), dict(effective_on="")):
            self.assertIn(self.call(url, dict(req, **diff), self.owner)[0], (400, 409, 422))
        draft = self.ok(url, req)
        path = "rules/repeal/confirm"
        body = dict(token=draft["token"], confirmed=True)
        self.assertEqual(self.call(path, body, self.other)[0], 404)
        self.assertIn(self.call(path, dict(body, confirmed=False), self.owner)[0], (400, 409))
        self.assertIn(self.call(path, dict(body, confirmed="true"), self.owner)[0], (400, 422))
        self.assertIn(self.call(path, dict(body, effective_on="2025-01-01"), self.owner)[0], (400, 422))
        self.enable("2026-03-31")
        self.assertEqual(self.call(path, body, self.owner)[0], 409)
        self.assertTrue(all(x["status"] == "breach" for x in self.ok("rules")))
        draft = self.ok(url, req)
        corpus.build(self.root, self.sources[:2])
        self.assertEqual(self.call(path, dict(body, token=draft["token"]), self.owner)[0], 409)
        self.assertEqual(len(self.ok("monitor/incidents")), 2)
        corpus.build(self.root, self.sources)
        final = self.ok(url, req)
        self.approve(final)
        self.assertIn(self.call(path, dict(body, token=final["token"]), self.owner)[0], (404, 409))
        self.assertEqual(self.ok("rules"), [])
        self.assertEqual(len(self.ok("monitor/incidents")), 4)

    def test_future_repeal_blocks_old_drafts_without_disabling_a_valid_prior_slice(self):
        jan = self.enable("2026-01-31")
        new = self.new("2026-03-31")
        draft = self.ok("rules/preview", new)
        plan = self.plan(jan)
        self.assertEqual(plan["affected"], [])
        self.approve(plan)
        self.assertEqual(self.ok("rules")[0]["rule_id"], jan["rule_id"])
        confirm = dict(token=draft["token"], boundary_ok=True, interval_seconds=60, confirmed=True)
        self.assertEqual(self.call("rules/confirm", confirm, self.owner)[0], 409)
        self.assertEqual(self.call("rules/preview", dict(new, valid_from="2026-03-01"), self.owner)[0], 409)
        self.assertEqual(self.enable("2026-03-31", candidate=self.b)["status"], "breach")

    def test_result_arriving_during_repeal_cannot_reopen_or_overwrite_a_check(self):
        target = self.enable("2026-02-28")
        plan = self.plan(target)
        with self.server.state.transaction() as db:
            db.row_factory = sqlite3.Row
            db.execute("UPDATE custom_rules SET confirmed_input=NULL WHERE token=?", (target["token"],))
            row = db.execute("""SELECT r.*, c.user_id, c.profile FROM custom_rules r
                                JOIN connections c ON c.id=r.connection_id""").fetchone()

        def reading(*_):
            self.approve(plan)
            return {"status": "pass", "detail": "late"}
        with patch("dataguard.rule_worker.custom_rules.evaluate", side_effect=reading) as fn:
            self.server.rule_worker.check([row], json.loads(row["profile"]))
            fn.assert_called_once()
        self.assertEqual(self.ok("rules"), [])
        self.assertEqual([r["status"] for r in self.ok("rules/history")["items"]], ["breach"])
        self.assertEqual([e["status"] for e in self.ok("monitor/incidents")], ["opened", "withdrawn"])

    def test_amendment_needs_a_current_source_and_cannot_drop_the_authority(self):
        day = "2026-03-31"
        target = self.enable(day)
        for ref in (None, self.d):
            draft = self.new(day, replaces=target["rule_id"], candidate=ref)
            self.assertIn(self.call("rules/preview", draft, self.owner)[0], (400,409))
        self.assertEqual(len(self.ok("rules/history")["items"]), 1)

    def test_cancel_stale_confirmation_expires_and_does_not_close_a_reopened_incident(self):
        import time
        target = self.enable("2026-03-31")
        draft = self.plan(target)
        body = {"token": draft["token"], "confirmed": True}
        path = "rules/repeal/confirm"
        with patch("dataguard.rule_repeal.time.time", return_value=time.time()+700):
            self.assertEqual(self.call(path,body,self.owner)[0],409)
        fresh = self.plan(target)
        with self.server.state.transaction() as db:
            db.execute("UPDATE custom_rules SET issues='[]' WHERE token=?", (target["token"],))
            db.execute("UPDATE custom_rules SET confirmed_input=NULL,next_at=0 WHERE token=?", (target["token"],))
        self.server.rule_worker.check_due()
        # Same number and code as before, but an entirely different opening.
        self.assertEqual(len(self.ok("monitor/incidents")), 2)
        self.assertEqual(self.call(path,dict(body,token=fresh["token"]),self.owner)[0],409)
        self.assertEqual(len(self.ok("rules")), 1)

    def test_archive_survives_more_than_one_page_without_result_misattribution(self):
        first = self.enable("2026-01-31")
        middle = self.enable("2026-02-28")
        self.enable("2026-03-31")
        self.approve(self.plan(middle))
        with self.server.state.transaction() as db:
            db.executemany("INSERT INTO rule_results(edition,checked_at,status) SELECT id,?,? FROM rule_editions WHERE rule_id=?",
                           [(f"2026-12-30T12:00:00.{i:06}+00:00","pass", first["rule_id"]) for i in range(209)])
        page = self.ok("rules/history")
        self.assertEqual(len(page["items"]), 200)
        page2 = self.ok("rules/history?cursor=" + page["next_cursor"])
        self.assertIsNone(page2["next_cursor"])
        self.assertEqual(len({r["result_id"] for r in page["items"]+page2["items"]}), 212)
        for bad in ("day=2026-04-31","cursor=bad","known_at=2026-04-03T11:00:00"):
            self.assertEqual(self.call("rules/history?"+bad,cookie=self.owner)[0], 400)
        self.assertEqual(len(self.ok("rules/history?archived=true")["items"]), 2)

    def test_prospective_repeal_is_visible_before_cutover_and_hidden_as_of_the_old_decision(self):
        jan = self.enable("2026-01-31")
        before = self.ok("rules/history")["items"][0]
        self.approve(self.plan(jan))
        current = self.ok("rules/history")["items"][0]
        self.assertEqual(current["repeal"]["effective_on"], "2026-02-28")
        self.assertEqual(current["repeal"]["notice"]["document"], "Тест отмены")
        self.assertIsNone(current["superseded_at"])
        self.assertIsNone(self.ok("rules/history?" + urlencode({"known_at":before["checked_at"]}))["items"][0]["repeal"])
        self.assertIsNone(before["repeal"])
        self.assertEqual(self.ok("rules")[0]["repealed_from"],"2026-02-28")

    def test_changing_only_key_spelling_cannot_silently_put_the_repealed_rule_back(self):
        day = "2026-03-31"
        target = self.enable(day)
        self.approve(self.plan(target))
        new = self.new(day,text="Значение «amount» >= 10.00")
        self.assertEqual(self.call("rules/preview",new,self.owner)[0],409)

    def test_approval_scope_change_and_last_minute_revocation_roll_back_every_write(self):
        target = self.enable("2026-02-28")
        preview = self.plan(target)
        path = "rules/repeal/confirm"
        body = dict(token=preview["token"], confirmed=True)
        lookup = self.server.state.user
        calls = []
        def check(token, **kwargs):
            calls.append(1)
            if len(calls) > 1:
                return None
            return lookup(token, **kwargs)
        with patch.object(self.server.state, "user", side_effect=check):
            self.assertIn(self.call(path, body, self.owner)[0], (401,403))
        self.assertGreaterEqual(len(calls), 2)
        self.assertEqual(len(self.ok("rules")),1)
        self.assertEqual(len(self.ok("monitor/incidents")),1)
        self.assertFalse(self.ok("rules/history?archived=true")["items"])
        self.approve(preview)


    def test_amendment_archives_a_paused_slice_without_unpausing_or_reusing_the_old_draft(self):
        feb = self.enable("2026-02-28")
        mar = self.enable("2026-03-31")
        self.ok("rules/pause", {"token": mar["token"]})
        old = self.ok("rules/preview", self.new("2026-03-15"))
        change = self.new("2026-02-28", valid_from="2026-02-28", valid_to="2026-04-01",
                          replaces=feb["rule_id"], candidate=self.b, text="Значение «amount» >= 8")
        draft = self.ok("rules/preview", change)
        self.assertEqual(draft["affected"], ["2026-02-28","2026-03-31"])
        self.assertEqual(draft["paused"],["2026-03-31"])
        confirm = dict(token=draft["token"],boundary_ok=True, interval_seconds=60, confirmed=True)
        result = self.ok("rules/confirm", confirm)
        self.assertEqual(result["queued"], ["2026-02-28"])
        self.assertEqual(result["paused"], ["2026-03-31"])
        self.assertEqual(self.call("rules/confirm",dict(confirm,token=old["token"]),self.owner)[0],409)
        self.assertEqual(self.call("rules/preview",self.new("2026-03-31"),self.owner)[0],409)
        self.ok("rules/preview",self.new("2026-01-31"))
        self.ok("rules/preview",self.new("2026-04-01"))
        self.server.rule_worker.check_due()
        items = {x["report_date"]:x for x in self.ok("rules")}
        self.assertEqual(items["2026-02-28"]["status"],"pass")
        self.assertEqual(items["2026-03-31"]["status"],"paused")
        self.assertEqual(items["2026-03-31"]["candidate"],self.b)
        self.ok("rules/resume", {"token": mar["token"]})
        self.server.rule_worker.check_due()
        edited,previous = self.ok("rules/history?day=2026-03-31")["items"]
        self.assertEqual((edited["threshold"],edited["status"]),("8","breach"))
        self.assertEqual((previous["threshold"],previous["archive_reason"]),("10","amended"))
        self.assertEqual(previous["successor_id"],edited["edition_id"])

    def test_in_flight_read_for_old_edition_is_rejected_even_with_matching_schedule_time(self):
        first = self.enable("2026-02-28")
        with self.server.state.transaction() as db:
            db.row_factory = sqlite3.Row
            row = db.execute("""SELECT r.*, c.user_id, c.profile FROM custom_rules r
                                JOIN connections c ON c.id=r.connection_id""").fetchone()
        self.enable("2026-02-28", replaces=first["rule_id"], candidate=self.b, text="Значение «amount» >= 9")
        with self.server.state.transaction() as db:
            db.execute("UPDATE custom_rules SET next_at=?", (row["next_at"],))
            self.assertFalse(self.server.rule_worker.current(db,row))

    def test_full_archive_is_owner_bound_and_keeps_each_version_after_another_change(self):
        first = self.enable("2026-02-28")
        self.enable("2026-02-28", replaces=first["rule_id"],candidate=self.b, text="Значение «amount» >= 9")
        self.enable("2026-02-28", replaces=first["rule_id"],candidate=self.b, text="Значение «amount» >= 7")
        current, middle, old = self.ok("rules/history")["items"]
        self.assertEqual((middle["successor_id"], old["successor_id"]),
                         (current["edition_id"], middle["edition_id"]))
        self.assertEqual([i["threshold"] for i in [current,middle,old]], ["7","9","10"])
        known = self.ok("rules/history?" + urlencode({"known_at":middle["checked_at"]}))["items"]
        self.assertEqual([i["threshold"] for i in known],["9","10"])
        self.assertIsNone(known[0]["successor_id"])
        self.assertIsNone(known[0]["notice"])
        self.assertEqual(known[1]["successor_id"],middle["edition_id"])
        self.assertEqual(self.call("rules/history?archived=true",cookie=self.other)[2]["items"],[])
        self.assertEqual(self.call("rules/notices",dict(rule_id=first["rule_id"]),self.other)[0],404)
        for text in ("amount", "slices.csv", first["token"]):
            self.assertNotIn(text, str(known))

    def test_known_at_does_not_forge_a_modern_reference_for_legacy_records(self):
        from dataguard import rule_timeline as history
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            db.executescript("""CREATE TABLE connections(id INTEGER PRIMARY KEY,user_id INTEGER);
                INSERT INTO connections VALUES(1,1);
                CREATE TABLE custom_rules(connection_id,table_name,spec);
                INSERT INTO custom_rules(connection_id,table_name) VALUES(1,'sheet');
            """ + history.DDL)
            db.execute("UPDATE custom_rules SET spec=?", (json.dumps({"kind":"value","evidence":{"id":self.b}}),))
            db.executemany("""INSERT INTO rule_editions(connection_id,rule_id,recorded_at,superseded_at,revision,candidate)
                VALUES(1,1,?,?,?,?)""", [("2026-01-01","2026-02-01","a",self.a),
                                          ("2026-02-01",None,"b",self.b)])
            history.migrate(db)
            history.migrate(db)
            current, earlier = history.history(db,1)["items"]
            self.assertEqual(earlier["candidate"], self.a)
            self.assertIsNone(earlier["evidence"])
            self.assertEqual(earlier["successor_id"], current["edition_id"])
            self.assertEqual(current["evidence"]["id"],self.b)


class NoticeSearchTests(unittest.TestCase):
    def test_withdrawing_deposits_in_basel_and_voiding_payment_orders_are_not_repeals(self):
        from dataguard.rule_repeal import notices
        pages = ["If deposits are withdrawn early, the calculation depends on the date.",
                 "Paragraph 31 is hereby withdrawn as of the reporting date.",
                 "Paragraph 32 is not repealed.", "Section 18 is hereby repealed."]
        rus = ["Отменить платёжное поручение при ошибке в расчёте.",
               "Пункт не утрачивает силу при переносе даты.",
               "Подпункт 2.4 положения № 5 96-П признать утратившим силу.",
               "Признать утратившим силу пункт положения № 220- И.",
               "Пункт 4.1 настоящего Указания утратил силу.",
               "Абзац пятый пункта 2 исключить.",
               "Абзац пятый пункта 2 не исключать.",
               "Образец. Признать утратившим силу Приказ № 1.",
               "Проект указания. Абзац пятый пункта 2 исключить.",
               "Предлагается признать утратившим силу пункт 5.",
               "Признать утратившим силу пункт положения № 596-Пначало следующего пункта."]
        with TemporaryDirectory() as d, patch.object(corpus,"ROOT",Path(d)):
            corpus.build(Path(d), [
                ("basel","Test","e"*64,markdown("e"*64,pages)),
                ("cbr","Тест","a"*64,markdown("a"*64,rus)),
                ("cbr","Проверить","b"*64,markdown("b"*64,[rus[2]]),"","ocr")])
            self.assertEqual({i["page"] for i in notices("basel")}, {2,4})
            self.assertEqual({i["page"] for i in notices("cbr")}, {3,4,5,6,11})
            for q, expected in (("596-П",{3,11}), ("5 96-П",{3,11}), ("220-И",{4})):
                found = notices("cbr",query=q)
                self.assertEqual({i["page"] for i in found}, expected, q)
                for item in found:
                    self.assertEqual(notices("cbr",exact=item["id"]), [item])
                    self.assertEqual(item["digest"], "a"*64)
                    self.assertNotIn("candidate",item)
