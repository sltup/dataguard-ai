"""Escalate only nontrivial evidence, including ambiguity, cancellation and shifts in a reporting convention."""
from decimal import Decimal
import unittest
from test_report_map import BASE, DAY, report, sheet


def profit(entity,dx=0,dy=0):
    # A sales margin adjustment is silently cancelled between gross profit and operating profit.
    return dict(BASE,entity_id=entity,r2110=340,r2120=-220,r2100=120+dx,r2210=-15,
                r2220=-35,r2200=70+dy,r2310=4,r2320=1,r2330=-7,r2340=35,r2350=-20,r2300=83+dy)


def operating(entity,extra_a,extra_b,delta,*,period=DAY):
    return dict(BASE,entity_id=entity,date=period,r4121=-70,r4122=-18,r4123=-2,r4124=-4,r4129=-6,
                r4126=extra_a,r4127=extra_b,r4120=-100+delta)


class Evidence(unittest.TestCase):
    def test_distinct_calculation_trees_do_not_pool_unrelated_input_sets(self):
        x,y=profit("A"),profit("B")
        del y["r2120"]
        result=report(sheet(x,y),include_rows=True)
        groups=[i for i in result["insights"] if i["kind"]=="chain" and i["target"]=="r2300"]
        self.assertEqual(len(groups),2)
        self.assertEqual(sorted(g["levels"] for g in groups),[2,3])
        self.assertTrue(all(g["observations"]==1 for g in groups))
        self.assertFalse(any({"r2100","r2110"}<=set(i["leaves"]) for i in groups))
        self.assertEqual(len({g["id"] for g in groups}),2)

    def test_blank_or_duplicated_unusual_sublines_do_not_fabricate_an_explanation(self):
        x=operating("x",-4,None,-4)
        y=operating("y",-4,-4,-4)
        for result in (report(sheet(x)),report(sheet(y),sheet(dict(BASE,entity_id="y",r4127=-4)))):
            self.assertFalse(any(g["kind"]=="composition" for g in result["insights"]))

    def test_skip_trivial_or_sparse_tables_even_when_their_simple_checks_fail(self):
        for row in [dict(BASE,r1600=80,r1700=150),dict(BASE,r2100=80,r2110=120,r2120=-40),
                    dict(BASE,amount=4),dict(BASE,r2110=0,r2120=0,r2100=0),
                    {**BASE,**{f"metric_{i}":0 for i in range(220)}}]:
            data=report(sheet(row))
            self.assertEqual(data["insights"],[])
            self.assertTrue(data["skipped"])
        self.assertFalse(report(sheet(profit("a")))["skipped"])

    def test_equal_ultimate_total_does_not_mask_offsetting_internal_faults_across_marts(self):
        row=profit("A",dx=40)
        inputs=sheet(dict(BASE,entity_id="A",r2110=row.pop("r2110"),r2120=row.pop("r2120")))
        data=report(sheet(row),inputs,include_rows=True)
        anomalies=[c for c in data["insights"] if c["kind"]=="offset"]
        self.assertEqual(len(anomalies),1)
        item=anomalies[0]
        self.assertEqual(item["target"],"r2300")
        self.assertEqual(item["levels"],3)
        self.assertEqual(item["sources"],[1,2])
        self.assertEqual(item["observations"],1)
        self.assertEqual(set(item["components"]),{"r2100","r2200"})
        self.assertIn("r2110",item["leaves"])
        self.assertNotIn("r2100",item["leaves"])
        proof=data["rows"][0]["evidence"][item["id"]]
        self.assertEqual(Decimal(proof["reported"]),Decimal(83))
        self.assertEqual(Decimal(proof["from_inputs"]),Decimal(83))
        self.assertEqual(Decimal(proof["cancelled"]),Decimal(40))
        self.assertEqual({k:Decimal(v) for k,v in proof["components"].items()},{"r2100":40,"r2200":-40})
        self.assertFalse(item["automatic"])
        self.assertEqual(data["insights"][0]["kind"],"offset")

    def test_no_fabricated_residual_for_unknown_operands_or_unaligned_organisations(self):
        first=profit("A",dx=4)
        second=profit("B")
        first.pop("r2120")
        missing=report(sheet(first,second))
        self.assertFalse(any(c["kind"]=="offset" for c in missing["insights"]))
        # A true difference of 0.000001 must not be rounded away by numeric conversion.
        first=profit("A")
        first["r2100"]="120.000001"
        result=report(sheet(first),include_rows=True)
        offset=next(c for c in result["insights"] if c["kind"]=="offset")
        self.assertEqual(Decimal(result["rows"][0]["evidence"][offset["id"]]["cancelled"]),Decimal(".000001"))

    def test_extra_lines_may_be_additive_or_already_included_and_alternatives_stay_visible(self):
        # Both sublines explain the same gap. Taking them both creates a second counting error.
        result=report(sheet(operating("x",-4,-4,-4),operating("y",-12,-12,-12)))
        item=next(c for c in result["insights"] if c["kind"]=="composition")
        self.assertTrue(item["ambiguous"])
        self.assertEqual(item["alternatives"],[["r4126"],["r4127"]])
        self.assertEqual(item["observations"],2)
        self.assertEqual(item["unexplained"],0)
        self.assertFalse(item["automatic"])
        # If both contain zero, there is no useful evidence for a new relationship.
        empty=report(sheet(operating("x",0,0,0),operating("y",0,0,0)))
        self.assertFalse(any(c["kind"]=="composition" for c in empty["insights"]))

    def test_different_disclosure_bases_are_not_forced_into_one_consensus(self):
        rows=[operating("A",-5,-2,-5),operating("B",-1,-9,-9),operating("C",-3,-6,-10)]
        c=next(x for x in report(sheet(*rows))["insights"] if x["kind"]=="composition")
        self.assertTrue(c["ambiguous"])
        self.assertEqual(c["unexplained"],1)
        self.assertEqual(c["shared"],[])
        self.assertEqual(c["observations"],3)
        # The second observation distinguishes two originally indistinguishable hypotheses.
        rows=[operating("A",-3,-3,-3),operating("B",-5,-1,-5)]
        c=next(x for x in report(sheet(*rows))["insights"] if x["kind"]=="composition")
        self.assertEqual(c["shared"],[["r4126"]])
        self.assertFalse(c["automatic"])

    def test_profit_and_operating_cash_gap_is_a_bridge_not_a_legal_claim(self):
        def cash(org,year,earnings,cf,inventory,ar,ap):
            return dict(BASE,entity_id=org,date=f"{year}-12-31",r2400=earnings,r4100=cf,
                        r1210=inventory,r1230=ar,r1520=ap)
        data=report(sheet(cash("x",2024,40,20,50,100,80),cash("x",2025,90,35,65,161,96)),include_rows=True)
        item=next(x for x in data["insights"] if x["kind"]=="cash_bridge")
        self.assertFalse(item["automatic"])
        self.assertEqual(item["input_day"],"2024-12-31")
        self.assertEqual(item["observations"],1)
        self.assertEqual(item["target"],"r4100")
        proof=data["rows"][0]["evidence"][item["id"]]
        self.assertEqual({k:Decimal(v) for k,v in proof["components"].items()},
                         {"r2400":90,"r1210":-15,"r1230":-61,"r1520":16})
        self.assertEqual(Decimal(proof["from_inputs"]),30)
        self.assertEqual(Decimal(proof["unexplained"]),5)
        self.assertEqual(proof["largest_driver"],"r1230")
        self.assertEqual(data["coverage"]["different"],0)
        for override in [{"unit":"millions"},{"imputed":"1"},{"totals_adjustment":"1"},{"date":"2023-12-31"}]:
            bad=report(sheet({**cash("x",2024,40,20,50,100,80),**override},cash("x",2025,90,35,65,161,96)))
            self.assertFalse(any(x["kind"]=="cash_bridge" for x in bad["insights"]))
