"""Partial and multi-source reports must preserve supplied facts, provenance, period and uncertainty."""
from decimal import Decimal
import json
import unittest
from unittest.mock import patch
from dataguard import report_map as m, finance_controls as finance, reporting_rules as r
from dataguard.disclosures import MTS

DAY="2025-12-31"
BASE={"entity_id":"company-x","date":DAY,"unit":"thousands","currency":"RUB","version":"final"}


def sheet(*rows,aliases=None):
    columns=list(dict.fromkeys(k for row in rows for k in row))
    return m.Sheet(columns,(tuple(row.get(k) for k in columns) for row in rows),aliases or {})


def report(*sheets,**kw):
    return m.combine(sheets,standard=kw.pop("standard","rsbu"),day=kw.pop("day",DAY),**kw)


def checks(result):
    return {c["key"]:c for c in result["checks"]}


def facts(result):
    return {x["key"]:x for x in result["metrics"]}


class CompleteReport(unittest.TestCase):
    def test_numeric_scale_is_not_a_value_conflict_and_evidence_has_per_metric_sources(self):
        x=sheet(dict(BASE,r2100="10.0",r2110=90))
        y=sheet(dict(BASE,r2100="10,00",r2120=-80))
        out=report(x,y,include_rows=True)
        self.assertEqual(out["coverage"]["duplicates"],1)
        self.assertEqual(out["coverage"]["conflicts"],0)
        self.assertIsNone(out["rows"][0]["values"]["r2100"])
        self.assertEqual(out["rows"][0]["origins"],{"r2110":1,"r2120":2})
        bad=report(sheet(dict(BASE,r2100="10.0000000000000000000001")),
                   sheet(dict(BASE,r2100="10.0000000000000000000002")))
        self.assertEqual(bad["coverage"]["conflicts"],1)

    def test_pages_bound_actual_bytes_including_unicode_and_return_a_contiguous_offset(self):
        rows=[dict(BASE,entity_id=str(i),text="Ж"*450) for i in range(3)]
        with patch.object(m,"MAX_VIEW_BYTES",1800):
            res=report(sheet(*rows),include_rows=True)
            self.assertEqual((len(res["rows"]),res["next_offset"]),(1,1))
            second=report(sheet(*rows),include_rows=True,offset=1)
            self.assertEqual(second["rows"][0]["dimensions"]["entity_id"],"1")
            self.assertEqual(second["next_offset"],2)
            with self.assertRaises(ValueError):
                report(sheet(dict(BASE,text="Ж"*2000)),include_rows=True)
        with patch.object(m,"MAX_VIEW_CELLS",3):
            res=report(sheet(*[dict(row,extra=2) for row in rows]),include_rows=True)
            self.assertEqual((len(res["rows"]),res["next_offset"]),(1,1))

    def test_annual_period_keys_join_to_prior_year_without_aligning_versions_or_inventing_amounts(self):
        current=dict(BASE,r4450=20,r4500=99,period_start="2025-01-01")
        previous=dict(BASE,r4500=20,date="2024-12-31",period_start="2024-01-01")
        out=report(sheet(previous),sheet(current),include_rows=True)
        self.assertEqual(checks(out)["link:cash.continuity"]["within"],1)
        row=out["rows"][0]
        self.assertEqual(row["dimensions"]["period_start"],current["period_start"])
        self.assertEqual(row["prior"]["values"]["r4500"],"20")
        self.assertEqual(row["prior"]["origins"]["r4500"],1)
        self.assertEqual(row["origins"]["r4500"],2)
        for diff in (dict(period_start="2024-04-01"),dict(version="other"),dict(currency="EUR")):
            res=report(sheet({**previous,**diff}),sheet(current))
            self.assertEqual(checks(res)["link:cash.continuity"]["within"],0)

    def test_two_independent_time_windows_choose_the_edition_known_at_the_selected_instant(self):
        original=dict(BASE,valid_from="2025-01-01",valid_to="2026-01-01",
                      recorded_at="2026-01-10T00:00:00Z",superseded_at="2026-02-01T00:00:00+00:00",
                      r2110=100,r2120=-60)
        revised=dict(original,recorded_at="2026-02-01T03:00:00+03:00",superseded_at=None,r2110=110)
        obsolete=dict(original,valid_to=DAY,superseded_at=None,r2110=102)
        total=dict(BASE,r2100=50)
        for cutoff,expected,within in [("2026-01-31T23:59:59Z","100",0),("2026-02-01T00:00:00Z","110",1)]:
            out=report(sheet(original,revised,obsolete),sheet(total),as_of=cutoff,include_rows=True)
            self.assertEqual(out["coverage"]["joined"],1)
            self.assertEqual(out["sources"][0]["other_window"],2)
            self.assertEqual(out["rows"][0]["values"]["r2110"],expected)
            self.assertEqual(checks(out)["profits:2100"]["within"],within)
        for invalid in [dict(recorded_at="2025-10-10"),dict(valid_to="2024-01-01"),
                        dict(recorded_at="2026-03-01T00:00:00Z"),dict(valid_from="bad")]:
            data=report(sheet(dict(original,**invalid)),sheet(total),as_of="2026-04-01T00:00:00Z")
            self.assertEqual(data["sources"][0]["invalid"],1)
            self.assertFalse(data["coverage"]["joined"])
        for bad in ["today","2026-02-01","2026-02-01T00:00:00"]:
            with self.assertRaises(ValueError):
                report(sheet(total),as_of=bad)

    def test_unknown_unit_and_missing_window_do_not_permit_comparison(self):
        for extra in [dict(unit="kilograms"),dict(valid_to=DAY),dict(superseded_at="2026-01-01T00:00:00Z")]:
            rows=sheet(dict(BASE,r2100=10,r2110=20,r2120=-9,**extra))
            self.assertFalse(report(rows)["coverage"]["rounding"])

    def test_partial_report_keeps_supplied_extras_without_reconstructing_missing_terms_or_leaking_values(self):
        row={**BASE,"r1100":"30","r1200":"40","r1600":"70","r1700":"70","r2110":"120.13",
             "r2100":"80","r9999":None,"partner_fee":"3.25","description":"private-value"}
        result=report(sheet(row))
        self.assertEqual(result["coverage"]["groups"],1)
        self.assertEqual(result["coverage"]["metrics"],9)
        self.assertEqual(result["coverage"]["columns"],len(row))
        self.assertFalse(result["rows"])
        self.assertNotIn("company-x",json.dumps(result))
        self.assertNotIn("private-value",json.dumps(result))
        self.assertNotIn("120.13",json.dumps(result))
        f=facts(result)
        self.assertEqual(f["r9999"]["empty"],1)
        self.assertEqual(f["s1:partner_fee"]["numeric"],1)
        self.assertEqual(f["s1:description"]["other"],1)
        self.assertEqual(f["s1:partner_fee"]["sources"],[1])
        self.assertEqual(checks(result)["balance:1600"]["within"],1)
        self.assertEqual(checks(result)["balance:identity"]["within"],1)
        gross=checks(result)["profits:2100"]
        self.assertEqual(gross["missing"],1)
        self.assertEqual(gross["absent"],["r2120"])
        self.assertNotIn("r2120",f)
        self.assertEqual(result["coverage"]["different"],0)
        self.assertEqual(result["coverage"]["rounding"],0)

    def test_full_form_has_direct_links_multi_hop_inputs_and_reverse_dependencies(self):
        row=dict(BASE)
        for form in ("balance","profits","flow"):
            for target,_,parts in finance.formulas(form):
                for code in (target,*parts):row["r"+code]="0"
        row.update(r2110="100",r2120="-45",r2100="55",r2200="55",r2300="55",r2400="55",r2500="55",
                   r3311="55",r3300="0")
        result=report(sheet(row))
        f=facts(result); checks_by_key=checks(result)
        self.assertEqual(set(f),set(row)-BASE.keys())
        self.assertEqual(f["r2110"]["used_by"],["profits:2100"])
        self.assertEqual(f["r2100"]["calculated_by"],["profits:2100"])
        self.assertEqual(f["r2400"]["calculated_by"],["profits:2400"])
        self.assertIn("link:profit.signed",f["r2400"]["related"])
        self.assertIn("link:cash.composition",f["r1250"]["related"])
        self.assertEqual(f["r1600"]["calculated_by"],["balance:1600"])
        self.assertIn("balance:identity",f["r1600"]["related"])
        self.assertNotIn("balance:identity",f["r1600"]["used_by"])
        # Printed cash roll-forward and its semantically identical link count once.
        self.assertNotIn("link:cash.movement",checks_by_key)
        self.assertEqual(result["coverage"]["different"],0)
        for key in ["profits:2100","profits:2200","profits:2300","profits:2400","profits:2500","link:profit.signed"]:
            self.assertEqual(checks_by_key[key]["within"],1,key)
        self.assertEqual(checks_by_key["profits:2100"]["inputs"],["r2110","r2120"])
        self.assertTrue(checks_by_key["profits:2100"]["source"].startswith("https://"))

    def test_owner_can_inspect_complete_materialised_view_but_its_grain_and_precision_are_stable(self):
        base=dict(BASE,reporting_standard="РСБУ")
        bottom=dict(base,**{"r2110":"123456789012345678901234567890.000001","line_2120":"-0.000002"})
        current=dict(base,**{"2100":"123456789012345678901234567889.999999","r1250":"201"})
        texts=[dict(base,code="4500",amount="200"),dict(base,code="1259",amount="3.1")]
        response=report(sheet(bottom),sheet(current),sheet(*texts),include_rows=True)
        self.assertEqual(response["coverage"]["groups"],1)
        self.assertEqual(response["coverage"]["joined"],1)
        self.assertEqual(response["coverage"]["metrics"],6)
        row=response["rows"][0]
        self.assertEqual(row["dimensions"]["entity_id"],base["entity_id"])
        self.assertEqual(row["sources"],[1,2,3])
        self.assertEqual(row["values"]["r2100"],current["2100"])
        self.assertEqual(row["values"]["r1259"],"3.1")
        self.assertEqual(checks(response)["profits:2100"]["within"],1)
        self.assertEqual(checks(response)["link:cash.composition"]["rounding"],1)
        self.assertEqual(response["coverage"]["rounding"],1)
        self.assertEqual(facts(response)["r4500"]["sources"],[3])
        self.assertEqual([x["rows"] for x in response["sources"]],[1,1,2])

    def test_duplicate_collision_isolated_without_fan_out_or_fake_zero_and_conflicting_sources_visible(self):
        x=sheet(dict(BASE,r1600=100,r1700=100,r2100=120,r2110=200))
        y=sheet(dict(BASE,code="2120",amount=-80),dict(BASE,code="2120",amount=-80))
        z=sheet(dict(BASE,r2110=300))
        a=report(x,y,z,include_rows=True)
        self.assertEqual(a["coverage"]["groups"],1)
        self.assertEqual(a["coverage"]["duplicates"],2)
        self.assertEqual(a["coverage"]["conflicts"],1)
        self.assertEqual(checks(a)["balance:identity"]["within"],1)
        self.assertEqual(checks(a)["profits:2100"]["review"],1)
        self.assertEqual(a["coverage"]["different"],0)
        self.assertEqual(a["rows"][0]["duplicates"],["r2110","r2120"])
        self.assertIsNone(a["rows"][0]["values"]["r2110"])
        self.assertIsNone(a["rows"][0]["values"]["r2120"])
        self.assertEqual(facts(a)["r2110"]["sources"],[1,3])

    def test_mixed_standards_years_missing_units_versions_and_objects_cannot_be_joined(self):
        left=dict(BASE,gaap="РСБУ",r2110="200",r2100="120")
        right=dict(BASE,gaap="RSBU",r2120="-80")
        for change in (dict(gaap="МСФО РФ"),dict(gaap="unknown"),dict(unit="millions"),dict(unit=None),
                       dict(currency="CNY"),dict(entity_id="other"),dict(date="2024-12-31"),dict(perimeter="consolidated"),
                       dict(version="draft"),dict(report_id="different"),dict(item_id="division"),dict(date="bad")):
            with self.subTest(change=change):
                result=report(sheet(left),sheet({**right,**change}))
                self.assertEqual(result["coverage"]["joined"],0)
                self.assertEqual(result["coverage"]["within"]+result["coverage"]["different"],0)
                self.assertGreater(checks(result)["profits:2100"]["missing"],0)
        for remove in ("unit","entity_id"):
            a,b=dict(left),dict(right)
            del a[remove],b[remove]
            res=report(sheet(a),sheet(b))
            self.assertFalse(res["coverage"]["joined"])
            self.assertFalse(res["coverage"]["within"])
        self.assertEqual(report(sheet(left),sheet(right))["coverage"]["within"],1)

    def test_previous_period_is_a_separate_edge_even_when_a_current_value_has_the_same_name(self):
        current=dict(BASE,r4450=20,r4500=99,r1250=99)
        before=dict(BASE,date="2024-12-31",r4500=20)
        result=report(sheet(current,before),include_rows=True)
        self.assertEqual(len(result["rows"]),1)
        relation=checks(result)["link:cash.continuity"]
        self.assertEqual(relation["within"],1)
        self.assertEqual(relation["input_day"],"2024-12-31")
        self.assertEqual(relation["kind"],"comparison")
        for alter in ({"currency":"EUR"},{"unit":"units"},{"entity_id":"other"},{"date":"2023-12-31"}):
            result=report(sheet(current,{**before,**alter}))
            self.assertEqual(checks(result)["link:cash.continuity"]["within"],0)

    def test_real_disclosure_sublines_do_not_create_false_arithmetic_findings(self):
        result=report(sheet(dict(BASE,**{"r"+k:v for k,v in MTS.items()})))
        self.assertEqual(result["coverage"]["metrics"],len(MTS))
        self.assertEqual(checks(result)["flow:4120"]["review"],1)
        self.assertEqual(checks(result)["flow:4320"]["review"],1)
        self.assertEqual(checks(result)["link:cash.composition"]["within"],1)
        self.assertEqual(checks(result)["profits:2100"]["within"],1)
        self.assertEqual(result["coverage"]["different"],0)
        self.assertIn("r4126",facts(result))

    def test_all_new_disclosures_require_their_own_method_and_known_regime(self):
        for key,rule in r.RULES.items():
            for changed in (False,True):
                row=r.example(key,changed=changed)
                data=report(sheet(row),standard=rule.standard)
                check=checks(data)["reporting:"+key]
                self.assertEqual(check["different" if changed else "within"],1,key)
                self.assertTrue(check["source"].startswith("https://"))
                self.assertEqual(check["target"],rule.fields[0])
                self.assertIn(rule.fields[0],facts(data))
            for invalid in [dict(row,period_start="2024-01-01"),dict(row,perimeter="other")]:
                res=report(sheet(invalid),standard=rule.standard)
                self.assertEqual(res["coverage"]["different"],0)
        only=report(sheet(dict(BASE,r1600=100,r1700=300)),standard="ifrs_ru")
        self.assertNotIn("balance:identity",checks(only))
        self.assertEqual(only["coverage"]["different"],0)

    def test_aliases_are_explicit_and_unmapped_custom_inputs_keep_their_source(self):
        left=dict(BASE,gross="90",fee=2)
        right=dict(BASE,sales=150,expense=-60,fee=4)
        aliases={"gross":"r2100"}
        res=report(sheet(left,aliases=aliases),sheet(right,aliases={"sales":"r2110","expense":"r2120"}))
        self.assertEqual(checks(res)["profits:2100"]["within"],1)
        self.assertIn("s1:fee",facts(res));self.assertIn("s2:fee",facts(res))
        for bad in [{"missing":"r2100"},{"gross":"entity_id"},{"gross":"r2100","fee":"r2100"},
                    {"gross":"1;SELECT"}]:
            with self.assertRaises(ValueError):
                report(sheet(left,aliases=bad))

    def test_paging_is_owner_opt_in_and_chunked_without_a_hidden_64_column_cap(self):
        values={f"project_metric_{i}":str(i) for i in range(2043)}
        rows=[dict(BASE,entity_id=f"org-{i}",**values) for i in range(4)]
        data=report(sheet(*rows),include_rows=True,offset=1,limit=1)
        self.assertEqual(len(data["metrics"]),2043)
        self.assertEqual(data["coverage"]["columns"],2048)
        self.assertEqual(len(data["rows"]),1)
        self.assertEqual(data["rows"][0]["values"]["s1:project_metric_2042"],"2042")
        self.assertEqual(data["next_offset"],2)
        for change in [dict(offset=-1),dict(limit=0),dict(limit=1000),dict(standard="iasb"),
                       dict(day="invalid"),dict(standard="")]:
            with self.assertRaises(ValueError):
                report(sheet(*rows),**change)
