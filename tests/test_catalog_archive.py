"""An updated build must retain each public definition, even when a check disappears."""
import copy
import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import quote

import test_live_monitoring as live
from dataguard import rule_graph

KEY = "cbr:basic:Н1.0"
URL = "support/atlas/archive"


def versions():
    original = rule_graph.graph()
    revised = copy.deepcopy(original)
    nodes = {n["id"]: n for n in revised["nodes"]}
    entry = nodes[KEY]
    entry["clause"] = "Тестовая редакция пункта"
    entry["revision"] = rule_graph.fingerprint(dict(
        {k:v for k,v in entry.items() if k not in ("revision","id")},
        property=nodes["property:" + entry["property_id"]]))
    absent = {"nodes":[n for n in revised["nodes"] if n["id"] != KEY],
              "edges":[e for e in revised["edges"] if KEY not in (e["from"],e["to"])]}
    return original, revised, absent


class CatalogArchive(unittest.TestCase):
    def test_graph_export_preserves_original_edges_amendment_absence_and_return(self):
        graphs = versions()
        with TemporaryDirectory() as d:
            root = Path(d)
            for i in [0,0,1,1,2,2,0]:
                with patch.object(rule_graph, "graph", return_value=graphs[i]):
                    rule_graph.export(root)
            with closing(sqlite3.connect(root / "graph.sqlite3")) as db:
                rows = db.execute("""SELECT revision, archived_at, reason, successor, definition, links
                    FROM catalog_versions WHERE rule_key=? ORDER BY id""", (KEY,)).fetchall()
                self.assertEqual(len(rows),3)
                original, changed, restored = rows
                self.assertEqual(original[0], restored[0])
                self.assertNotEqual(original[0], changed[0])
                self.assertEqual(original[2:4], ("revised", changed[0]))
                self.assertEqual(changed[2:4], ("absent", None))
                self.assertEqual(restored[1:4], (None,None,None))
                self.assertEqual(json.loads(original[4]), rule_graph.catalog()[KEY])
                self.assertIn({"from":KEY,"type":"checked_by","to":"check:threshold"}, json.loads(original[5]))
                self.assertEqual(db.execute("SELECT count(*) FROM catalog_versions WHERE archived_at IS NULL").fetchone()[0],
                                 len(rule_graph.catalog()))
                self.assertEqual(db.execute("SELECT count(*) FROM catalog_versions").fetchone()[0],
                                 len(rule_graph.catalog())+2)
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_import_the_legacy_graph_before_replacing_it_and_never_erase_a_broken_snapshot(self):
        original, revised, _ = versions()
        with TemporaryDirectory() as d:
            root = Path(d)
            path = root / "graph.sqlite3"
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript("""CREATE TABLE nodes(id PRIMARY KEY,kind TEXT,payload TEXT NOT NULL);
                    CREATE TABLE edges(origin TEXT,relation TEXT,target TEXT,PRIMARY KEY(origin,relation,target));""")
                db.executemany("INSERT INTO nodes VALUES(?,?,?)",
                               [(n["id"],n["kind"],json.dumps(n)) for n in original["nodes"]])
                db.executemany("INSERT INTO edges VALUES(:from,:type,:to)",original["edges"])
            with patch.object(rule_graph,"graph",return_value=revised):
                rule_graph.export(root)
            with closing(sqlite3.connect(path)) as db:
                result, = db.execute("SELECT recorded_at, reason, revision FROM catalog_versions WHERE archived_at IS NOT NULL")
                self.assertEqual(result, (None, "revised", rule_graph.catalog()[KEY]["revision"]))
            before = path.read_bytes()
            # Slicing a graph to zero checks must not mark every rule as retired.
            empty = {"nodes":[],"edges":[]}
            corrupt = copy.deepcopy(original)
            next(n for n in corrupt["nodes"] if n["id"] == KEY)["title"] = "unexpected"
            for bad in [empty, corrupt]:
                with patch.object(rule_graph,"graph",return_value=bad), self.assertRaises(ValueError):
                    rule_graph.export(root)
                self.assertEqual(path.read_bytes(), before)

    def test_no_private_graph_or_customer_records_are_imported_into_a_portable_catalog(self):
        original, _, _ = versions()
        original["nodes"].append(dict(id="monitor:7",kind="monitor",candidate="PRIVATE"))
        with TemporaryDirectory() as d, patch.object(rule_graph,"graph",return_value=original):
            with self.assertRaises(ValueError):
                rule_graph.export(Path(d))
            self.assertFalse((Path(d)/"graph.sqlite3").exists())


    def test_filtered_support_view_cannot_retire_other_rules_and_corrupt_legacy_copy_is_preserved(self):
        from dataguard import catalog_archive
        original = rule_graph.graph()
        with closing(sqlite3.connect(":memory:")) as db:
            catalog_archive.record(db, original)
            total = db.execute("SELECT COUNT(*) FROM catalog_versions").fetchone()[0]
            self.assertEqual(total,len(rule_graph.catalog()))
            for i in range(2):
                catalog_archive.record(db, original)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM catalog_versions").fetchone()[0],total)
            self.assertEqual(catalog_archive.history(db,day="2025-03-31")["items"],[])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM catalog_versions WHERE archived_at IS NULL").fetchone()[0],total)
        with TemporaryDirectory() as d:
            root = Path(d)
            rule_graph.export(root)
            path = root / "graph.sqlite3"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE catalog_versions SET definition='{}' WHERE rule_key=?", (KEY,))
            original = path.read_bytes()
            with self.assertRaises(ValueError):
                rule_graph.export(root)
            self.assertEqual(original,path.read_bytes())

    def test_catalog_paging_and_distinct_paths_survive_multiple_builds(self):
        from dataguard import catalog_archive
        original = rule_graph.graph()
        other = copy.deepcopy(original)
        nodes = {n["id"]:n for n in other["nodes"]}
        updated = 0
        for n in nodes.values():
            if "revision" not in n:
                continue
            n["review"] += " Тестовая поправка."
            n["revision"] = rule_graph.fingerprint(dict(
                {k:v for k,v in n.items() if k not in ("revision","id")},
                property=nodes["property:"+n["property_id"]]))
            updated += 1
        with closing(sqlite3.connect(":memory:")) as db:
            catalog_archive.record(db, original)
            catalog_archive.record(db, other)
            result = catalog_archive.history(db)
            seen = set()
            while result["items"]:
                for item in result["items"]:
                    self.assertNotIn(item["key"],seen)
                    self.assertEqual(item["successor"],nodes[item["key"]]["revision"])
                    seen.add(item["key"])
                if not result["before"]:
                    break
                self.assertEqual(len(result["items"]),50)
                result = catalog_archive.history(db,before=result["before"])
            self.assertEqual(len(seen),updated)
            with self.assertRaises(ValueError):
                catalog_archive.history(db,before=2**65)
            with self.assertRaises(ValueError):
                catalog_archive.history(db,key="x"*281)


