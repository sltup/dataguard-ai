"""Numerical examples calculated independently from the reporting fixture generator."""
import json
import unittest
from decimal import Decimal as D

from dataguard import basel_examples as demo, basel_monitor as bm


class Scenarios(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cards = {v["code"]:v for v in bm.catalogue()[0].values()}

    def check(self, code, expected, **changes):
        card = self.cards[code]
        sample = dict(demo.sample(card),**changes)
        actual = bm.evaluate(card,[sample],sample["date"])
        self.assertEqual(actual["status"],expected,(code,actual["detail"]))

    def test_explicit_supervisory_and_scope_requirements(self):
        for changes in (dict(option_available=0),dict(all_portfolio=0),dict(hedges_recognised=1),
                        dict(notional_eur_bn="100.0001"),dict(notional_eur_bn=-1)):
            self.check("RBC20-B00053-1","unknown",**changes)
        self.check("RBC20-B00053-1","pass",notional_eur_bn=100,RWA_CCR=19,reported=19)
        self.check("RBC20-B00041-1","unknown",imm_approved=0)
        self.check("OPE25-B00024-2","unknown",BI="1.00001")
        self.check("OPE25-B00024-1","unknown",standard_bucket1=0)
        self.check("DIS40-B00053.2-1","unknown",cr2_includes_off_balance=None)
        self.check("fixed_ilm","unknown",fixed_by_supervisor=0)
        self.check("short_default","unknown",years_available=5)
        self.check("short_default","unknown",supervisory_exception=1)
        self.check("short_default","pass",years_available=0,reported="0.27")
        self.check("ilm_direction","pass",loss_component=1,bic=2,reported=-1)
        self.check("fallback_rw","unknown",sec_irba=1)
        self.check("stable_rate","breach",reported=3)
        self.check("stable_rate","pass",reported=3,reduced_rate_confirmed=1)
        self.check("unstable_rate","breach",national_rate_pct=9,reported=9)

    def test_signed_changes_require_existing_prices_and_prescribed_shock(self):
        self.check("sensitivity_crypto","pass",value_shocked=12,reported=200)
        self.check("sensitivity_fx","unknown",factor_shocked="100.0100")
        self.check("sensitivity_spread","unknown",prices_verified=0)
        self.check("sensitivity_repo","pass",factor_base="-0.0001",factor_shocked="0",reported=200)
        self.check("cvr_up","pass",reported="0.2")
        self.check("cvr_down","pass",reported="0.2")
        self.check("cvr_down","unknown",delta="[2]")

    def test_matrix_checks_include_both_off_diagonal_terms_and_exclude_negative_pairs(self):
        a="[1,0.5,0.5,1]"
        self.check("crypto_bucket","pass",weighted_sensitivities="[3,-3]",correlations=a,reported=3)
        self.check("delta_bucket","pass",weighted_sensitivities="[3,-3]",correlations=a,reported=3)
        self.check("curvature_up","pass",curvature="[-3,-4]",correlations=a,reported=0)
        for x in ("[1,0.2,0.5,1]","[1,2,2,1]","[1,1,1]","[1,0,0,0]"):
            self.check("delta_bucket","unknown",correlations=x)
        self.check("delta_bucket","unknown",correlations_verified=0)
        self.check("cva_bucket","pass",weighted_sensitivities="[0,0]",weighted_hedges="[30,40]",reported=5)
        self.check("cva_portfolio","unknown",m_cva=2,multiplier_approved=0)
        self.check("cva_portfolio","pass",m_cva=2,multiplier_approved=1,reported=10)
        self.check("delta_portfolio","pass",bucket_sums="[8,-9]",correlations="[1,1,1,1]",reported=1)
        self.check("curvature_choice","pass",cvr_up="[3,4]",cvr_down="[4,3]",reported=0)
        self.check("curvature_choice","pass",cvr_up="[3,4]",cvr_down="[4,2]",reported=1)

    def test_credit_maturity_and_haircuts(self):
        self.check("effective_maturity","pass",reported=3)
        self.check("effective_maturity","pass",expected_exposure="[1,1,9]",reported=5)
        self.check("effective_maturity","pass",expected_exposure="[2,1,1]",reported="1.5")
        self.check("effective_maturity","unknown",times_years="[0.1,0.5,1.9]")
        self.check("effective_maturity","unknown",alternate_duration=1)
        self.check("sft_floor","pass",reported=1)
        self.check("sft_floor","pass",borrowed="[104.99999]",reported=0)
        self.check("sft_floor","unknown",lent="[0,0]")
        self.check("ead_ulf","pass",reported=15)
        self.check("ead_ulf","unknown",credit_limit=10)
        self.check("ead_ulf","unknown",stable_region=0)
        self.check("ead_lf","pass",reported=16)
        self.check("ead_bf","pass",reported=12)
        self.check("ead_auf","pass",reported=14)

    def test_ranks_and_distributions_and_ima_aggregation(self):
        self.check("spearman","pass",rtpl=json.dumps(list(reversed(range(250)))),reported=-1)
        self.check("spearman","unknown",rtpl=json.dumps([4]*250))
        self.check("ks","pass",reported="0.1")
        self.check("ks","pass",rtpl=json.dumps([0]*250),hpl=json.dumps([1]*250),reported=1)
        self.check("ks","unknown",rtpl=json.dumps(list(range(249))))
        self.check("ks","unknown",same_trading_days=0)
        self.check("pla_weight","pass",reported="0.1")
        self.check("pla_weight","pass",desk_approved="[0,1,1]",reported="0.5")
        self.check("pla_weight","unknown",desk_approved="[0,0,1]")
        self.check("es_horizons","pass",es_portfolio=3,es_subsets="[4,0,0,0]",reported=5)
        self.check("es_horizons","pass",es_portfolio=5,es_subsets="[0,0,0,2]",reported=7)
        self.check("es_horizons","unknown",nested_sets=0)

    def test_interest_scenarios_and_table_links(self):
        self.check("parallel_shock","pass",reported=-200)
        self.check("short_shock","unknown",decay=3)
        self.check("long_shock","pass",midpoint_years=0,reported=0)
        self.check("eve_losses","pass",reported=125)
        self.check("eve_losses","unknown",parallel_up="[34]")
        self.check("eve_losses","unknown",default_aggregation=0)
        self.check("shock_percentile","pass",reported=6)
        self.check("shock_percentile","unknown",observation_count=100)
        self.check("shock_percentile","unknown",interpolation="guess")
        self.check("km_ov1","breach",reported=0)
        self.check("cr4_cr5","pass",reported=30)
        self.check("ov_cr6","pass",reported=600)
        self.check("ov_cr6","unknown",same_scope=0)

    def test_output_must_be_a_finite_number(self):
        for value in (True,float("nan"),D("Infinity"),"1e100000","1.0000000000001",None):
            self.check("km_cc1","unknown",reported=value)
