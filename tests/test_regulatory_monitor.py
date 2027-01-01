"""Exercise the same owner-bound snapshots and engines used by scheduled checks."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dataguard import control_examples as examples, finance_controls, rule_graph
from dataguard.excel_source import import_csv


class RegulatoryMonitor(unittest.TestCase):
    def setUp(self):
        from dataguard import regulatory_monitor
        self.monitor = regulatory_monitor
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.count = 0

    def check(self, spec, *rows):
        self.count += 1
        path = self.folder / f"{self.count}.duckdb"
        sheets = import_csv(examples.spreadsheet(rows), path, "source")
        profile = dict(engine="duckdb", sheets=sheets, _sandbox_path=path)
        return finance_controls.run(profile, sheets[0]["table"], spec)

    def test_all_three_catalogues_use_real_csv_and_only_the_selected_rule(self):
        cards = {r["key"]: r for r in self.monitor.cards()}
        expected = {key for key, s in rule_graph.catalog().items() if s["authority"] in {"cbr", "minfin", "basel"}}
        self.assertTrue(expected <= cards.keys())
        self.assertFalse(any(key.startswith("fns:") for key in cards))
        seen = set()
        for sample in examples.scenarios():
            if sample.key not in expected:
                continue
            with self.subTest(key=sample.key, field=sample.column):
                spec = self.monitor.plan(sample.key, sample.day, sample.organization)
                self.assertEqual(spec["method"]["key"], sample.key)
                row = rule_graph.catalog()[sample.key]
                self.assertEqual(spec["method"]["source"]["url"], row["url"])
                self.assertIn(row["clause"], spec["method"]["source"]["locator"])
                self.assertEqual(spec["method"]["revision"], row["revision"])
                normal = self.check(spec, sample.normal)
                self.assertEqual(normal["status"], "pass", normal)
                self.assertFalse(normal["incomplete"])
                result = self.check(dict(spec, baseline=normal["baseline"]), sample.changed)
                self.assertFalse(result["incomplete"], result)
                self.assertEqual(result["status"], "review" if sample.expected == "review" else "breach", result)
                signal = {"basel":"basel_advisory", "minfin":"report_difference",
                          "cbr":"cbr_review" if sample.expected == "review" else "cbr_threshold"}[row["authority"]]
                self.assertIn(signal, result["signals"], result)
                seen.add(sample.key)
        self.assertSetEqual(seen, expected)

    def test_reject_out_of_window_dates_ambiguous_scopes_and_unregistered_checks(self):
        for key, day, org in [
            ("cbr:universal:Н6","2026-12-19",None), ("basel:basel:LCR","2026-02-29",None),
            ("cbr:universal:Н6","20260331",None), ("basel:basel:LEX","2026-01-01","commercial"),
            ("cbr:mpl_mfo:house","2026-12-31",None), ("minfin:balance:1600-equal-1700","2026-12-31","budget"),
            ("minfin:balance:1600-equal-1700","2026-12-30","commercial"), ("abc","2026-01-01",None),
            ("cbr:mpl_universal:car","2026-09-30",None), ("fns:vat:200-exclusive-210","2026-12-31","commercial")
        ]:
            with self.subTest(key=key,day=day), self.assertRaises(ValueError):
                self.monitor.plan(key, day, org)

    def test_no_inference_of_percentage_entity_or_scope_and_no_cross_entity_history(self):
        spec = self.monitor.plan("cbr:universal:Н6","2026-03-31")
        row = dict(date=spec["day"],entity_id="secret-client",unit="pct",N6="25")
        normal = self.check(spec,row)
        self.assertEqual(normal["status"],"pass")
        frozen = dict(spec,baseline=normal["baseline"])
        for bad in [dict(row,N6=None),dict(row,N6="25%"),dict(row,unit="rubles"),dict(row,date="2026-03-30"),
                    dict(row,N6="1",Н6="25"),dict(row,entity_id="other"),dict(row,scope="basic"),
                    dict(row,report_date=row["date"]),dict(row,entity_id=None),dict(row,N6_1="25")]:
            with self.subTest(field=bad):
                result = self.check(frozen,bad)
                self.assertEqual(result["status"],"unknown",result)
                self.assertNotIn("secret-client",str(result))
        self.assertEqual(self.check(spec,row,row)["status"], "unknown")
        history = [dict(row,date=f"2026-02-{n:02}",N6="10") for n in range(1,7)]
        excess = dict(row,N6="1000")
        both = self.check(frozen,excess,*history)
        self.assertCountEqual(both["signals"],["cbr_threshold","regulatory_quality"])
        isolated = self.check(frozen,excess,*[dict(r,entity_id="other") for r in history])
        self.assertEqual(isolated["signals"],["cbr_threshold"])
        self.assertNotIn(row["entity_id"],str(both))

    def test_only_selected_mpl_segment_preliminary_is_not_critical(self):
        spec = self.monitor.plan("cbr:mpl_universal:cash","2026-12-31")
        row=dict(org="private",segment="cash",scope="universal",report_date=spec["day"],
                 complete="1",closed="1",total="100",part1="15",part2="1",long_part="1")
        self.assertEqual(self.check(spec,row,dict(row,segment="card"))["status"],"pass")
        self.assertEqual(self.check(spec,dict(row,segment="card"))["status"],"unknown")
        self.assertEqual(self.check(spec,dict(row,closed="0",part1="16"))["signals"],["cbr_review"])
        for override in [dict(total="0"),dict(complete="0"),dict(scope="mfo"),dict(part1="12",part2="13")]:
            self.assertEqual(self.check(spec,{**row,**override})["status"],"unknown")

    def test_minfin_formula_is_independent_and_requires_one_standard(self):
        spec = self.monitor.plan("minfin:balance:1600-equal-1700","2025-12-31","commercial")
        row=dict(entity_id="x",date="2025-12-31",r1600="100",r1700="100",r1100="1",r1200="2",
                 unit="thousands",currency="RUB",reporting_standard="РСБУ")
        other=dict(row,r1700="300",reporting_standard="IFRS")
        good=self.check(spec,row,other)
        self.assertEqual(good["status"],"pass",good)
        self.assertEqual(len(good["checks"]),1)
        self.assertEqual(self.check(spec,other)["status"],"unknown")
        self.assertEqual(self.check(spec,row,dict(row,reporting_standard="?"))["status"],"unknown")
        self.assertEqual(self.check(dict(spec,baseline=good["baseline"]),dict(row,unit="units"))["status"],"unknown")

    def test_budget_cycles_and_years_footnotes_and_unknown_pairs(self):
        row=dict(date="2026-12-31",entity_id="secret",line_id="private",year="2027",section="0102",kvr="121")
        spec=self.monitor.plan("minfin:budget:region-2026",row["date"])
        self.assertEqual(self.check(spec,row)["status"],"pass")
        self.assertEqual(self.check(spec,row,row)["status"],"unknown")
        for field in [dict(year="2029"),dict(section="102"),dict(kvr="12O"),dict(line_id="")]:
            self.assertEqual(self.check(spec,{**row,**field})["status"],"unknown")
        for section in ("0503","9999"):
            result=self.check(spec,dict(row,section=section))
            self.assertEqual(result["status"],"review")
            self.assertFalse(result["signals"])
            self.assertNotIn("secret",str(result))
        rule=self.monitor.plan("minfin:budget:operations-2026",row["date"])
        row=dict(row,kvr="111",kosgu="211")
        self.assertEqual(self.check(rule,row)["status"],"unknown")
        row["year"]="2026"
        self.assertEqual(self.check(rule,row)["status"],"pass")
        for kvr,kosgu in [("112","226"),("111","999"),("999","262")]:
            result=self.check(rule,dict(row,kvr=kvr,kosgu=kosgu))
            self.assertEqual(result["status"],"review",result)
            self.assertFalse(result["signals"])