class AtlasArchiveApi(unittest.TestCase):
    setUp = live.LiveMonitoringTest.setUp
    call = live.LiveMonitoringTest.call
    signup = live.LiveMonitoringTest.signup

    def test_read_only_staff_history_without_cross_tenant_values_or_execution_of_retired_checks(self):
        status, _, _ = self.call(URL, cookie=self.owner)
        self.assertEqual(status,403)
        from dataguard import catalog_archive
        self.server.state.import_excel(1, "private-owner.csv", b"confidential_field;name\n1;private-test\n")
        _, revised, absent = versions()
        with self.server.state.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO support_staff VALUES(2)")
            catalog_archive.record(db, revised)
            catalog_archive.record(db, absent)
        url = URL + "?key=" + quote(KEY)
        status, headers, body = self.call(url,cookie=self.other)
        self.assertEqual(status,200)
        self.assertEqual({k.lower():v for k,v in headers.items()}["cache-control"],"no-store")
        self.assertEqual([x["reason"] for x in body["items"]], ["absent","revised"])
        self.assertEqual(body["items"][0]["clause"],"Тестовая редакция пункта")
        self.assertEqual(body["items"][0]["key"], KEY)
        self.assertEqual(body["items"][1]["successor"],body["items"][0]["revision"])
        self.assertTrue(all(x["archived_at"] and x["fields"] and x["checks"] for x in body["items"]))
        self.assertEqual(self.call(url+"&day=2099-01-01",cookie=self.other)[2]["items"],[])
        self.assertEqual(self.call(URL+"?day=2026-02-29",cookie=self.other)[0],400)
        for word in ("confidential_field","private-test","private-owner","connection_id","raw","custom_rules"):
            self.assertNotIn(word,json.dumps(body))
        stale = body["items"][0]["revision"]
        self.assertEqual(self.call("support/atlas/probe", dict(key=KEY,revision=stale,number="1"), self.other)[0],409)
        # Revoke the role after lookup and before the response is released.
        read = catalog_archive.history
        def revoke(*args, **kwargs):
            result = read(*args, **kwargs)
            with self.server.state.transaction() as db:
                db.execute("DELETE FROM support_staff")
            return result
        with patch.object(catalog_archive, "history", side_effect=revoke):
            status, _, reply = self.call(url, cookie=self.other)
        self.assertEqual(status,403)
        self.assertNotIn("Тестовая редакция", str(reply))
