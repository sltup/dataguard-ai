"""Simulate the publication at the HTTPS boundary, without any real credentials or client data."""
import base64
import io
import json
import os
import ssl
import subprocess
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import UUID

import test_one_c_demo as demo_tests

GUID = [str(UUID(int=i)) for i in range(1,8)]
IN, OUT = "Document_Поступление", "Document_Списание"
CONFIG = dict(url="https://erp.example.test/company/odata/standard.odata",
              username="reader",password="synthetic-only",incoming=IN,outgoing=OUT,
              organization=GUID[0], account=GUID[1], currency=GUID[2],
              fields={"organization":"Организация_Key","account":"Счет_Key","currency":"Валюта_Key",
                      "number":"НомерБанка","amount":"СуммаДокумента"})


def metadata():
    fields = {"Ref_Key":"Guid","DataVersion":"String","Date":"DateTime","Posted":"Boolean",
              "DeletionMark":"Boolean","Организация_Key":"Guid","Счет_Key":"Guid",
              "Валюта_Key":"Guid","НомерБанка":"String","СуммаДокумента":"Decimal"}
    parts = "".join(f'<Property Name="{k}" Type="Edm.{v}"/>' for k,v in fields.items())
    types = "".join(f'<EntityType Name="{name}">{parts}</EntityType>' for name in (IN,OUT))
    sets = "".join(f'<EntitySet Name="{name}" EntityType="StandardODATA.{name}"/>' for name in (IN,OUT))
    return (f'<Schema xmlns="http://schemas.microsoft.com/ado/2008/09/edm" Namespace="StandardODATA">'
            f'{types}<EntityContainer>{sets}</EntityContainer></Schema>').encode()


def movement(i):
    return dict(Ref_Key=GUID[3+i],DataVersion="v1",Date="2026-11-30T12:34:56",Posted=True,
                DeletionMark=False,Организация_Key=GUID[0],Счет_Key=GUID[1],Валюта_Key=GUID[2],
                НомерБанка=str(101+i),СуммаДокумента=["300000.00","120000.00","30000.00"][i])


class Response(io.BytesIO):
    status = 200
    def getheader(self, name, default=None):
        return default


class Publication:
    def __init__(self):
        self.calls = []
        self.rows = {IN:[movement(0)],OUT:[movement(1),movement(2)]}
        self.change = None
        self.xml = metadata()

    def connect(self, host, port=None, *, context, timeout):
        assert host == "erp.example.test" and port in (None,443)
        assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED and 0 < timeout <= 10
        return self

    def close(self):
        pass

    def request(self, method, url, body=None, headers=None):
        assert method == "GET" and body is None and url.startswith("/company/odata/standard.odata/")
        assert headers["Authorization"] == "Basic "+base64.b64encode(b"reader:synthetic-only").decode()
        self.calls.append((url,headers))

    def getresponse(self):
        parts = urlsplit(self.calls[-1][0])
        path = unquote(parts.path).split("/")
        params = parse_qs(parts.query)
        if path[-1] == "$metadata":
            return Response(self.xml)
        name = path[-2] if path[-1] == "$count" else path[-1]
        where = params["$filter"][0]
        for required in ("Date ge datetime'2026-11-30T00:00:00'", "Date lt datetime'2026-12-01T00:00:00'",
                         f"Организация_Key eq guid'{GUID[0]}'",f"Счет_Key eq guid'{GUID[1]}'","DeletionMark eq false"):
            assert required in where,where
        if path[-1] == "$count":
            return Response(str(len(self.rows[name])).encode())
        assert params["$format"] == ["json"] and params["$orderby"] == ["Ref_Key asc"]
        assert set(params["$select"][0].split(",")) == set(movement(0))
        start, size = int(params["$skip"][0]),int(params["$top"][0])
        data = {"value":self.rows[name][start:start+size]}
        if self.change:
            self.change(name,data)
        return Response(json.dumps(data).encode())


