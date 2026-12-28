"""Run independent control samples through the graph and the actual CSV ingestion path."""
import csv
from collections import Counter, defaultdict
from decimal import Decimal
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import re
import unittest
from zipfile import ZipFile

from dataguard import finance_controls, regulations
from dataguard.excel_source import import_csv
from dataguard.rule_graph import catalog, run


class ControlExamples(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from dataguard.control_examples import scenarios
        cls.samples = list(scenarios())

    def test_every_configuration_and_every_nested_product_check_has_a_real_pair(self):
        from dataguard.casebook import explorer
        samples = self.samples
        self.assertEqual(len(samples), 222)
        self.assertEqual(len({s.number for s in samples}), len(samples))
        self.assertEqual({s.key for s in samples}, set(catalog()))
        self.assertEqual(sum(not s.number[-1].isalpha() for s in samples), 206)
        listing = explorer()["properties"]
        groups, payment_types = defaultdict(set), set()
        for s in samples:
            with self.subTest(s.number):
                spec = catalog()[s.key]
                self.assertRegex(s.number, r"^\d{2}\.\d{2}[bc]?$")
                self.assertEqual(s.number[:2], listing[spec["property_id"]]["number"])
                self.assertGreater(len(s.story), 45)
                self.assertGreater(len(s.reason), 28)
                self.assertTrue(s.unit)
                self.assertEqual(set(s.labels), set(s.normal))
                self.assertTrue(all(v and v != k for k,v in s.labels.items()))
                self.assertEqual(s.normal.keys(), s.changed.keys())
                self.assertEqual([k for k in s.normal if s.normal[k]!=s.changed[k]], [s.column])
                self.assertIn(s.expected, {"outside","review"})
                self.assertTrue(all(isinstance(x,str) and x.strip() for x in s.normal.values()))
                if spec["kind"] == "mpl":
                    groups[s.key].add(s.column)
                    self.assertGreater(int(s.normal["total"]), 1_000_000)
                    self.assertGreater(int(s.after) - int(s.normal[s.column]), 1_000)
                    self.assertLessEqual(int(s.changed["part2"]),int(s.changed["part1"]))
                if spec["kind"] == "payment":
                    payment_types.add(s.normal["kind"])
                    self.assertEqual(s.expected, "review")
                if spec["kind"] == "threshold":
                    self.assertEqual(s.normal["unit"], "pct")
                    self.assertEqual(len([r for r in regulations.RULES[spec["scope"]] if r.code in s.normal]),
                                     len(regulations.RULES[spec["scope"]]))
                if spec["kind"] == "formula":
                    self.assertTrue({"version","unit","currency","date","entity_id"} <= s.normal.keys())
                    self.assertTrue(set("r"+k for k in spec["fields"]) <= s.normal.keys())
        self.assertEqual(payment_types, {"payment", "demand", "collection"})
        self.assertEqual(len(groups), 12)
        for key, columns in groups.items():
            term = key in ("cbr:mpl_universal:card","cbr:mpl_universal:cash")
            self.assertEqual(columns, {"part1","part2"} | ({"long_part"} if term else set()))

    def test_every_full_report_matches_graph_and_the_semantic_column(self):
        for s in self.samples:
            with self.subTest(s.number):
                spec = catalog()[s.key]
                binding = {k:"r"+k for k in spec["fields"]} if spec["kind"] == "formula" else None
                for expected, row in (("within", s.normal),(s.expected,s.changed)):
                    result = run(s.key,s.day,"table",[row],binding,organization=s.organization)
                    self.assertEqual(result["status"], expected)
                    if spec["kind"]=="threshold" and expected=="outside":
                        self.assertEqual(result["signal"],
                            "benchmark" if spec["scope"]=="basel" else "regulatory_threshold")
                    if spec["kind"]=="formula":
                        actual = finance_controls.evaluate([row],s.organization,spec["scope"],s.day)
                        self.assertEqual(len(actual["checks"]),actual["total"])
                        target, = [e for e in actual["checks"] if e["formula"]==spec["expression"]]
                        if expected=="within":
                            self.assertEqual(actual["status"],"pass",actual["detail"])
                            self.assertEqual(target["passed"],1)
                        else:
                            self.assertEqual(target["failed"],1)
                            self.assertEqual(actual["status"],"breach")

    def test_reports_are_consistent_beyond_the_target_and_an_omitted_account_is_visible(self):
        reports = {catalog()[s.key]["scope"]:s.normal for s in self.samples}
        balance, flow = reports["balance"], reports["flow"]
        self.assertEqual((balance["date"],balance["entity_id"],balance["r1250"]),
                         (flow["date"],flow["entity_id"],flow["r4500"]))
        self.assertEqual(reports["profits"]["entity_id"],balance["entity_id"])
        self.assertGreater(int(balance["r1600"]),10000)
        self.assertLess(int(reports["profits"]["r2120"]),0)
        sample, = [s for s in self.samples if s.number=="01.01"]
        self.assertEqual(sample.column,"r1700")
        self.assertEqual(sample.normal["r1700"], sample.normal["r1600"])
        self.assertEqual(finance_controls.evaluate([sample.changed],sample.organization,"balance",sample.day)["breaches"],2)
        budget = reports["f0503737"]
        for col in "456789":
            self.assertEqual(Decimal(budget["r450_c"+col]), -Decimal(budget["r500_c"+col]))
        self.assertEqual(sum(Decimal(budget["r730_c"+col]) for col in "567"), 0)
        for s in self.samples:
            spec = catalog()[s.key]
            if spec["scope"]=="vat":
                self.assertLessEqual(Decimal(s.normal["r125"]),Decimal(s.normal["r120"]))
                if spec["operation"]=="rub":
                    self.assertNotEqual(Decimal(s.after)%1,0)
            if spec["kind"]=="threshold":
                for group in (("Н1.1","Н1.2","Н1.0"), ("Н20.1","Н20.2","Н20.0"), ("CET1","TIER1","TOTAL_CAPITAL")):
                    for row in (s.normal,s.changed):
                        values=[Decimal(row[k]) for k in group if k in row]
                        self.assertEqual(values,sorted(values))

    def test_thresholds_are_not_derived_from_the_system_under_test(self):
        sample = next(s for s in self.samples if s.key=="cbr:basic:Н6")
        self.assertLessEqual(Decimal(sample.normal["Н6"]),20)
        self.assertGreater(Decimal(sample.changed["Н6"]),20)
        self.assertLess(Decimal(sample.changed["Н6"]),25)
        self.assertEqual(run("cbr:universal:Н6",sample.day,"table",[sample.changed])["status"],"within")
        sample = next(s for s in self.samples if s.key=="cbr:settlement_group:Н22")
        self.assertEqual(Decimal(sample.normal["Н22"]),0)
        self.assertGreater(Decimal(sample.changed["Н22"]),0)
        sample = next(s for s in self.samples if s.key=="basel:basel:LCR")
        self.assertEqual(sample.expected,"review")

    def test_pack_is_reproducible_public_safe_and_indexed(self):
        from dataguard.control_examples import archive
        data = archive()
        self.assertEqual(data, archive())
        with ZipFile(BytesIO(data)) as pack:
            self.assertIsNone(pack.testzip())
            self.assertEqual(len(pack.namelist()), 447)
            self.assertEqual(len(set(pack.namelist())),447)
            self.assertIn("синтетич", pack.read("README.md").decode().lower())
            manifest = json.loads(pack.read("index.json"))
            rows = list(csv.DictReader(StringIO(pack.read("index.csv").decode("utf-8-sig")),delimiter=";"))
            self.assertEqual(len(rows),222)
            self.assertEqual([r["id"] for r in manifest], [s.number for s in self.samples])
            for s, record in zip(self.samples,manifest,strict=True):
                self.assertEqual(record["key"],s.key)
                self.assertEqual(record["expected"],s.expected)
                self.assertEqual(record["column"],s.column)
                self.assertEqual(record["day"],s.day)
                self.assertEqual(record["scope"],catalog()[s.key]["scope"])
            for name in pack.namelist():
                self.assertRegex(name,r"^(?:README.md|index\.(?:json|csv)|\d{2}\.\d{2}[bc]?/(?:normal|changed)\.csv)$")
                if not name.endswith(".csv"):
                    continue
                text = pack.read(name).decode("utf-8-sig")
                for row in csv.reader(StringIO(text),delimiter=";"):
                    for cell in row:
                        if cell.lstrip().startswith(("+","-","=","@")):
                            self.assertRegex(cell,r"^-\d+(?:\.\d+)?$")

    def test_all_444_csv_files_import_and_trigger_the_intended_check_in_the_workspace_engine(self):
        from dataguard.control_examples import archive
        count = 0
        with TemporaryDirectory() as root, ZipFile(BytesIO(archive())) as pack:
            file = Path(root)/"case.duckdb"
            for s in self.samples:
                spec = catalog()[s.key]
                for version,expected in (("normal","within"),("changed",s.expected)):
                    with self.subTest(s.number, version=version):
                        name = f"{s.number}/{version}.csv"
                        data = pack.read(name)
                        rows = list(csv.DictReader(StringIO(data.decode("utf-8-sig")),delimiter=";"))
                        self.assertEqual(rows,[getattr(s,version)])
                        sheets = import_csv(data,file,"case_data")
                        table = sheets[0]["table"]
                        profile = dict(id=1,label="Training",project="DataGuard",engine="duckdb",
                                       _sandbox_path=file,sheets=sheets)
                        if spec["kind"]=="reporting":
                            result=finance_controls.run(profile,table,dict(form="reporting",standard=spec["standard"],
                                    organization="commercial",link=spec["link"],day=s.day))
                            self.assertEqual(result["status"],"pass" if expected=="within" else "breach")
                            self.assertEqual(result["checks"][0]["formula"],spec["expression"])
                        elif spec["kind"]=="formula":
                            result = finance_controls.run(profile,table,dict(form=spec["scope"],day=s.day,
                                                                            organization=s.organization))
                            self.assertEqual(len(result["checks"]),result["total"])
                            target, = [r for r in result["checks"] if r["formula"]==spec["expression"]]
                            self.assertEqual(target["passed" if expected=="within" else "failed"],1)
                            self.assertEqual(result["status"], "pass" if expected=="within" else "breach")
                        else:
                            facts,hint = regulations.check_sheet(profile,table,spec["scope"],s.day)
                            self.assertFalse(hint)
                            self.assertTrue(facts[1:])
                            changed = [f for f in facts[1:] if f["status"]!="within"]
                            if version=="normal":
                                self.assertEqual(changed,[])
                            else:
                                self.assertEqual([f["status"] for f in changed],[expected])
                                if spec["kind"]=="threshold":
                                    self.assertEqual(changed[0]["code"],spec["code"])
                                if spec["kind"]=="mpl":
                                    self.assertIn(s.labels[s.column],changed[0]["title"])
                        count += 1
        self.assertEqual(count,444)
