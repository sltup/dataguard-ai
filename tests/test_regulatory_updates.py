"""Real SQLite, workspace and DuckDB. All outbound traffic goes to fixture documents."""
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import httpx

import test_live_monitoring as live
from dataguard import basel_edition, publications, regulatory_archive as archive, regulatory_approval as approvals
from dataguard import regulatory_policy as policy
from dataguard.control_examples import spreadsheet
from dataguard.source_markdown import markdown
from dataguard.workspace import State, create_server

CBR = """<div class="cross-result" data-doc-id="42"><span class="number col">№ 112-П</span>
<span class="date col">от 01.02.2020</span><div class="title">
<a href="/Crosscut/LawActs/File/42">О резервах</a></div></div>"""
PDF = "https://cbr.ru/Crosscut/LawActs/File/42"
DAY = "2027-01-31"
CONDITION = dict(title="Предел концентрации", field="Н6", op="≤", value="25", scope="universal",
                 unit="pct", valid_from="2027-01-01", valid_to="2028-01-01", review="Тестовый периметр банка")
SOURCE = dict(authority="cbr", document="112-П", clause="с. 1", digest="b"*64,
              version="c"*64, url=PDF + "#page=1")


def convert(raw):
    return markdown(hashlib.sha256(raw).hexdigest(), [raw[5:].decode()])


class Feed:
    def __init__(self):
        self.body = "Норматив Н6 должен составлять не более 25%. Например, норматив должен быть не менее 11%."
        self.home = CBR
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        url = str(request.url)
        if url == publications.HOMES["basel"]:
            links = "\n".join('<a href="' + item["url"].replace("https://www.bis.org", "") + '">x</a>'
                               for item in basel_edition.chapters().values())
            return httpx.Response(200, text=links)
        if "/standard/" in url:
            family, chapter, *_ = url.split("/standard/")[1].split("/")
            size = basel_edition.chapters()[family.upper()+chapter]["paragraphs"]
            return httpx.Response(200, text=fake_chapter(chapter, range(1,size+1)))
        if url == publications.HOMES["cbr"]:
            return httpx.Response(200, text=self.home)
        if url == PDF:
            return httpx.Response(200, content=b"%PDF-" + self.body.encode())
        if url == publications.HOMES["minfin"]:
            return httpx.Response(503)
        raise AssertionError(url)


