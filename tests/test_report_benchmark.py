"""A tiny public-like parquet. No actual firms, locations or personal data."""
from contextlib import closing
import csv
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import duckdb


def partition(db, root, year, rows, extra=""):
    db.execute("""CREATE OR REPLACE TABLE example(inn VARCHAR, filed DOUBLE, imputed DOUBLE,
        simplified DOUBLE, totals_adjustment DOUBLE, articulated DOUBLE, line_1250 DOUBLE,
        line_4500 DOUBLE, line_4450 DOUBLE, line_411x DOUBLE, line_1300 DOUBLE,
        line_3300 DOUBLE, line_2400 DOUBLE, line_3311 DOUBLE, line_3321 DOUBLE)""")
    db.executemany("INSERT INTO example VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",rows)
    file=root/f"{year}.parquet"
    db.execute(f"COPY (SELECT * {extra} FROM example) TO ? (FORMAT parquet)",[str(file)])
    return file


def rows():
    return [
        ("hidden-A",1,0,0,0,1,1280,1280,480,0,2700,2700,-110,-110,None),
        ("hidden-B",1,0,0,0,1,0,0,0,None,0,0,0,0,None),
        ("hidden-C",1,0,0,1,0,1550,1549,None,-8,1140,1140,10,10,None),
        ("hidden-D",1,0,1,0,1,1270,12,120,None,None,None,None,None,None),
        ("hidden-E",0,1,0,1,0,2,900,None,None,687,680,72,72,None),
        ("hidden-F",0,0,None,None,None,None,None,None,None,None,None,None,None,None),
        ("hidden-G",1,0,0,None,0,800,None,12,None,160,None,11,None,None),
    ]


class Coverage(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.db=duckdb.connect(config={"threads":1})
        self.addCleanup(self.db.close)
        self.path=partition(self.db,self.root,2025,rows())

    def test_export_is_complete_machine_readable_and_does_not_invent_zeroes_for_metadata(self):
        from dataguard.report_benchmark import generate,export
        with patch("dataguard.rfsd_download.verified",return_value=self.path):
            report=generate([2024,2025],self.root)
        grid=export(report,self.root)
        raw=grid.read_text("utf-8-sig")
        self.assertNotIn("hidden-",raw)
        self.assertNotIn("1280",raw)
        items=list(csv.DictReader(io.StringIO(raw),delimiter=";"))
        self.assertEqual(len(items),30)
        self.assertEqual({i["year"] for i in items},{"2024","2025"})
        for col in items:
            self.assertEqual(int(col["present"])+int(col["missing"]),5)
            self.assertEqual(col["filed"],"5")
            if col["field"]=="line_4500":
                self.assertEqual((col["present"],col["zero"],col["negative"]),("4","1","0"))
            if col["field"]=="inn":
                self.assertEqual((col["zero"],col["negative"]),("",""))
        bad=report["years"]["2025"]["columns"]
        bad["line_1250"]["missing"]+=1
        with self.assertRaises(ValueError):
            export(report,self.root)
        bad["line_1250"]["missing"]-=1
        bad["=BAD()"]=bad.pop("line_1250")
        with self.assertRaises(ValueError):
            export(report,self.root)
        self.assertEqual(grid.read_text("utf-8-sig"),raw)

    def test_denominators_are_disjoint_zero_and_absence_are_different(self):
        from dataguard.report_benchmark import profile
        result=profile(self.db,self.path,2025)
        self.assertEqual(result["population"],dict(total=7,filed=5,imputed=1,other=1,
            simplified=1,full=4,unknown_form=0,adjusted=1,unchanged=3,unknown_adjustment=1))
        cols=result["columns"]
        self.assertEqual(len(cols),15)
        self.assertEqual(cols["inn"]["present"],5)
        self.assertEqual(cols["line_4500"]["present"],4)
        self.assertEqual(cols["line_4500"]["zero"],1)
        self.assertEqual(cols["line_4500"]["missing"],1)
        self.assertEqual(cols["line_2400"]["negative"],1)
        self.assertEqual(cols["line_411x"]["negative"],1)
        self.assertEqual(cols["line_3321"]["present"],0)
        self.assertEqual(cols["line_3321"]["missing"],5)
        self.assertNotIn("hidden-",json.dumps(result))
        self.assertNotIn("1280",json.dumps(result))

    def test_all_years_use_their_own_schema_even_when_column_values_are_all_null(self):
        from dataguard.report_benchmark import profile
        path=partition(self.db,self.root,2011,rows()[-2:-1],", NULL::DOUBLE AS line_9999")
        result=profile(self.db,path,2011)
        self.assertEqual(result["population"]["filed"],0)
        self.assertEqual(len(result["columns"]),16)
        self.assertEqual(result["columns"]["line_9999"]["present"],0)
        self.assertEqual(result["columns"]["line_9999"]["missing"],0)

    def test_duplicate_keys_ambiguous_provenance_and_unsafe_columns_block_publication(self):
        from dataguard.report_benchmark import profile
        for items,extra in [(rows()+rows()[:1],""),
                             ([(None,*rows()[0][1:])],""),
                             ([("test",1,1,*rows()[0][3:])],""),
                             ([("test",1,0,3,*rows()[0][4:])],""),
                             (rows(),', 1 AS "line_2100; SELECT 1"')]:
            with self.subTest(extra=extra):
                path=partition(self.db,self.root,2012,items,extra)
                with self.assertRaises(ValueError):
                    profile(self.db,path,2012)

    def test_two_registrations_with_shared_tax_code_are_distinct_entities(self):
        from dataguard.report_benchmark import profile
        path=partition(self.db,self.root,2024,rows()+rows()[:1],
                       ", row_number() over ()::varchar AS ogrn")
        self.assertEqual(profile(self.db,path,2024)["population"]["filed"],6)

    def test_only_verified_local_partitions_are_processed_and_failed_checks_keep_the_last_report(self):
        from dataguard.report_benchmark import generate
        with patch("dataguard.rfsd_download.verified",return_value=self.path) as verified:
            result=generate([2025],self.root)
        verified.assert_called_once_with(2025,self.root)
        self.assertEqual(result["years"]["2025"]["population"]["total"],7)
        old=(self.root/"coverage.json").read_bytes()
        self.assertNotIn(b"hidden-",old)
        self.assertEqual(json.loads(old),result)
        with patch("dataguard.rfsd_download.verified",side_effect=[self.path,ValueError("broken")]):
            with self.assertRaises(ValueError):
                generate([2024,2025],self.root)
        self.assertEqual((self.root/"coverage.json").read_bytes(),old)
        for years in ([],[2025,2025],[2026],[True]):
            with self.assertRaises(ValueError):
                generate(years,self.root)
