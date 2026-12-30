"""Worded Basel calculations, threshold transitions and conditional alternatives."""
from decimal import Decimal
import unittest

from dataguard import basel, basel_text_math as tm


class NarrativeArithmetic(unittest.TestCase):
    def test_prose_sum_floor_and_transitional_table_are_linked_to_their_own_blocks(self):
        rows={r["id"]:r for r in tm.shipped()}
        expected={
            "RBC20-B00003":("RBC20.1","CET1/RWA >= pct(4.5)"),
            "RBC20-B00010":("RBC20.4","RWA = max(RWA_pre,Floor)"),
            "RBC20-B00011":("RBC20.4","RWA_pre = RWA_credit+RWA_market+RWA_op"),
            "RBC20-B00041":("RBC20.8","RWA_credit = max(RWA_current,RWA_stressed)"),
            "RBC90-B00010":("RBC90.2","RWA_capped = min(RWA,1.25*RWA_pre)"),
            "OPE25-B00006":("OPE25.2","RWA_op = 12.5*ORC"),
            "OPE25-B00020":("OPE25.8","LC = 15*sum_for(i,1,10,Loss[i])/10"),
            "OPE25-B00027":("OPE25.13","ORC >= BIC")}
        for key,(ref,term) in expected.items():
            self.assertIn(key,rows)
            r=rows[key]
            self.assertFalse(r["automatic"])
            self.assertEqual((r["reference"],r["signs"]),(ref,0))
            self.assertIn(term,[x["text"] for x in r["expressions"]])
        self.assertIn("min(max(BI-1,0),29)",rows["OPE25-B00013"]["expressions"][0]["text"])
        self.assertEqual(rows["RBC20-B00087"]["kind"],"illustration")
        for i,k in enumerate(("50","55","60","65","70","72.5"),4):
            record=rows[f"RBC90-B{i:05}"]
            self.assertEqual(record["page"],177)
            self.assertEqual(record["expressions"][0]["text"],f"Alpha[{i+2019}] = pct({k})")

    def test_match_boundary_and_alternative_buffer_are_kept_separate(self):
        rows={r["id"]:r for r in tm.shipped()}
        for i in range(5):
            for start,pg,kind in ((9,158,"condition"),(59,167,"illustration")):
                k=f"RBC30-B{start+i:05}"
                self.assertIn(k,rows)
                self.assertEqual((rows[k]["page"],rows[k]["kind"]),(pg,kind))
        self.assertIn("<= pct(5.125)",rows["RBC30-B00009"]["expressions"][0]["text"])
        self.assertIn("pct(5.125) < ",rows["RBC30-B00010"]["expressions"][0]["text"])
        from dataguard.basel_catalogue import lookup
        samples=[]
        self.assertFalse(lookup("Формула RBC30.18",examples=samples))
        self.assertTrue(samples and all(r["kind"]=="illustration" for r in samples))

    def test_floor_uses_observation_date_and_never_chooses_discretion_silently(self):
        from dataguard.basel_cases import output_floor
        for year,floor,unlimited in [(2023,"70","76"),(2024,"77","77"),(2025,"84","84"),
                                     (2026,"91","91"),(2027,"98","98"),(2028,"101.5","101.5")]:
            x=output_floor(f"{year}-01-01",76,140)
            self.assertEqual((x["floor"],x["uncapped"]),(Decimal(floor),Decimal(unlimited)))
            self.assertEqual(x["amount"] is None,year==2027)
        self.assertEqual(output_floor("2027-12-31",76,140,cap=True)["amount"],95)
        self.assertEqual(output_floor("2027-12-31",76,140,cap=False)["amount"],98)
        self.assertEqual(output_floor("2026-12-31",76,140,cap=True)["amount"],91)
        self.assertEqual(output_floor("2028-01-01",76,140)["amount"],Decimal("101.5"))
        for args in [("2026-02-29",76,140,None),("2022-12-31",76,140,None),("2026-01-01",76,-140,None),
                     ("2028-01-01",76,140,True),("2027-12-31",76,140,1),("2027-12-31","76e1",140,None)]:
            with self.assertRaises(ValueError):
                output_floor(*args)

    def test_marginal_slabs_and_ilm_check_loss_history_and_treat_absences_as_unknown(self):
        from dataguard.basel_cases import operational
        for bi,bic in [("1","0.12"),("1.01","0.1215"),("30","4.47"),("30.01","4.4718"),("35","5.37")]:
            r=operational(bi,["0.358"]*10)
            self.assertEqual(r["BIC"],Decimal(bic))
            self.assertEqual(r["RWA_op"],r["ORC"]*Decimal("12.5"))
        equal=operational("35",["0.358"]*10)
        self.assertEqual(equal["LC"],equal["BIC"])
        self.assertEqual(equal["ILM"],1)
        self.assertEqual(equal["RWA_op"],Decimal("67.125"))
        self.assertLess(operational("35",["0.1"]*10)["ILM"],1)
        self.assertGreater(operational("35",["0.6"]*10)["ILM"],1)
        self.assertEqual(operational("1",[])["ILM"],1)
        self.assertEqual(operational("35",[],policy="fixed")["ILM"],1)
        for losses in [[],[1]*4,["0.1"]*7]:
            self.assertIsNone(operational("35",losses)["ORC"])
        self.assertIsNone(operational("35",[1]*4,policy="transition")["ORC"])
        self.assertEqual(operational("35",["0.358"]*5,policy="transition")["ILM"],1)
        for bad in [(0,[]),(-1,[]),(35,[-1]*10),(35,[1]*11),(35,[1]*9+[None]),("35.1","12")]:
            with self.assertRaises(ValueError):
                operational(*bad)

    def test_educational_cards_are_local_and_linked_in_both_directions(self):
        from dataguard.basel_catalogue import detail,search
        self.assertTrue({"rwa-floor","bic-slabs"}<={d["id"] for d in search()["cases"]})
        for a,b in (("RBC20-B00010","RBC90-B00010"),("OPE25-B00020","OPE25-006"),
                    ("OPE25-B00006","OPE25-001")):
            for one,other in ((a,b),(b,a)):
                self.assertIn(other,{r["id"] for r in detail(one)["related"]})
                self.assertFalse(detail(one)["automatic"])
        floor=next(r for r in detail("RBC20-B00010")["cases"] if r["id"]=="rwa-floor")
        self.assertEqual(floor["rows"][floor["highlight"]][0],"2027")
