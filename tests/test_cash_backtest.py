"""Blind years and entities for profitability / working capital hypotheses. Counts only outside SQL."""
import json
from pathlib import Path
import tempfile
import unittest
import hashlib
from unittest.mock import patch

import duckdb
import numpy as np
from dataguard import cash_backtest as cb


class CashProxy(unittest.TestCase):
    def series(self,mode="bridge"):
        rng=np.random.default_rng(2160)
        data={}
        for year in range(2020,2026):
            x=rng.normal(size=(600,3))*.11
            if mode=="duplicate":
                x[:,2]=x[:,1]
            y=x@np.array([.88,1.3,.52])+.03+rng.normal(scale=.008,size=len(x))
            if mode=="random": y=rng.normal(size=len(x))
            if mode=="reverse" and year==2025:y=-y
            y[::40]+=9
            data[year]=np.column_stack([np.arange(len(x))%10,x,y])
        return data

    def test_blind_validation_by_firm_and_year_with_a_constant_and_a_single_driver_control(self):
        frames=self.series()
        result=cb.validate(frames)
        self.assertEqual(result["fit_years"],[2020,2021,2022,2023])
        self.assertEqual(result["calibration_year"],2024)
        self.assertEqual(result["test_year"],2025)
        self.assertEqual(result["train"],4*360)
        self.assertEqual(result["calibration"],120)
        self.assertEqual(result["test"],120)
        self.assertTrue(result["generalizes"])
        self.assertLess(result["scores"]["robust"]["median_abs"],.025)
        self.assertGreater(result["scores"]["single"]["median_abs"],result["scores"]["robust"]["median_abs"])
        self.assertLess(result["scores"]["robust"]["median_abs"],result["scores"]["shuffled"]["median_abs"])
        self.assertEqual(set(result["weights"]),{"intercept","inventory","receivables","payables"})
        self.assertAlmostEqual(result["weights"]["receivables"],1.3,delta=.03)
        self.assertFalse(result["automatic"])
        self.assertFalse(result["unstable_weights"])
        before=result["weights"]
        frames[2025][:,4]=99
        shifted=cb.validate(frames)
        self.assertEqual(shifted["weights"],before)
        self.assertEqual(shifted["cutoff"],result["cutoff"])
        self.assertFalse(shifted["generalizes"])
        self.assertEqual(shifted["outside"],shifted["test"])

    def test_abstain_on_spurious_relationships_singular_design_and_future_regime_shift(self):
        self.assertFalse(cb.validate(self.series("random"))["generalizes"])
        self.assertFalse(cb.validate(self.series("reverse"))["generalizes"])
        repeated=cb.validate(self.series("duplicate"))
        self.assertTrue(repeated["unstable_weights"])
        self.assertFalse(repeated["generalizes"])
        data=self.series()
        data[2024]=data[2024][:8]
        self.assertEqual(cb.validate(data)["status"],"insufficient")
        data=self.series()
        data[2024][0,3]=np.nan
        with self.assertRaises(ValueError):
            cb.validate(data)

    def test_disjoint_groups_and_time_guard_prevent_leakage(self):
        a=self.series()
        base=cb.validate(a)
        for year,rows in a.items():
            bucket=rows[:,0]
            outside=bucket>=6 if year<=2023 else (bucket<6)|(bucket>=8) if year==2024 else bucket<8
            rows[outside,1:]*=-120
        self.assertEqual(cb.validate(a),base)
        self.assertNotIn("rows",json.dumps(base))


class LocalPublicReports(unittest.TestCase):
    def test_sql_computes_signed_movements_only_for_complete_adjoining_unique_unadjusted_pairs(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            db=duckdb.connect(config={"threads":1})
            self.addCleanup(db.close)
            db.execute("""CREATE TABLE data(inn VARCHAR,ogrn VARCHAR,filed INTEGER,imputed INTEGER,simplified INTEGER,
              financial INTEGER,totals_adjustment INTEGER,line_1210 DOUBLE,line_1230 DOUBLE,line_1520 DOUBLE,
              line_2110 DOUBLE,line_2400 DOUBLE,line_4100 DOUBLE)""")
            def rec(i,a=0,b=1,f=0,dup=0,x=15,y=25):
                return ("subject-"+str(i),"org-"+str(i),b,0,0,f,a,x,160.,96.,100.,90.,y)
            for year in (2023,2024):
                db.execute("DELETE FROM data")
                if year==2023:
                    rows=[rec(i,x=50.) for i in range(10) if i!=7]+[rec(4,x=50.)]
                else:
                    rows=[rec(0),rec(1,a=1),rec(2,a=None),rec(3,b=0),rec(4),rec(5,f=1),
                          rec(6,x=None),rec(7),rec(8,x=float("inf")),rec(9),rec(9)]
                db.executemany("INSERT INTO data VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",rows)
                db.execute("COPY data TO ? (FORMAT PARQUET)",[str(root/f"{year}.parquet")])
            sample,counts=cb.pairs(db,root/"2024.parquet",root/"2023.parquet")
            self.assertEqual(sample.shape,(1,5))
            stable=int(hashlib.sha256(b"rfsd-v1:9:subject-0:org-0").hexdigest()[:8],16)%10
            self.assertEqual(sample[0,0],stable)
            np.testing.assert_allclose(sample[0,1:],[.35,0,0,-.65])
            self.assertEqual(counts["usable"],1)
            # Ten distinct IDs minus a non-filing and a financial firm. The repeated ID is one group.
            self.assertEqual(counts["current"],8)
            self.assertEqual(counts["ambiguous_current"],1)
            self.assertEqual(counts["ambiguous_prior"],1)
            self.assertEqual(counts["provider_adjustment_or_unknown"],2)
            self.assertEqual(counts["incomplete"],2)
            self.assertEqual(counts["no_prior"],1)
            self.assertNotIn("subject",json.dumps(counts))
            self.assertNotIn("org-",json.dumps(counts))
            self.assertEqual(sum(v for k,v in counts.items() if k!="current"),counts["current"])

    def test_each_local_partition_must_pass_hash_verification(self):
        with patch.object(cb.archive,"verified",side_effect=ValueError("Invalid source")) as call:
            with self.assertRaises(ValueError):
                cb.run([2019,2020,2021,2022,2023])
            self.assertTrue(call.called)
        with self.assertRaises(ValueError):
            cb.run([2020,2022,2023,2024])
