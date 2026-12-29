"""Unknown schema, genuine holdouts and ambiguous business logic in a bounded numeric search."""
import json
import random
import unittest
from test_report_map import BASE, report,sheet


def ledger(n=120,*,drift=False):
    rnd=random.Random(44)
    for i in range(n):
        gross=rnd.randrange(200,1200)
        costs=rnd.randrange(10,190)
        base=rnd.randrange(1500,2900)
        interest=rnd.randrange(20000,130000)
        days=rnd.randrange(7,91)
        apr=rnd.randrange(3,27)
        qty=rnd.randrange(8,150)
        price=rnd.randrange(125,600)
        rebate=rnd.randrange(1,21)/100
        x=rnd.randrange(40,400)
        yield dict(BASE,entity_id="org-"+str(i),aa=gross,bb=costs,cc=base,dd=base,
                   ee=round((gross-costs)/base*100,2)+(4 if drift and i%2 else 0),
                   principal=interest,rate=apr,days=days,accrual=round(interest*apr*days/36500,2),
                   volume=qty,price=price,discount=rebate,net=round(qty*price*(1-rebate),2),
                   exposure=x,pd=apr/100,lgd=rebate+.23,expected=round(x*(apr/100)*(rebate+.23),2),
                   phone=base,unused=rnd.randrange(1,999))


def discovered(result):
    return [x for x in result["insights"] if x["kind"]=="discovered"]


