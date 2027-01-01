"""Both reference examples and deliberately incorrect reports. No customer data."""
import json
from collections import Counter
from decimal import Decimal as D
from pathlib import Path
import tempfile
import unittest

from dataguard import basel, basel_arithmetic as ar, basel_edition as edition, basel_examples as demo
from dataguard import basel_monitor as bm, basel_math, regulatory_monitor as monitor, internal_calculations
from dataguard.excel_source import import_csv
from dataguard.control_examples import spreadsheet


class BaselContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cards,cls.programs,cls.matrix=bm.catalogue()
        cls.by_code = {c['code']:c for c in cls.cards.values()}

    def check(self,code,**changes):
        c=self.by_code[code]
        row=dict(demo.sample(c),**changes)
        return bm.evaluate(c,[row],row['date'])

    def test_every_registered_expression_reconciles_then_detects_change_and_missing_result(self):
        self.assertEqual(len(self.matrix),408)
        self.assertEqual(len(self.cards),len(self.programs)+len(bm.METRICS))
        self.assertEqual(len(self.programs),sum(len(s['keys']) for s in self.matrix))
        self.assertFalse(any(c["keys"] for c in self.matrix if c["reason"]=="conflicting_sources"))
        for key,c in self.cards.items():
            with self.subTest(key=key):
                row=demo.sample(c)
                spec=monitor.plan(key,row['date'])
                self.assertTrue(monitor.current(spec))
                self.assertEqual(set(row),set(spec["method"]["fields"]))
                base=bm.evaluate(c,[row],row["date"])
                self.assertIn(base["status"],["pass","review"])
                fail=bm.evaluate(c,[demo.changed(c,row)],row["date"])
                self.assertEqual(fail["status"],"breach")
                self.assertEqual(fail["signals"],["basel_advisory"])
                self.assertEqual(base["baseline"],fail["baseline"])
                self.assertTrue(bm.evaluate(c,[dict(row,reported=None)],row["date"])["incomplete"])

    def test_actual_floor_schedule_national_discretion_and_decimal_boundaries(self):
        self.assertEqual(self.check("floor",reported="130",date="2026-06-30")["status"],"pass")
        self.assertEqual(self.check("floor",reported="140")["status"],"pass")
        self.assertEqual(self.check("floor",RWA_pre=100,reported=125,cap_authorised=1)["status"],"pass")
        self.assertEqual(self.check("floor",RWA_pre=100,reported=125,cap_authorised=0)["status"],"breach")
        self.assertEqual(self.check("floor",cap_authorised=None)["status"],"unknown")
        for value,minimum in (("4.5",100),("5.125",100),("5.125001",80),("5.75",80),
                              ("5.7501",60),("6.375",60),("6.376",40),("7",40),("7.001",0)):
            self.assertEqual(self.check("conserve",eligible_cet1_pct=value,reported=minimum)["status"],"pass")
            if minimum:
                self.assertEqual(self.check("conserve",eligible_cet1_pct=value,reported=minimum-1)["status"],"breach")
        self.assertEqual(self.check("conserve",eligible_cet1_pct="4.49")["status"],"unknown")
        self.assertEqual(self.check("conserve",other_buffers=1)["status"],"unknown")

    def test_losses_annual_absolute_values_and_eligibility(self):
        self.assertEqual(self.check("operational",loss_policy="bucket1",BI=1,reported="0.12")["status"],"pass")
        self.assertEqual(self.check("operational",loss_policy="fixed",BI=31,supervisory_decision=1,
                                    reported="4.65")["status"],"pass")
        self.assertEqual(self.check("operational",loss_policy="fixed",supervisory_decision=0)["status"],"unknown")
        self.assertEqual(self.check("operational",loss_policy="standard",losses="[1,2,3,4,5]")["status"],"unknown")
        self.assertEqual(self.check("operational",loss_policy="initial",first_application=1,
                                    losses="[0.018,0.018,0.018,0.018,0.018]",reported="0.27")["status"],"pass")
        self.assertEqual(self.check("operational",loss_policy="short_history",supervisory_decision=1,
                                    losses="[0.0001,0.001]")["status"],"unknown")
        self.assertEqual(self.check("operational",quality_confirmed=0)["status"],"unknown")
        self.assertEqual(self.check("OPE25-005-1",reported=60)["status"],"pass")
        self.assertEqual(self.check("OPE25-005-1",reported=0)["status"],"breach")
        self.assertEqual(self.check("OPE25-005-1",NetPL_banking="[0,0]")["status"],"unknown")
        self.assertEqual(self.check("OPE25-005-1",unit="millions")["status"],"unknown")

    def test_gsib_year_end_six_shocks_liquidity_and_market_boundaries(self):
        self.assertEqual(self.check("submission",prior_exposure=350,reported=0)["status"],"pass")
        self.assertEqual(self.check("submission",prior_exposure=350,prior_gsib=1,reported=1)["status"],"pass")
        self.assertEqual(self.check("submission",prior_exposure="350.0001",reported=0)["status"],"breach")
        self.assertEqual(self.check("submission",previous_year=2025)["status"],"unknown")
        self.assertEqual(self.check("limit",reported=151)["status"],"breach")
        self.assertEqual(self.check("limit",reported=250,counterparty_gsib=0)["status"],"pass")
        self.assertEqual(self.check("limit",exempt=1)["status"],"unknown")
        self.assertEqual(self.check("lcr",reported=120)["status"],"pass")
        self.assertEqual(self.check("lcr",outflows_30d=0)["status"],"unknown")
        self.assertEqual(self.check("eve",eve_declines="[0,151,1,1,1,1]",reported="15.1")["status"],"review")
        self.assertEqual(self.check("eve",eve_declines="[0,151,1,1,1]")["status"],"unknown")
        for a,b,n in (("0.8","0.09",1),("0.801","0.089",0),("0.70","0.12",1),
                      ("0.70","0.121",2),("0.699","0.001",2)):
            self.assertEqual(self.check("zone",rank_correlation=a,ks=b,reported=n)["status"],"pass")

    def test_new_cva_cells_need_an_exact_date_and_single_approach(self):
        for ident,approach in [("DIS51-B00039","reduced"),("DIS51-B00057","full")]:
            old="basel:bis_dis:"+ident+"-1"
            new=old+"-2027"
            older=monitor.plan(old,"2026-12-31")["method"]
            newer=monitor.plan(new,"2027-01-01")["method"]
            self.assertIn("OV1_r10_a",older["fields"])
            self.assertIn("OV1_r10_c",newer["fields"])
            self.assertNotIn("OV1_r10_a",newer["fields"])
            self.assertEqual(older["source"]["digest"],basel.PINNED)
            self.assertEqual(newer["source"]["digest"],edition.PDF)
            self.assertIn("inforce/2027",newer["source"]["url"])
            with self.assertRaises(ValueError):monitor.plan(old,"2027-01-01")
            with self.assertRaises(ValueError):monitor.plan(new,"2026-12-31")
            self.assertEqual(self.check(ident+"-1-2027",sole_cva_approach="mixed")["status"],"unknown")
            self.assertEqual(self.check(ident+"-1-2027",sole_cva_approach=approach)["status"],"pass")

    def test_scope_and_signed_movements(self):
        self.assertEqual(self.check("defaults",reported=11439)["status"],"pass")
        self.assertEqual(self.check("defaults",reported=11609,cr2_includes_off_balance=1)["status"],"pass")
        self.assertEqual(self.check("DIS40-B00053.2-1",off_balance_default=170)["status"],"unknown")
        self.assertEqual(self.check("movement",reported=11439)["status"],"pass")
        self.assertEqual(self.check("movement",written_off_signed=400)["status"],"unknown")
        self.assertEqual(self.check("tlac",reported=227152)["status"],"pass")
        self.assertEqual(self.check("tlac",reported=227151)["status"],"review")
        self.assertEqual(self.check("tlac",deductions_signed=148)["status"],"unknown")

    def test_safe_numeric_primitives_and_aligned_arrays(self):
        def calc(s,inputs):
            return ar.compile_equation(basel_math.expression(s)["tree"]).calculate(inputs)
        self.assertEqual(calc("K = sum_all(i,w[i]*x[i])",dict(w_i="[0.2,0.8]",x_i="[5,10]")),9)
        self.assertEqual(calc("P = N(G(q))",dict(q="0.5")),D("0.5"))
        for s,args in [
                ("T = sum_all(k,Q[k]*C[k])",dict(Q_k="[2,3]",C_k="[1]")),
                ("V = a/b",dict(a=3,b=0)),("V = G(x)",dict(x=0)),
                ("V = sqrt(x)",dict(x=-1)),("V = exp(x)",dict(x=101))]:
            with self.assertRaises(ar.InvalidInput):calc(s,args)
        for raw in ["[true, false]","[3,null]","[]","[[2]]","[1e999]","[NaN]",'[1,"2"]']:
            with self.assertRaises(ar.InvalidInput):ar.vector(raw)
        with self.assertRaises(ar.Unresolved):
            ar.compile_equation(["=","a",["call","b"]])

    def test_source_reference_and_replacement_forecast_are_private(self):
        key="basel:bis_rbc:floor"
        row=demo.sample(self.cards[key])
        spec=monitor.plan(key,row["date"])
        row.update(entity_id="private-entity",object_id="private-row")
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/"report.duckdb"
            def upload(rows):
                sheets=import_csv(spreadsheet(rows),path,"report")
                return dict(engine="duckdb",sheets=sheets,_sandbox_path=path)
            profile=upload([row])
            first=monitor.run(profile,"report",spec)
            self.assertEqual(first["status"],"pass")
            spec["baseline"]=first["baseline"]
            for altered in ([row,row],[dict(row,version="v2")],[dict(row,date="x")],
                            [dict(row,perimeter="other")],[dict(row,complete=0)],[dict(row,applicable=0)]):
                self.assertEqual(monitor.run(upload(altered),"report",spec)["status"],"unknown")
            changed=upload([dict(row,reported=12345678)])
            items=internal_calculations.forecast(changed,[(1,"report",json.dumps(spec))])
            self.assertEqual(items[0]["status"],"breach")
            self.assertTrue(items[0]["regulatory"])
            for secret in ("private-row","private-entity","12345678"):
                self.assertNotIn(secret,json.dumps(items))

    def test_edition_map_cannot_silently_substitute_a_different_version(self):
        self.assertEqual(len(edition.chapters()),124)
        self.assertEqual(sum(m["paragraphs"] for m in edition.chapters().values()),3460)
        self.assertIn("/2027-01-01/",edition.locator("SCO40.32"))
        self.assertTrue(edition.locator("RBC20.1").endswith("#20.1"))
        with self.assertRaises(ValueError):edition.locator("SCO40.999")
        with self.assertRaises(ValueError):edition.passages(["one page"])
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"bad.pdf"
            p.write_bytes(b"%PDF-")
            with self.assertRaises(ValueError):edition.verified_pdf(p)
            self.assertEqual(edition.search("SCO40.32",folder=Path(tmp)),[])