class ODataTest(unittest.TestCase):
    base = demo_tests.FileWorkspaceTest
    setUp = base.setUp
    call, signup, create, grant = base.call, base.signup, base.create, base.grant
    bundle, send, listing, account = base.bundle, base.send, base.listing, base.account

    def prepare(self, *, real_tls=False):
        self.create()
        self.config = Path(self.enterContext(TemporaryDirectory()))/"odata.json"
        self.configure()
        self.enterContext(patch.dict(os.environ,DATAGUARD_ONE_C_CONFIG=str(self.config)))
        self.remote = Publication()
        if not real_tls:
            self.enterContext(patch("dataguard.one_c_odata.HTTPSConnection",self.remote.connect))
        self.enterContext(patch("dataguard.one_c_odata.PAGE_SIZE",1))

    def configure(self,**changes):
        self.config.write_text(json.dumps({self.key:{**CONFIG,**changes}}))
        self.config.chmod(0o600)

    def direct(self,revision=0,clean=True):
        data = self.bundle(revision,clean)
        del data["one_c"]
        return dict(data,source="odata")

    def test_roundtrip_pagination_replay_and_masking(self):
        self.prepare()
        self.assertTrue(self.listing()["clients"][0]["odata_available"])
        self.assertEqual(self.grant("add"),200)
        status,result = self.send(self.direct(clean=False),self.other)
        self.assertEqual(status,200,result)
        self.assertEqual(result["report"]["break_at"],"one_c_dwh")
        self.assertEqual(result["report"]["one_c_source"],"odata")
        self.assertEqual(result["incident"]["status"],"opened")
        self.assertTrue(self.send(self.direct(1,False))[1]["repeated"])
        self.assertEqual(self.send(self.direct(1))[1]["incident"]["status"],"resolved")
        self.assertTrue(any("$skip=1" in unquote(url) for url,_ in self.remote.calls))
        self.assertNotIn(self.account,str(self.remote.calls))
        for marker in (CONFIG["password"],GUID[1],CONFIG["url"],self.account):
            self.assertNotIn(marker,json.dumps(result))
            with self.server.state.transaction() as db:
                self.assertNotIn(marker," ".join(db.iterdump()))

    def test_authorization_and_local_files_before_any_network(self):
        self.prepare()
        body = self.direct()
        self.assertEqual(self.send(body,self.other)[0],404)
        self.assertEqual(self.send(dict(body,revision=3))[0],409)
        for changes in ({"url":"https://other.invalid"},{"one_c":"AA=="},{"dwh":"AA=="},{"bank":"AA=="}):
            self.assertEqual(self.send(dict(body,**changes))[0],400)
        for url in ("http://erp.example.test/odata/standard.odata","https://secret@host.test/db",
                    "https://x.test/db?target=bad","https://x.test/../odata/standard.odata"):
            self.configure(url=url)
            self.assertNotEqual(self.send(body)[0],200)
        self.configure()
        self.config.chmod(0o644)
        self.assertNotEqual(self.send(body)[0],200)
        self.assertFalse(self.remote.calls)

    def test_untrusted_or_changed_publication_fails_closed(self):
        self.prepare()
        body = self.direct()
        for xml in (b"<broken",metadata().replace(b"DataVersion",b"Wrong"),b'<!DOCTYPE x [<!ENTITY z "bad">]><x>&z;</x>'):
            self.remote.xml = xml
            self.assertEqual(self.send(body)[0],502)
        self.remote.xml = metadata()
        for change in ({"Организация_Key":GUID[3]}, {"Счет_Key":GUID[2]}, {"Валюта_Key":GUID[0]},
                       {"Date":"2026-12-01T00:00:00"},{"Posted":"false"},{"DeletionMark":True},
                       {"СуммаДокумента":"100.001"},{"Ref_Key":GUID[4]}):
            self.remote.rows[OUT][1] = {**movement(2),**change}
            self.assertEqual(self.send(body)[0],502,change)
        self.remote.rows[OUT][1] = movement(2)
        for fn in (lambda _,d:d.update(value=[]),lambda _,d:d.update({"odata.nextLink":"https://unknown.test"})):
            self.remote.change = fn
            self.assertEqual(self.send(body)[0],502)
        reads = []
        def changing(name,data):
            if name == IN:
                reads.append(True)
                data["value"][0]["DataVersion"] = str(len(reads))
        self.remote.change = changing
        self.assertEqual(self.send(body)[0],502)
        self.assertIsNone(self.listing()["clients"][0]["report"])

    def test_error_redaction_and_revoke_while_reading(self):
        self.prepare()
        for status in (302,401,503):
            with patch.object(Response,"status",status):
                code,data = self.send(self.direct())
                self.assertEqual(code,502)
                self.assertNotIn(CONFIG["url"],str(data))
        with patch.object(self.remote,"getresponse",side_effect=TimeoutError("secret-in-error")):
            code,data = self.send(self.direct())
            self.assertEqual(code,502)
            self.assertNotIn("secret",str(data))
        self.grant("add")
        self.remote.calls.clear()
        def revoke(*args):
            self.remote.change = None
            self.grant("remove")
        self.remote.change = revoke
        self.assertEqual(self.send(self.direct(),self.other)[0],409)
        self.assertEqual(len(self.remote.calls),3)  # metadata, count, first page only
        self.assertIsNone(self.listing()["clients"][0]["report"])

    def test_direct_day_requires_no_files_and_never_opens_or_closes_a_reconciliation(self):
        self.prepare()
        endpoint = "one-c/odata/day"
        body = {"client_id": self.key, "day": "2026-11-30"}
        self.assertEqual(self.call(endpoint,body,self.other)[0],404)
        for extra in ({"day":"2026-02-29"}, {"day":"2026-12-01T00:00"}, {"url":"https://other.invalid"},
                      {"client_id":"x"}, {"bank":"data"}):
            self.assertEqual(self.call(endpoint,{**body,**extra},self.owner)[0],400)
        self.assertFalse(self.remote.calls)
        self.assertEqual(self.grant("add"),200)
        self.remote.rows[OUT][1]["Posted"] = False
        status,_,data = self.call(endpoint,body,self.other)
        self.assertEqual(status,200,data)
        self.assertEqual(data, {"day":"2026-11-30","currency":"RUB","posted":2,"pending":1,
                                "incoming":"300000.00","outgoing":"120000.00","net":"180000.00"})
        self.assertIsNone(self.listing()["clients"][0]["report"])
        self.assertFalse(self.listing()["clients"][0]["open_days"])
        with self.server.state.transaction() as db:
            dump = " ".join(db.iterdump())
        for marker in (CONFIG["password"],GUID[1],CONFIG["url"],self.account,"300000.00"):
            self.assertNotIn(marker,dump)
        self.remote.rows = {IN:[],OUT:[]}
        status,_,empty = self.call(endpoint,body,self.owner)
        self.assertEqual((status,empty["posted"],empty["pending"],empty["net"]),(200,0,0,"0.00"))

    def test_owner_selects_preapproved_publication_without_persisting_credentials(self):
        self.prepare()
        self.assertEqual(self.grant("add"),200)
        publication = {k:v for k,v in CONFIG.items() if k not in ("username","password")}
        publication["label"] = "Казначейство"
        backup = dict(publication, label="Резервная база",url="https://backup.example.test/company/odata/standard.odata")
        self.config.write_text(json.dumps({self.key:{"publications":[backup,publication]}}))
        client = self.listing()["clients"][0]
        self.assertTrue(client["odata_available"])
        self.assertEqual([i["label"] for i in client["publications"]], ["Резервная база","Казначейство"])
        self.assertNotIn(CONFIG["url"],str(client))
        member = self.call("one-c/clients", None, self.other)[2]["clients"][0]
        self.assertFalse(member["odata_available"])
        self.assertFalse(member.get("publications"))
        access = dict(publication=client["publications"][1]["id"],username=CONFIG["username"],password=CONFIG["password"])
        body = {"client_id": self.key, "access":access}
        endpoint = "one-c/odata/check"
        self.assertEqual(self.call(endpoint,body,self.other)[0],404)
        for override in ({"publication":"b"*64}, {"username":"bad:input"},{"url":CONFIG["url"]},{"password":"\na"}):
            code,_,data = self.call(endpoint,dict(body,access={**access,**override}),self.owner)
            self.assertIn(code,(400,409))
            self.assertNotIn(CONFIG["password"],str(data))
        self.assertFalse(self.remote.calls)
        self.assertEqual(self.call(endpoint,body,self.owner)[0],200)
        code,_,data = self.call("one-c/odata/day",dict(body,day="2026-11-30"),self.owner)
        self.assertEqual((code,data.get("net")),(200,"150000.00"))
        self.assertEqual(self.send(dict(self.direct(), access=access))[0],200)
        count = len(self.remote.calls)
        self.assertNotEqual(self.call(endpoint,{"client_id":self.key},self.owner)[0],200)
        publication["url"]=backup["url"]
        self.config.write_text(json.dumps({self.key:{"publications":[publication]}}))
        self.assertEqual(self.call(endpoint,body,self.owner)[0],409)
        self.assertEqual(len(self.remote.calls),count)
        with self.server.state.transaction() as db:
            dump = " ".join(db.iterdump())
        for marker in (CONFIG["password"], CONFIG["url"], access["publication"]):
            self.assertNotIn(marker,dump)

    def test_metadata_probe_is_authorized_and_reads_no_movements(self):
        self.prepare()
        endpoint = "one-c/odata/check"
        body = {"client_id": self.key}
        self.assertEqual(self.call(endpoint,body,self.other)[0],404)
        self.assertEqual(self.call(endpoint,{**body,"url":CONFIG["url"]},self.owner)[0],400)
        self.assertFalse(self.remote.calls)
        status,_,result = self.call(endpoint,body,self.owner)
        self.assertEqual((status,result),(200,{"status":"schema_ready"}))
        self.assertEqual(len(self.remote.calls),1)
        self.assertTrue(self.remote.calls[0][0].endswith("$metadata"))
        self.assertIsNone(self.listing()["clients"][0]["report"])

    def test_https_with_ephemeral_certificate_and_no_tls_secret_logging(self):
        self.prepare(real_tls=True)
        cert, key = (self.config.parent / name for name in ("cert.pem","test.key"))
        subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1",
                        "-subj","/CN=localhost","-addext","subjectAltName=IP:127.0.0.1",
                        "-keyout",str(key),"-out",str(cert)],capture_output=True,check=True)
        remote = self.remote

        class Fixture(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass

            def do_GET(self):
                assert not self.headers.get("Cookie") and not self.headers.get("Content-Length")
                remote.request("GET",self.path,headers=self.headers)
                data = remote.getresponse().read()
                self.send_response(200)
                self.send_header("Content-Length",str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        server = self.enterContext(HTTPServer(("127.0.0.1",0),Fixture))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert,key)
        server.socket = context.wrap_socket(server.socket,server_side=True)
        worker = threading.Thread(target=server.serve_forever,daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        self.configure(url=f"https://127.0.0.1:{server.server_port}/company/odata/standard.odata")
        self.assertEqual(self.send(self.direct())[0],502)
        self.assertFalse(remote.calls)
        log = self.config.parent/"keylog"
        with patch.dict(os.environ, SSL_CERT_FILE=str(cert),SSLKEYLOGFILE=str(log)):
            status,result = self.send(self.direct())
            self.assertEqual(status,200,result)
            self.assertEqual(result["report"]["status"],"matched")
        self.assertFalse(log.exists())
        self.assertEqual(len(remote.calls),11)

    def test_unposted_is_classified_and_empty_ledger_is_not_a_pass(self):
        self.prepare()
        self.remote.rows[OUT][0]["Posted"] = False
        result = self.send(self.direct())[1]
        self.assertEqual(result["report"]["differences"][0]["kind"],"unposted")
        self.remote.rows = {IN:[],OUT:[]}
        result = self.send(self.direct(1))[1]
        self.assertEqual(result["report"]["status"],"mismatch")
        self.assertEqual(result["report"]["sources"]["one_c"]["count"],0)
