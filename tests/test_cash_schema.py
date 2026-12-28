"""A pinned CBR annex only, no user schemas and no untrusted XML in responses."""
import base64
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_live_monitoring as live
from dataguard import cbr


def notice(code="0001"):
    return ('<NoticeRecDepCash xmlns="urn:cbr-ru:RecDepCash" MessageID="demo" CtrlCode="'+code+'" '
            'CtrlTime="2026-10-06T11:00:00"><Annotation>DEMO-MARKER</Annotation></NoticeRecDepCash>').encode()


def request():
    return (b'<RequestRecDepCash xmlns="urn:cbr-ru:RecDepCash" MessageID="demo" DocNo="1000" '
            b'DocDate="2026-10-06" DogNo="XXXXXXXXXXXXXXXXXXXX" NameClient="DEMO-MARKER" '
            b'OperationType="1" OperationDate="2026-10-07" Acc="YYYYYYYYYYYYYYYYYYYY" Sum="15000">'
            b'<Cash CashType="1" Nominal="5000" Sum="15000"/>'
            b'<CustomerData><CustomerName>TEST</CustomerName></CustomerData>'
            b'<CreatorInfo><Position>TEST</Position><FIO>TEST</FIO></CreatorInfo></RequestRecDepCash>')


class Validation(unittest.TestCase):
    def setUp(self):
        from dataguard import cash_schema as cs
        self.module=cs
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))

    def original(self):
        if not (cbr.ROOT/"index.sqlite3").is_file():
            self.skipTest("Optional official public CBR snapshot")
        files=next(cbr.ROOT.glob("files/12253-*.attachment"),None)
        if files is None:
            self.skipTest("No public CBR annex")
        return files.read_bytes()

    def prepare(self):
        entries=list(self.module.descriptions(self.original(),self.root))
        self.assertEqual(len(entries),2)
        return entries

    def test_only_exact_container_and_pinned_schema_members_may_be_loaded(self):
        cs=self.module
        with patch("subprocess.run",side_effect=AssertionError), self.assertRaises(ValueError):
            list(cs.descriptions(b"Rar!\x1a\x07arbitrary",self.root))
        for kind in ("RequestRecDepCash","NoticeRecDepCash"):
            path=self.root/"xsd"/(kind+".xsd")
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"<schema/>")
            with self.assertRaises(ValueError):
                cs.read_schema(kind,self.root)
        with self.assertRaises(ValueError):
            cs.read_schema("../unknown",self.root)

    def test_untrusted_markup_and_missing_models_fail_closed_without_network_or_logging(self):
        cs=self.module
        head=b'<NoticeRecDepCash xmlns="urn:cbr-ru:RecDepCash" '
        with patch("socket.socket.connect",side_effect=AssertionError),patch.object(cs,"read_schema",side_effect=AssertionError):
            for payload in [
                b"DEMO-MARKER",b"",b"x"*(cs.LIMIT+1),
                b'<!DOCTYPE test [<!ENTITY x "DEMO-MARKER">]>'+notice(),
                b'<?xml-stylesheet type="text/xsl" href="https://invalid.test"?>'+notice(),
                notice().replace(head,head+b'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:schemaLocation="urn:cbr-ru:RecDepCash https://invalid.test/x" '),
                notice().replace(b"DEMO-MARKER",b'<x:include xmlns:x="http://www.w3.org/2001/XInclude" href="file:///not-allowed"/>'),
                notice().replace(b"DEMO-MARKER",b"<a>"*32+b"</a>"*32),
                b"<AnotherMessage/>",
            ]:
                with self.subTest(length=len(payload)):
                    data=cs.validate(payload,self.root)
                    self.assertIn(data["status"],("invalid_xml","unsupported"))
                    self.assertNotIn("DEMO-MARKER",str(data))
        self.assertEqual(cs.validate(notice(),self.root)["status"],"unavailable")

    def test_real_request_and_notice_use_distinct_matching_schemas_and_have_no_derivative_rules(self):
        cs=self.module
        records=self.prepare()
        self.assertEqual({key for _,key,_ in records},set(cs.MEMBERS.values()))
        text=" ".join(" ".join(rows) for _,_,rows in records)
        for word in ("CtrlCode","CashSum","maxLength","OperationDate","OperationType","enumeration"):
            self.assertIn(word,text)
        with patch("socket.socket.connect",side_effect=AssertionError),patch("dataguard.translation.translate_many",side_effect=AssertionError):
            for raw,kind in ((request(),"RequestRecDepCash"),(notice(),"NoticeRecDepCash")):
                data=cs.validate(raw,self.root)
                self.assertEqual(data["status"],"format_match")
                self.assertEqual(data["schema"],kind)
                self.assertEqual(data["sha256"],cs.MEMBERS[kind])
                self.assertEqual(data["findings"],[])
                self.assertTrue(data["review_only"])
                self.assertNotIn("DEMO-MARKER",str(data))
            for bad in (request().replace(b'Acc="Y',b'Acc="'),request().replace(b'OperationType="1"',b'OperationType="3"'),
                        request().replace(b'Nominal="5000"',b'Nominal="-1"'),request().replace(b'15000',b'0'),
                        request().replace(b'15000',b'1000000000000000000'),request().replace(b'2026-10-07',b'2026-02-31'),
                        request().replace(b'<FIO>TEST</FIO>',b''),notice("9999"),notice("DEMO-MARKER"),
                        notice().replace(b"<Annotation>DEMO-MARKER</Annotation>",b"")):
                result=cs.validate(bad,self.root)
                self.assertEqual(result["status"],"format_error")
                self.assertTrue(result["findings"])
                self.assertNotIn("DEMO-MARKER",str(result))
                self.assertNotIn("XXXXXXXXXXXXXXXXXXXX",str(result))
        file=self.root/"xsd/NoticeRecDepCash.xsd"
        file.write_bytes(b"edited")
        self.assertEqual(cs.validate(notice(),self.root)["status"],"unavailable")

    def test_original_encoding_and_matching_format_do_not_certify_financial_logic(self):
        self.prepare()
        cs=self.module
        for encoding in ("windows-1251","utf-8"):
            raw=('<?xml version="1.0" encoding="'+encoding+'"?>'+notice().decode().replace("DEMO-MARKER","Тест")).encode(encoding)
            self.assertEqual(cs.validate(raw,self.root)["status"],"format_match")
        # A partial denomination list cannot create a new rule based on one example.
        partial=request().replace(b'15000', b'20000', 1)
        self.assertEqual(cs.validate(partial,self.root)["status"],"format_match")
        self.assertTrue(cs.validate(partial,self.root)["review_only"])
        for data in (b'<?xml version="1.0" encoding="unsupported"?>'+notice(),notice().decode().encode("utf-16")):
            self.assertEqual(cs.validate(data,self.root)["status"],"invalid_xml")

    def test_integer_equivalence_in_xsd_does_not_hide_loss_of_leading_zeroes(self):
        self.prepare()
        for code in ("0","1","00001","+1"," 0001 "):
            with self.subTest(code):
                res=self.module.validate(notice(code),self.root)
                self.assertEqual(res["status"],"format_review")
                self.assertEqual(res["findings"][0]["code"],"control_width")
                self.assertEqual(res["findings"][0]["page"],7)
                self.assertTrue(res["xsd_match"])
        for code in ("0000","0001","1001","5000"):
            self.assertEqual(self.module.validate(notice(code),self.root)["status"],"format_match")