def fake_chapter(chapter, numbers):
    paras = []
    for i in numbers:
        body = "CET1 must be at least 5%." if i == 1 else f"Explanatory information for paragraph {i}."
        paras.append(f'<div class="framework-paragraph" id="{chapter}.{i}"><div class="paragraph-body">'
                     + body + '</div></div>')
    return '<html><body><div class="chapters-content">' + "".join(paras) + '</div></body></html>'


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.state = State(Path(self.enterContext(tempfile.TemporaryDirectory())) / "state.db")
        self.feed = Feed()
        self.enterContext(patch.object(publications, "convert_public", convert))

    def refresh(self):
        return archive.refresh(self.state, "cbr", lambda u: publications.get(u, httpx.MockTransport(self.feed)))

    def test_change_at_same_url_and_partial_failure_preserve_history(self):
        self.assertEqual(self.refresh(), "ok")
        self.assertEqual(self.refresh(), "ok")
        with self.state.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM archive_reviews").fetchone()[0], 1)
            saved = db.execute("SELECT head FROM archive_links").fetchone()[0]
            self.assertEqual(db.execute("SELECT count(*) FROM archive_history").fetchone()[0], 1)
        self.feed.body = ""
        self.assertEqual(self.refresh(), "partial")
        self.feed.home = "no catalogue"
        self.assertEqual(self.refresh(), "unavailable")
        with self.state.transaction() as db:
            self.assertEqual(db.execute("SELECT head FROM archive_links").fetchone()[0], saved)
            self.assertEqual(db.execute("SELECT status FROM archive_reviews").fetchone()[0], "pending")
            self.assertTrue(db.execute("SELECT last_ok FROM archive_feeds").fetchone()[0])
        self.feed.home = CBR
        self.feed.body = "Норматив Н6 должен составлять не более 22,5%."
        self.assertEqual(self.refresh(), "ok")
        with self.state.transaction() as db:
            a, b = db.execute("SELECT status,suggestion FROM archive_reviews ORDER BY id")
            self.assertEqual([a[0], b[0]], ["superseded", "pending"])
            self.assertEqual(json.loads(b[1]), dict(field="Н6", op="≤", unit="pct", value="22.5"))
            self.assertEqual(db.execute("SELECT count(*) FROM archive_versions").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM archive_text WHERE version=?", (saved,)).fetchone()[0], 1)

    def test_basel_page_completeness_and_public_order(self):
        ref = "BCP02"
        row = dict(authority="basel",ref=ref,number=ref,url=basel_edition.locator(ref))
        order = list(range(1,22))
        order[9],order[10] = order[10],order[9]
        root = archive.folder(self.state)
        parse = lambda html: archive.read_publication(root,row,lambda _:html.encode())
        _,_,_,pages = parse(fake_chapter("02",order))
        self.assertEqual([p[1] for p in pages[:21]], [f"BCP02.{i}" for i in order])
        for html in (fake_chapter("02",order[:-1]),fake_chapter("02",order)[:-10],
                     fake_chapter("02",order+[21]),fake_chapter("02",order[1:])):
            with self.assertRaises(ValueError):
                parse(html)

    def test_basel_disclosure_rows_diff_individually_without_losing_official_anchor(self):
        ref = "DIS51"
        row = dict(authority="basel",ref=ref,number=ref,url=basel_edition.locator(ref))
        total = basel_edition.chapters()[ref]["paragraphs"]
        html = fake_chapter("51",range(1,total+1))
        table = ('<div class="framework-paragraph" id="TABLE.1"><div class="paragraph-body"><table>'
                 '<tr><td>A</td><td>Capital must be at least 8%.</td></tr>'
                 '<tr><td>B</td><td>Capital must be at least 9%.</td></tr></table></div></div>')
        html = html.replace("</div></body>",table+"</div></body>")
        root = archive.folder(self.state)
        load = lambda s:archive.read_publication(root,row,lambda _:s.encode())
        _,digest,_,before = load(html)
        original,changed,_,after = load(html.replace("9%","11%"))
        self.assertNotEqual(changed,digest)
        self.assertEqual(len(after),total+2)
        self.assertEqual(after[-2][1],"DIS51.TABLE.1")
        self.assertEqual(after[-1][1],"DIS51.TABLE.1 · фрагмент 2")
        self.assertEqual(after[-1][2],row["url"]+"#TABLE.1")
        legacy = [(d,c.partition(archive.FRAGMENT)[0],u,h,t) for d,c,u,h,t in before]
        self.assertEqual(list(archive.located_basel(legacy)),before)
        self.assertEqual(list(archive.located_basel(before)),before)
        known = {archive.fingerprint([d,c,t]) for d,c,_,_,t in before}
        updates = list(archive.compare("basel",after,known,before,set(),row["url"],original))
        self.assertEqual(len(updates),1)
        update = updates[0]
        self.assertEqual(update["change"],"modified")
        self.assertIn("9%",update["before"]["quote"])
        self.assertIn("11%",update["quote"])
        self.assertEqual(update["clause"],after[-1][1])
        bindings = ({"DIS51.TABLE.1":{"test"}},{},{"test":("basel","Title","DIS51.TABLE.1",None,row["url"])})
        with patch.object(approvals,"references",return_value=bindings):
            impact = approvals.affected(dict(source=update,suggestion={}),[])
            self.assertEqual(impact["rules"][0]["match"],"clause")
        with self.assertRaises(ValueError):
            list(archive.compare("basel",after+[after[0]],known,before,set(),row["url"],original))

    def test_minfin_zip_and_workbook_must_be_indexed_together(self):
        from test_minfin_archive import CARD,LINK,word,book,zip_bytes
        xlsx = LINK.replace(".zip",".xlsx")
        responses = {publications.HOMES["minfin"]:f'<a href="{CARD}">Формы отчётности</a>'.encode(),
                     CARD:f'<a href="{LINK}">1</a><a href="{xlsx}">2</a>'.encode(),
                     LINK:zip_bytes([("a.docx",word("Срок должен составлять не более 5 дней."))]),
                     xlsx:book()}
        refresh = lambda: archive.refresh(self.state,"minfin",lambda url:responses[url])
        self.assertEqual(refresh(),"ok")
        with self.state.transaction() as db:
            old = db.execute("SELECT head FROM archive_links").fetchone()[0]
            row, = db.execute("SELECT source, suggestion FROM archive_reviews").fetchall()
            self.assertEqual(json.loads(row[1]),dict(unit="days",op="≤",value="5"))
            self.assertEqual(json.loads(row[0])["url"],LINK)
            self.assertGreater(db.execute("SELECT count(*) FROM archive_text").fetchone()[0],1)
            objects = json.loads(db.execute("SELECT manifest FROM archive_versions").fetchone()[0])
            self.assertTrue(archive.verify_objects(archive.folder(self.state),objects))
            self.assertFalse(archive.verify_objects(archive.folder(self.state),[]))
        responses[LINK]=zip_bytes([("a.docx",word("Срок должен составлять не более 4 дней."))])
        responses[xlsx]=b"invalid"
        self.assertEqual(refresh(),"partial")
        with self.state.transaction() as db:
            self.assertEqual(db.execute("SELECT head FROM archive_links").fetchone()[0],old)
            self.assertEqual(db.execute("SELECT count(*) FROM archive_versions").fetchone()[0],1)

    def test_overlapping_creation_during_download_queues_one_more_check(self):
        with self.state.transaction() as db:
            archive.request(self.state, db)
            db.execute("UPDATE archive_queue SET state='running'")
            archive.request(self.state, db)
            archive.request(self.state, db)
            db.execute("UPDATE archive_queue SET state='complete' WHERE state='running'")
            self.assertEqual(db.execute("SELECT state FROM archive_queue").fetchall(),[("queued",)])

    def test_rollback_cannot_trigger_network_and_restart_resumes_committed_outbox(self):
        with self.assertRaises(RuntimeError), self.state.transaction() as db:
            archive.request(self.state, db)
            raise RuntimeError
        with self.state.transaction() as db:
            self.assertFalse(db.execute("SELECT * FROM archive_queue").fetchall())
            archive.request(self.state, db)
            archive.request(self.state, db)
            self.assertEqual(db.execute("SELECT count(*) FROM archive_queue").fetchone()[0], 1)
            db.execute("UPDATE archive_queue SET state='running'")
        with patch.dict(archive.BATCH, basel=1):
            stop = threading.Event()
            worker = archive.ArchiveWorker(self.state, stop, httpx.MockTransport(self.feed))
            try:
                wait_finished(self, self.state)
            finally:
                stop.set()
                self.state.archive_wake.set()
                worker.join()
            self.assertEqual(sum(str(r.url) == PDF for r in self.feed.requests), 1)

    def test_closed_decimal_contract_no_inferred_dates_or_scope(self):
        item = policy.policy(SOURCE, CONDITION)
        spec = policy.plan(item, DAY)
        self.assertTrue(policy.current(spec))
        spec["method"]["formulas"]["Условие"] = "Н6 > 40"
        self.assertFalse(policy.current(spec))
        for change in (dict(value="nan"), dict(value="1,2"), dict(op="!="), dict(unit="days", value="5.1"),
                       dict(valid_to="2027-01-01"), dict(field="unit"), dict(field="a; select"),
                       dict(scope="arbitrary value"), dict(valid_from="2027-02-30"), dict(secret="xxx")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                policy.policy(SOURCE, {**CONDITION, **change})
        self.assertEqual(archive.suggestion("For example, LCR must be at least 7%."), {})
        self.assertNotIn("value", archive.suggestion("LCR at least 10% or at most 50%"))
        for text in ("LCR must be at least 10% unless exempt.", "LCR should be at least 10%.",
                     "Н6 не более 25%, за исключением отдельных типов клиентов."):
            self.assertNotIn("value", archive.suggestion(text))
        self.assertEqual(archive.suggestion("CET1 must be at least 5%."), dict(field="CET1", op="≥", unit="pct", value="5"))


def wait_finished(test, state):
    end = time.monotonic() + 15
    while time.monotonic() < end:
        with state.transaction() as db:
            status = db.execute("SELECT state FROM archive_queue").fetchone()
            if status and status[0] in ("complete", "partial", "failed"):
                test.assertNotEqual(status[0], "failed")
                return
        time.sleep(.025)
    test.fail("Archive worker did not finish")


class UpdateApi(unittest.TestCase):
    signup = live.LiveMonitoringTest.signup
    call = live.LiveMonitoringTest.call
    schema_source = live.LiveMonitoringTest.schema_source
    schema_post = live.LiveMonitoringTest.schema_post

    def setUp(self):
        self.feed = Feed()
        self.enterContext(patch.dict(archive.BATCH, basel=1))
        self.enterContext(patch.object(publications, "convert_public", convert))
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "workspace.db"
        self.server = self.enterContext(create_server(0, path, archive_online=True,
                                                     archive_transport=httpx.MockTransport(self.feed)))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.state = self.server.state
        self.owner = self.signup("monitor_demo")
        self.other = self.signup("admin_user")
        approvals.role(path, "grant", 2)
        self.connection = self.schema_source()

    def schedule(self, name="raw"):
        body = dict(self.connection, table=name, monitor=True, interval_seconds=3600)
        code, _, data = self.call("profile", body, self.owner)
        self.assertEqual(code, 200, data)
        wait_finished(self, self.state)

    def get(self, url, cookie=None):
        code, _, data = self.call(url, cookie=cookie or self.other)
        self.assertEqual(code, 200, data)
        return data

    def submit(self, op, body, status=200, cookie=None):
        code, _, data = self.call("rules/approvals/" + op, body, cookie or self.other)
        self.assertEqual(code, status, data)
        return data

    def pending(self):
        return self.get("rules/approvals?authority=cbr")["items"][0]

    def prepared(self):
        item = self.pending()
        props = dict(id=item["id"], revision=item["revision"])
        data = self.submit("prepare", dict(props, condition=CONDITION))
        return dict(id=item["id"], revision=data["revision"], reviewed=True, decision="approve")

    def test_real_creation_background_ingest_admin_only_publish_and_owner_execution(self):
        self.assertEqual(self.get("rules/updates", self.owner)["state"], "idle")
        self.assertEqual(self.call("profile", dict(self.connection, table="raw"), self.owner)[0], 200)
        self.assertEqual(self.call("profile", dict(self.connection, table="raw", monitor=True,
                                                   interval_seconds=600), self.other)[0], 404)
        self.assertFalse(self.feed.requests)
        self.schedule()
        report = self.get("rules/updates")
        self.assertEqual(report["state"], "partial")
        self.assertEqual([r["state"] for r in report["feeds"]], ["ok", "ok", "unavailable"])
        requests = [str(r.url) for r in self.feed.requests]
        self.assertEqual([u for u in requests if u in publications.HOMES.values()],
                         [publications.HOMES[k] for k in archive.ORDER])
        self.assertTrue(all(not r.content and "authorization" not in r.headers and "cookie" not in r.headers
                            for r in self.feed.requests))
        self.assertFalse(any(m in str(requests) + str(self.get("rules/approvals"))
                             for m in ("private-name", "monitor_demo", "test.sqlite3")))
        self.schedule()
        self.assertEqual(requests, [str(r.url) for r in self.feed.requests])
        self.assertEqual(self.call("rules/approvals")[0], 401)
        self.assertEqual(self.call("rules/approvals", cookie=self.owner)[0], 403)
        self.assertFalse(self.get("rules/updates", self.owner)["admin"])
        item = self.pending()
        props = dict(id=item["id"], revision=item["revision"])
        found = self.call("rules/updates/search", dict(query="Норматив", authority="cbr"), self.owner)
        self.assertEqual(found[0], 200, found)
        self.assertEqual(found[2][0]["digest"], item["source"]["digest"])
        self.assertFalse([c for c in self.get("rules/regulatory", self.owner) if c["kind"] == "publication"])
        self.submit("prepare", dict(props, condition=CONDITION), 403, self.owner)
        self.submit("prepare", dict(props, condition=CONDITION, admin=True), 400)
        self.submit("decide", dict(props, reviewed=True, decision="approve"), 409)
        approval = self.prepared()
        self.submit("decide", approval, 403, self.owner)
        self.submit("decide", dict(approval, revision=props["revision"]), 409)
        self.submit("decide", dict(approval, reviewed=False), 400)
        self.submit("decide", dict(approval, actor=2), 400)
        approvals.role(self.state.path, "revoke", 2)
        self.submit("decide", approval, 403)
        approvals.role(self.state.path, "grant", 2)
        self.assertEqual(self.submit("decide", approval)["status"], "approved")
        self.submit("decide", approval, 409)
        new, = [c for c in self.get("rules/regulatory", self.owner) if c["kind"] == "publication"]
        self.assertIn("≤ 25", new["expression"])
        self.assertEqual(self.get("rules", self.owner), [])
        observed = dict(entity_id="org-secret", scope="universal", date=DAY, unit="pct", Н6="26.125")
        key = self.state.import_excel(1, "ratios.csv", spreadsheet([observed]))["id"]
        request = dict(id=key, table="ratios", key=new["key"], day=DAY)
        self.assertEqual(self.call("rules/regulatory", dict(request, value="28"), self.owner)[0], 400)
        self.assertEqual(self.call("rules/regulatory", dict(request, day="2028-01-01"), self.owner)[0], 409)
        code, _, check = self.call("rules/regulatory", request, self.owner)
        self.assertEqual(code, 200, check)
        self.assertEqual(check["result"]["status"], "breach", check)
        args = dict(token=check["token"], confirmed=True, boundary_ok=True, interval_seconds=3600)
        self.assertEqual(self.call("rules/confirm", args, self.other)[0], 404)
        self.assertEqual(self.call("rules/confirm", args, self.owner)[0], 200)
        wait_finished(self, self.state)
        self.assertEqual(sum(str(r.url) == PDF for r in self.feed.requests), 2)
        self.assertEqual(self.get("rules", self.other), [])
        self.assertEqual(self.get("rules/approvals?status=approved")["items"][0]["actions"][0]["admin_id"], 2)

    def test_schema_application_triggers_once_and_reject_does_not_publish(self):
        item = self.schema_post("catalog", self.connection)["items"][0]
        body = dict(self.connection, table=item["table"], ticket=item["ticket"])
        plan = self.schema_post("preview", body)
        self.assertFalse(self.feed.requests)
        self.schema_post("apply", dict(body, plan=plan["plan"], interval_seconds=3600, mode="basic"))
        wait_finished(self, self.state)
        draft = self.pending()
        decision = dict(id=draft["id"], revision=draft["revision"], reviewed=True, decision="reject")
        self.assertEqual(self.submit("decide", decision)["status"], "rejected")
        self.submit("decide", dict(decision, decision="approve"), 409)
        self.assertFalse(self.get("rules/approvals?authority=cbr")["items"])
        self.assertFalse([c for c in self.get("rules/regulatory") if c["kind"] == "publication"])

    def test_updated_content_and_corrupted_evidence_block_approval(self):
        self.schedule()
        first = self.prepared()
        self.feed.body = self.feed.body.replace("25", "27")
        self.schedule("credit")
        item = self.pending()
        self.assertEqual(item["source"]["change"], "modified")
        self.assertIn("25%", item["source"]["before"]["quote"])
        self.assertIn("27%", item["source"]["quote"])
        self.assertTrue(any(r["key"]=="cbr:universal:Н6" for r in item["affected"]["rules"]))
        self.submit("decide", first, 409)
        second = self.prepared()
        digest = self.pending()["source"]["digest"]
        (archive.folder(self.state)/"original"/digest[:2]/digest).write_bytes(b"corrupt")
        self.submit("decide", second, 409)
        self.assertFalse(self.get("rules/approvals?status=approved")["items"])

    def test_removed_requirement_routes_a_notice_and_never_implicitly_repeals(self):
        self.schedule()
        self.submit("decide", self.prepared())
        self.feed.body = "Порядок расчёта изменён. См. дополнительные материалы."
        self.schedule("credit")
        notice=self.pending()
        self.assertTrue(notice["source"]["advisory"])
        self.assertIn("25%",notice["source"]["before"]["quote"])
        self.assertEqual(notice["affected"]["rules"][0]["match"],"approved")
        ref=dict(id=notice["id"],revision=notice["revision"])
        self.submit("prepare",dict(ref,condition=CONDITION),409)
        self.submit("decide",dict(ref,decision="approve",reviewed=True),409)
        body=dict(ref,decision="acknowledge",reviewed=True)
        self.submit("decide",body,403,self.owner)
        self.assertEqual(self.submit("decide",body)["status"],"acknowledged")
        self.assertEqual(len(self.get("rules/approvals?status=acknowledged")["items"]),1)
        self.assertEqual(len([c for c in self.get("rules/regulatory") if c["kind"]=="publication"]),1)

    def test_archive_quote_tampering_blocks_publication(self):
        self.schedule()
        approval=self.prepared()
        with self.state.transaction() as db:
            db.execute("UPDATE archive_text SET body='Содержание изменилось' WHERE document LIKE '%112%'")
        self.submit("decide",approval,409)
        self.assertFalse(self.get("rules/approvals?status=approved")["items"])

    def test_unavailable_catalogue_blocks_publication_without_losing_draft(self):
        self.schedule()
        approval=self.prepared()
        self.feed.home="error page"
        self.schedule("credit")
        self.assertTrue(self.pending()["blocked"])
        self.submit("decide",approval,409)
        self.feed.home=CBR
        self.assertEqual(archive.refresh(self.state,"cbr",
                          lambda url:publications.get(url,httpx.MockTransport(self.feed))),"ok")
        self.assertFalse(self.pending()["blocked"])
        self.assertEqual(self.submit("decide",approval)["status"],"approved")

    def test_owner_has_to_confirm_a_new_admin_revision_without_losing_schedule(self):
        run_once=self.server.rule_worker.check_due
        self.enterContext(patch.object(self.server.rule_worker,"check_due"))

        def tick():
            with self.state.transaction() as db:
                db.execute("UPDATE custom_rules SET next_at=0 WHERE enabled=1")
            run_once()
            with self.state.transaction() as db:
                row,=db.execute("SELECT status,interval_seconds,spec FROM custom_rules WHERE enabled=1")
                return row[0],row[1],json.loads(row[2])["method"]["key"]

        self.schedule()
        self.submit("decide", self.prepared())
        first,=[r for r in self.get("rules/regulatory",self.owner) if r["kind"]=="publication"]
        row=dict(entity_id="test", date=DAY, scope="universal", unit="pct", Н6="26")
        key=self.state.import_excel(1,"ratios.csv",spreadsheet([row]))["id"]
        args=dict(id=key,table="ratios",day=DAY,key=first["key"])
        code,_,data=self.call("rules/regulatory",args,self.owner)
        self.assertEqual(code,200,data)
        approval=dict(token=data["token"],confirmed=True,boundary_ok=True,interval_seconds=600)
        self.assertEqual(self.call("rules/confirm",approval,self.owner)[0],200)
        wait_finished(self,self.state)
        self.assertEqual(tick(),("breach",600,first["key"]))

        self.feed.body=self.feed.body.replace("25","27")
        self.schedule("credit")
        p=self.pending()
        draft=self.submit("prepare",dict(id=p["id"],revision=p["revision"],condition=dict(CONDITION,value="27")))
        self.assertEqual(draft["draft"]["previous"]["key"],first["key"])
        self.assertEqual(tick(),("breach",600,first["key"]))
        self.submit("decide",dict(id=p["id"],revision=draft["revision"],reviewed=True,decision="approve"))
        self.assertEqual(tick(),("unknown",600,first["key"]))
        self.assertEqual(self.call("rules/regulatory",args,self.owner)[0],409)
        new,=[r for r in self.get("rules/regulatory",self.owner) if r["kind"]=="publication"]
        self.assertNotEqual(first["key"],new["key"])
        code,_,replacement=self.call("rules/regulatory",dict(args,key=new["key"]),self.owner)
        self.assertEqual(code,200,replacement)
        self.assertEqual(replacement["result"]["status"],"pass")
        self.assertEqual(replacement["replacement"]["method"]["key"],first["key"])
        request=dict(approval,token=replacement["token"],interval_seconds=3600)
        self.assertEqual(self.call("rules/confirm",request,self.owner)[0],409)
        code,_,response=self.call("rules/confirm",dict(request,replace_method=True),self.owner)
        self.assertEqual(code,200,response)
        self.assertEqual(tick(),("pass",600,new["key"]))
        with self.state.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM rule_editions").fetchone()[0],2)
