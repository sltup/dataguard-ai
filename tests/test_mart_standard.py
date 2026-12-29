"""A reportable mart needs a business date and a key. Support tables are allowed in the sandbox."""
from datetime import date, datetime, timezone
import unittest

from dataguard import mart_standard as standard

D="2025-12-31"
TS="2026-01-03T00:00:00+00:00"
CLOCK=["date","valid_from","valid_to","recorded_at","superseded_at"]


class Standard(unittest.TestCase):
    def test_strict_minimum_accepts_simple_pair_and_flags_ambiguous_names_without_guessing(self):
        for d,k in [("Дата","Договор"),("report_date","client_id"),("Дата операции","Номер платежа")]:
            result=standard.assess([d,k,"Сумма"],[(D,"case-a",100),("01.01.2026","case-a",100)])
            self.assertEqual((result["status"],result["date"],result["keys"]),("ready",d,[k]))
            self.assertEqual(result["missing_history"],CLOCK[1:])
            self.assertFalse(result["history"])
            self.assertNotIn("case-a",str(result))
        unknown=standard.assess(["recorded_at","amount","region"],[(TS,45,"x")])
        self.assertEqual(unknown["status"],"missing")
        self.assertIsNone(unknown["date"])
        self.assertFalse(unknown["keys"])
        two=standard.assess(["payment_date","value_date","reference"],[(D,D,"x")])
        self.assertEqual(two["status"],"missing")
        self.assertIsNone(two["date"])
        self.assertEqual(two["date_options"],["payment_date","value_date"])

    def test_business_date_preferred_to_invoice_or_ingestion_clock(self):
        result=standard.assess(["date","Дата оплаты","recorded_at","contract_id","client_id"],[(D,D,TS,2,3)])
        self.assertEqual(result["date"],"date")
        self.assertEqual(result["keys"],["contract_id"])
        self.assertFalse(result["history"])

    def test_explicit_composite_across_dates_counts_duplicates_missing_and_invalid_intervals(self):
        grain=standard.Grain(date="cut",keys=["order","line"])
        rows=[(D,"p",1),(D,"p",1),(D,"p",2),("2025-12-30","p",1),("bad","p",1),(D," ",1)]
        out=standard.assess(["cut","order","line"],rows,grain)
        self.assertEqual(out["status"],"review")
        self.assertEqual([out[s] for s in ("invalid_dates","incomplete_keys","duplicates","usable")],[1,1,1,4])
        self.assertEqual(standard.assess(["cut","order","line"],rows[2:4],grain)["status"],"ready")
        self.assertEqual(standard.assess(["cut","order","line"],rows[4:],grain)["status"],"missing")
        for keys in [["cut"],["order","order"],["fake"]]:
            with self.assertRaises(ValueError):
                standard.assess(["cut","order","line"],rows,standard.Grain(date="cut",keys=keys))

    def test_history_checks_actual_half_open_windows_including_as_of_and_nonoverlapping_revisions(self):
        headers=["entity_id"]+CLOCK
        a=("t",D,D,None,TS,"2026-01-04T00:00:00Z")
        b=("t",D,D,None,"2026-01-04T00:00:00Z",None)
        ok=standard.assess(headers,[a,b])
        self.assertTrue(ok["history"])
        self.assertEqual(ok["duplicates"],0)
        self.assertEqual(ok["status"],"ready")
        for bad in [("t",D,D,D,TS,None),("t",D,None,None,TS,None),("t",D,D,None,TS,TS),
                    ("t",D,D,None,None,None),("t",D,D,None,"2026-01-01",None)]:
            v=standard.assess(headers,[bad])
            self.assertFalse(v["history"])
            self.assertEqual(v["invalid_history"],1)
        overlap=standard.assess(headers,[a,("t",D,D,None,"2026-01-03T12:00:00Z",None)])
        self.assertFalse(overlap["history"])
        self.assertEqual(overlap["duplicates"],1)
        self.assertEqual(overlap["status"],"review")
        typed=standard.assess(headers,[("t",date(2025,12,31),date(2025,1,1),None,datetime.now(timezone.utc),None)])
        self.assertTrue(typed["history"])

    def test_bad_values_and_keys_do_not_distort_other_accounts_or_evidence(self):
        state=standard.assess(["id","date"],[(0,D),("01",D),(None,D),("","31.02.2025")])
        self.assertEqual(state["usable"],2)
        self.assertEqual(state["incomplete_keys"],2)
        self.assertEqual(state["invalid_dates"],1)
        self.assertNotIn("31.02",str(state))