class CashAPI(unittest.TestCase):
    setUp=live.LiveMonitoringTest.setUp
    call=live.LiveMonitoringTest.call
    signup=live.LiveMonitoringTest.signup

    def test_fastapi_does_not_retain_xml_or_use_it_for_models_and_rechecks_revoked_session(self):
        data={"data":base64.b64encode(notice()).decode()}
        url="rules/cash-xml"
        with patch("dataguard.cash_schema.validate",return_value={"status":"format_match"}) as checker, \
                patch("dataguard.agent_graph.external_selection",side_effect=AssertionError), \
                patch("dataguard.translation.translate_many",side_effect=AssertionError):
            self.assertEqual(self.call(url,data)[0],401)
            for bad in (dict(data,schema="external"),dict(data,url="https://invalid.test"),dict(data,owner=1),
                        dict(data,data="invalid!"),dict(data,data="")):
                self.assertEqual(self.call(url,bad,self.owner)[0],400)
            checker.assert_not_called()
            self.assertEqual(self.call(url,data,self.owner)[2]["status"],"format_match")
            checker.assert_called_once_with(notice())
            with patch.object(self.server.state,"user",side_effect=[(1,"owner"),None]):
                denied=self.call(url,data,self.owner)
                self.assertIn(denied[0],(401,403))
                self.assertNotIn("format_match",str(denied))
            checker.side_effect=ValueError("DEMO-MARKER")
            response=self.call(url,data,self.owner)
            self.assertEqual(response[0],503)
            self.assertNotIn("DEMO-MARKER",str(response))
            self.assertEqual(self.call("rules",cookie=self.owner)[2],[])