class Patterns(unittest.TestCase):
    def test_evidence_keeps_competing_inputs_and_never_uses_an_out_of_scope_firm(self):
        rows=list(ledger())
        rows[0]["ee"]+=3
        rows.insert(1,dict(rows[0],entity_id="other-firm",currency="EUR",ee=13))
        result=report(sheet(*rows),include_rows=True,limit=2)
        rate=next(x for x in discovered(result) if x["target"]=="s1:ee")
        self.assertEqual(rate["exceptions"],1)
        proof=result["rows"][0]["evidence"][rate["id"]]
        self.assertEqual(len(proof["alternatives"]),2)
        self.assertTrue(all(not p["matches"] for p in proof["alternatives"]))
        self.assertNotIn(rate["id"],result["rows"][1]["evidence"])
        self.assertIn("s1:dd",str(rate["models"]))
        self.assertFalse(rate["automatic"])

    def test_detected_formulas_are_evidence_for_exception_pages_only_on_explicit_request(self):
        rows=list(ledger())
        rows[0]["net"]+=5
        report1=report(sheet(*rows))
        self.assertNotIn("org-0",json.dumps(report1))
        result=report(sheet(*rows),include_rows=True,limit=2)
        card=next(x for x in discovered(result) if x["target"]=="s1:net")
        a,b=[r["evidence"][card["id"]]["alternatives"][0] for r in result["rows"]]
        self.assertFalse(a["matches"])
        self.assertTrue(b["matches"])
        self.assertAlmostEqual(float(a["residual"]),5,places=2)
        self.assertIn("calculated",a)
        self.assertIn("reported",a)

    def test_find_non_linear_formulas_and_ambiguous_alternatives_without_header_hints(self):
        rows=list(ledger())
        result=report(sheet(*rows))
        found={x["target"]:x for x in discovered(result)}
        self.assertIn("s1:ee",found)
        rate=found["s1:ee"]
        self.assertTrue(rate["ambiguous"])
        self.assertEqual({tuple(a["inputs"]) for a in rate["models"]},
                         {("s1:aa","s1:bb","s1:cc"),("s1:aa","s1:bb","s1:dd")})
        self.assertEqual(rate["models"][0]["family"],"net_rate")
        self.assertGreaterEqual(rate["validation"],18)
        self.assertEqual(rate["matched"],rate["validation"])
        self.assertEqual(rate["observations"],len(rows))
        self.assertFalse(rate["automatic"])
        self.assertLess(rate["control_fraction"],.2)
        for target,family in [("accrual","annual_365"),("net","discounted"),("expected","product")]:
            item=found["s1:"+target]
            self.assertEqual(item["models"][0]["family"],family)
            self.assertFalse(item["automatic"])
        self.assertNotIn("s1:phone",json.dumps(discovered(result)))
        self.assertNotIn("org-",json.dumps(discovered(result)))
        self.assertEqual(discovered(result),discovered(report(sheet(*reversed(rows)))))

    def test_reject_simple_sums_hidden_duplicates_noise_constant_and_leaky_identifiers(self):
        rnd=random.Random(8)
        rows=[dict(BASE,entity_id=f"org-{i}",a=i+1,b=2*i,total=3*i+1,charge=17,
                   zero=0,constant=7,noise=rnd.random(),fee=rnd.random(),tax_id=1000+i,
                   rate_pct=rnd.random()) for i in range(150)]
        self.assertEqual(discovered(report(sheet(*rows))),[])
        self.assertEqual(discovered(report(sheet(*list(ledger(15))))),[])
        repeated=[dict(row,entity_id="org-A",item_id=str(i)) for i,row in enumerate(ledger(100))]
        self.assertEqual(discovered(report(sheet(*repeated))),[])
        self.assertNotIn("s1:ee",{x["target"] for x in discovered(report(sheet(*ledger(drift=True))))})

    def test_separate_sources_missing_values_zero_denominators_and_unseen_deviations(self):
        rows=list(ledger())
        for i,row in enumerate(rows):
            if i<2:row["ee"]=None
            if i==19:row["cc"]=row["dd"]=0
            if i in (38,78):row["ee"]+=2
        a=[dict(BASE,entity_id=x["entity_id"],aa=x["aa"],bb=x["bb"]) for x in rows]
        b=[dict(BASE,entity_id=x["entity_id"],ee=x["ee"],cc=x["cc"]) for x in rows]
        result=report(sheet(*a),sheet(*b))
        rate=next(x for x in discovered(result) if x["target"]=="s2:ee")
        self.assertFalse(rate["ambiguous"])
        self.assertEqual(rate["sources"],[1,2])
        self.assertEqual(rate["observations"],117)
        self.assertEqual(rate["exceptions"],2)
        self.assertEqual(result["coverage"]["different"],0)
        self.assertFalse(rate["automatic"])

    def test_incomplete_values_never_enter_a_formula_as_zero_and_unseen_slice_is_separate(self):
        rows=list(ledger(100))
        self.assertFalse(discovered(report(sheet(*[dict(x,unit=None) for x in rows]))))
        partial=[{**x,"aa":None if i%2 else x["aa"]} for i,x in enumerate(rows)]
        self.assertNotIn("s1:ee",{x["target"] for x in discovered(report(sheet(*partial)))})
        from dataguard.report_patterns import holdout
        for row in rows:
            if holdout(row["entity_id"]):
                row["ee"]+=7
        self.assertNotIn("s1:ee",{x["target"] for x in discovered(report(sheet(*rows)))})

    def test_bounded_sampling_does_not_select_only_holdout_companies_on_large_inputs(self):
        rows=[{k:v for k,v in x.items() if k in BASE or k in ("aa","bb","cc","ee")} for x in ledger(3000)]
        a=report(sheet(*rows))
        self.assertTrue(a["discovery"]["limited"])
        self.assertGreater(a["discovery"]["train"],300)
        self.assertGreater(a["discovery"]["validation"],80)
        self.assertEqual(a["discovery"]["eligible"],3000)
        self.assertIn("s1:ee",{x["target"] for x in discovered(a)})
        self.assertEqual(a["discovery"],report(sheet(*reversed(rows)))["discovery"])

    def test_never_pool_incomparable_currencies_or_prior_and_current_versions_for_support(self):
        rows=[dict(x,currency=("RUB","CNY","EUR")[i%3],unit="thousands") for i,x in enumerate(ledger(120))]
        self.assertFalse(discovered(report(sheet(*rows))))
        rows=[dict(x,version="draft" if i%2 else "final",perimeter="separate") for i,x in enumerate(ledger(86))]
        self.assertFalse(discovered(report(sheet(*rows))))

    def test_a_result_wholly_explained_by_two_operands_is_not_a_compound_discovery(self):
        rnd=random.Random(151)
        rows=[]
        for i in range(120):
            a,b,c=rnd.uniform(.4,.96),rnd.uniform(.2,.8),rnd.uniform(1,20)
            rows.append(dict(BASE,entity_id=str(i+1),a=a,b=b,c=c,ab=a*b,expected=a*b*c))
        found=discovered(report(sheet(*rows)))
        self.assertNotIn("s1:expected",{x["target"] for x in found})
