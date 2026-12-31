"""Preserve both EBA disclosure mappings. A public subtotal alone cannot prove a cause."""
from datetime import date
import hashlib
import json
from pathlib import Path
import unittest

from dataguard import internal_calculations as calc, internal_examples as demo


DAY = "2025-06-30"


def ledgers(day=DAY, **changes):
    base = dict(entity_id="demo", date=day, currency="EUR", unit="units",
                version="close-2", scope_id="unit-01")
    report = dict(market_rwa="990", standardised_rwa="500", ima_rwa="430", other_rwa="210")
    return {
        "risk_market": [{**base, "r0520":"900", "r0755":"30", "r0770":"60"}],
        "risk_methods": [{**base, "r0530":"500", "r0580":"400"}],
        "risk_other": [{**base, "r0630":"100", "r0690":"200"}],
        "ov1_report": [{**base, **report, **changes}],
    }


def evaluate(data, day=DAY, **kwargs):
    return calc.evaluate("ov1",data,day,include_rows=True,**kwargs)


def combine(a,b):
    return {key:a[key]+b[key] for key in a}


class Reclassification(unittest.TestCase):
    def test_only_the_approved_date_is_selected_while_both_mappings_remain_visible(self):
        for day in ("2024-12-31","2025-03-31","2026-03-31"):
            variants = calc.policy("ov1",day)["mappings"]
            self.assertEqual([x["form"] for x in variants],["C 02.00","C 02.00.a"])
            self.assertEqual([x["selected"] for x in variants], [day=="2024-12-31",day=="2025-03-31"])
            self.assertEqual(variants[0]["formulas"]["market_rwa"], "0520")
            self.assertEqual(variants[1]["formulas"]["ima_rwa"], "0580 + 0755")
            self.assertEqual(variants[1]["formulas"]["other_rwa"], "0630 + 0690 − 0755 − 0770")
        self.assertNotIn("mappings",calc.policy("treasury"))

    def test_mappings_match_each_public_template_cell_when_the_original_is_present(self):
        from openpyxl import load_workbook
        path=Path(__file__).resolve().parents[1]/"var/knowledge/bank-reports"/("eba-"+calc.OV1_SOURCE.split("/")[-1])
        if not path.is_file():
            self.skipTest("Optional EBA TE2025 template. See docs/EBA_BANK_MONITORING.md")
        with path.open("rb") as f:
            self.assertEqual(hashlib.file_digest(f,"sha256").hexdigest(),calc.OV1_DIGEST)
        book=load_workbook(path,read_only=True,data_only=True,keep_links=False)
        self.addCleanup(book.close)
        sheet=book["RWA OV1"]
        for day, letter in calc.OV1_DATES.items():
            active,=[row for row in calc.policy("ov1",day)["mappings"] if row["selected"]]
            self.assertIn(date.fromisoformat(day).strftime("%d/%m/%Y"),sheet[letter+"8"].value)
            for n,field in [(18,"market_rwa"),(19,"standardised_rwa"),(20,"ima_rwa"),(27,"other_rwa")]:
                actual=sheet[letter+str(n)].value.replace(active["form"]+"_","").replace("_0010","")
                self.assertEqual(active["formulas"][field],actual.replace("-","−"))

    def test_typed_duckdb_dates_have_the_same_revision_as_iso_strings(self):
        data = ledgers()
        for rows in data.values():
            rows[0]["date"] = date.fromisoformat(DAY)
        self.assertEqual(evaluate(data), evaluate(ledgers()))

    def test_calendar_selects_the_mapping_not_the_upload_date_or_the_latest_row(self):
        for day in ("2024-09-30","2024-12-31"):
            previous = ledgers(day,market_rwa="900",ima_rwa="400",other_rwa="300")
            del previous["risk_market"][0]["r0770"]
            del previous["risk_market"][0]["r0755"]
            for current_day in ("2025-03-31", DAY):
                current = ledgers(current_day)
                combined = combine(current, previous)
                before, after = evaluate(combined,day), evaluate(combined,current_day)
                self.assertEqual((before["status"],after["status"]),("pass","pass"))
                self.assertEqual(before["rows"][0]["expected"],"900.00")
                self.assertEqual(after["rows"][0]["expected"],"990.00")
                self.assertNotEqual(before["baseline"],after["baseline"])
                self.assertNotEqual(calc.policy("ov1",day)["revision"], calc.policy("ov1",current_day)["revision"])
                self.assertIn("B33",calc.policy("ov1",day)["source"]["locator"])

    def test_archived_mapping_explains_every_line_but_the_combined_amount_is_unchanged(self):
        tables = ledgers(market_rwa="900",ima_rwa="400",other_rwa="300")
        result = evaluate(tables)
        self.assertEqual((result["status"], result["visible_totals"], result["differences"]), ("breach","match",1))
        row = result["rows"][0]
        self.assertEqual((row["gap"],row["causes"],row["automatic"]),("-90.00",["ov1_previous"],False))
        self.assertEqual([(x["field"],x["gap"]) for x in row["bridge"]],[
            ("market_rwa","-90.00"),("standardised_rwa","0.00"),("ima_rwa","-30.00"),
            ("other_rwa","90.00"), ("combined","0.00")])
        self.assertEqual(row["bridge"][-1]["expected"],"1200.00")
        self.assertIn("0755", row["review"])
        self.assertIn("0770", row["review"])

    def test_same_total_is_insufficient_for_attribution(self):
        for wrong in [dict(ima_rwa="430"),dict(standardised_rwa="499.99"),dict(other_rwa="301")]:
            report = {"market_rwa":"900", "ima_rwa":"400", "other_rwa":"300", **wrong}
            result = evaluate(ledgers(**report))
            self.assertEqual(result["status"],"breach")
            self.assertFalse(result["causes"])
            self.assertEqual(result["visible_totals"],"different" if "other_rwa" in wrong else "match")
        only_ima = evaluate(ledgers(ima_rwa="400"))
        self.assertEqual(only_ima["status"],"breach")
        self.assertEqual(only_ima["rows"][0]["gap"],"0.00")
        self.assertFalse(only_ima["causes"])

    def test_equal_transfers_need_the_ima_row_and_zero_can_make_causes_ambiguous(self):
        for internal, name in [("400","ov1_without_0755"),("430","ov1_without_0770")]:
            data = ledgers(market_rwa="930",ima_rwa=internal,other_rwa="270")
            data["risk_market"][0].update(r0770="30")
            self.assertEqual(evaluate(data)["causes"],{name:1})
        data = ledgers(market_rwa="900",ima_rwa="400",other_rwa="300")
        data["risk_market"][0].update(r0755="0")
        row = evaluate(data)["rows"][0]
        self.assertTrue(row["ambiguous"])
        self.assertCountEqual(row["causes"],["ov1_previous","ov1_without_0770"])

    def test_do_not_extend_the_publication_past_reviewed_slices_or_silently_fill_holes(self):
        for day in ["2024-06-30","2025-01-31","2025-09-30","2026-03-31"]:
            result = evaluate(ledgers(day),day)
            self.assertEqual((result["status"],result["rows"]),("unknown",[]))
            self.assertIn("EBA",result["detail"])
        for bad in ["",None,"0.003","1e15","NaN"]:
            data = ledgers()
            data["risk_market"][0]["r0770"] = bad
            self.assertEqual(evaluate(data)["status"],"unknown")
        self.assertIn("0770",evaluate(data)["detail"])

    def test_do_not_merge_scopes_versions_or_currencies_and_keep_failed_objects_separate(self):
        data = ledgers()
        for prop,value in [("scope_id","unknown"),("version","close-1"),("currency","RUB")]:
            x = ledgers()
            x["risk_other"][0][prop] = value
            self.assertEqual(evaluate(x)["status"],"unknown")
        repeated = ledgers()
        repeated["risk_methods"].append(dict(repeated["risk_methods"][0]))
        self.assertEqual(evaluate(repeated)["status"],"unknown")
        second = ledgers()
        for values in second.values():
            values[0]["scope_id"] = "unit-02"
        result = evaluate(combine(data,second))
        self.assertEqual(result["total"],2)
        second["risk_market"][0]["r0755"] = ""
        result = evaluate(combine(data,second),baseline=result["baseline"])
        self.assertTrue(result["incomplete"])
        self.assertEqual([x["object"] for x in result["rows"]],["unit-01"])

    def test_unrelated_method_change_does_not_invalidate_existing_baselines(self):
        self.assertEqual(calc.policy("credit")["revision"],"internal-policies-v1")
        self.assertNotIn("ov1_previous",calc.policy("credit")["causes"])
        self.assertEqual(demo.day_for("treasury"), "2025-12-31")
        self.assertEqual(demo.day_for("ov1"), DAY)
        self.assertEqual(calc.policy("ov1",DAY)["source"]["digest"],
                         "02e317c9943af2bbea0d11a1b854f99c042dad2567e022568b02e37fe7f359b9")

    def test_one_cent_and_a_private_scope_never_go_to_monitor_logs(self):
        data = ledgers(other_rwa="210.01")
        for rows in data.values():
            rows[0]["scope_id"] = "private-unit"
        summary = calc.evaluate("ov1",data,DAY)
        self.assertEqual(summary["status"], "breach")
        for token in ("private-unit","210.01","bridge","close-2","scope_id"):
            self.assertNotIn(token,json.dumps(summary))
        for mode, status in [("fault","breach"),("normal","pass"),("partial","unknown")]:
            x = evaluate(demo.tables("ov1",mode))
            self.assertEqual(x["status"], status)
            if mode=="fault":
                self.assertEqual(x["rows"][0]["gap"],"-90000000.00")
