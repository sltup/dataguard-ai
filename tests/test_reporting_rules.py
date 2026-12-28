"""Independent accounting regimes may share an economic property, never a set of operands."""
from decimal import Decimal
import unittest

DAY="2025-12-31"


class Reconciliations(unittest.TestCase):
    def test_both_regimes_have_independent_versions_public_sources_and_complete_examples(self):
        from dataguard import reporting_rules as r
        self.assertEqual(len(r.RULES),12)
        for key,rule in r.RULES.items():
            with self.subTest(key=key):
                self.assertEqual(key.split(".")[0],rule.standard)
                self.assertTrue(rule.source.url.startswith("https://www.consultant.ru/document/"))
                self.assertIn("Минфина",rule.source.order)
                self.assertTrue(rule.clause)
                self.assertEqual(r.select(rule.standard,"commercial",key,DAY),rule)
                for standard,org,day in [("ifrs_ru" if rule.standard=="rsbu" else "rsbu","commercial",DAY),
                    (rule.standard,"budget",DAY),(rule.standard,"commercial","2024-12-31"),
                    (rule.standard,"commercial","2027-12-31"),(rule.standard,"commercial","2026-03-31")]:
                    with self.assertRaises(ValueError):
                        r.select(standard,org,key,day)
                a=r.example(key)
                b=r.example(key,changed=True)
                self.assertEqual(a["reporting_standard"],"РСБУ" if rule.standard=="rsbu" else "МСФО РФ")
                self.assertTrue(set(rule.fields)<=a.keys())
                self.assertEqual([k for k in a if b[k]!=a[k]],[rule.fields[0]])
                self.assertEqual(r.assess(rule,a),"within")
                self.assertEqual(r.assess(rule,b),"outside")
                self.assertEqual(r.assess(rule,dict(a,**{rule.fields[0]:None})),"missing")
                self.assertEqual(r.assess(rule,dict(a,**{rule.fields[0]:"NaN"})),"invalid")
                self.assertEqual(r.assess(rule,dict(a,**{rule.fields[0]:str(Decimal(a[rule.fields[0]])+1)})),"rounding")
                self.assertEqual(r.assess(rule,dict(a,**{rule.fields[0]:str(Decimal(a[rule.fields[0]])-1)})),"rounding")
                result=r.evaluate([a],rule,DAY)
                self.assertEqual(result["status"],"pass")
                self.assertEqual(r.evaluate([b],rule,DAY,baseline=result["baseline"])["status"],"breach")

    def test_shared_lower_of_cost_or_nrv_only_on_a_confirmed_method(self):
        from dataguard import reporting_rules as r
        for key in ("rsbu.inventory","ifrs_ru.inventory"):
            rule=r.RULES[key]
            row=dict(r.example(key),carrying_amount="870.00",cost="1000",nrv="870")
            self.assertEqual(r.assess(rule,row),"within")
            self.assertEqual(r.assess(rule,dict(row,cost="850",carrying_amount="850")),"within")
            self.assertEqual(r.assess(rule,dict(row,nrv="870.00000000000001")),"outside")
            self.assertEqual(r.assess(rule,dict(row,nrv="-2")),"review")
            for method in ("simplified","retail","fair_value","trader","not lower_cost_nrv","",None):
                optout=dict(row,measurement=method)
                self.assertIn(r.assess(rule,optout),("missing","review"))
                result=r.evaluate([optout],rule,DAY)
                self.assertEqual(result["status"],"unknown")
                self.assertEqual(result["breaches"],0)
        reserve=r.RULES["rsbu.inventory_reserve"]
        no_loss=dict(r.example("rsbu.inventory_reserve"),cost=800,nrv=890,reserve=0)
        self.assertEqual(r.assess(reserve,no_loss),"within")
        self.assertEqual(r.assess(reserve,dict(no_loss,reserve=-90)),"invalid")
        self.assertEqual(r.assess(reserve,dict(no_loss,nrv=775,reserve=25)),"within")

    def test_real_consolidated_cash_flow_cannot_be_substituted_with_statutory_codes(self):
        from dataguard import reporting_rules as r
        rule=r.RULES["ifrs_ru.cash_flow"]
        values=dict(cash_opening=109776,operating_net=274431,investing_net=-321939,
                    financing_net=15927,fx_effect=-229,cash_closing=77966)
        row=dict(r.example("ifrs_ru.cash_flow"),**values)
        self.assertEqual(r.assess(rule,row),"within")
        self.assertEqual(r.assess(rule,dict(row,fx_effect=0)),"outside")
        self.assertEqual(r.assess(rule,dict(row,fx_effect=None)),"missing")
        self.assertEqual(r.assess(rule,dict(r4450=109776,r4500=77966)),"missing")
        self.assertEqual(r.assess(rule,dict(row,reporting_standard="РСБУ")),"invalid")
        restated=dict(row,cash_opening=75810,operating_net=158959,investing_net=-176029,
                      financing_net=50144,fx_effect=892,cash_closing=109776)
        self.assertEqual(r.assess(rule,restated),"within")
        self.assertEqual(r.assess(rule,dict(restated,cash_opening=73752)),"outside")

    def test_reconciliation_permits_a_documented_difference_but_does_not_invent_an_adjustment(self):
        from dataguard import reporting_rules as r
        key="ifrs_ru.cash_composition"
        rule=r.RULES[key]
        row=dict(r.example(key),position_cash=3000,other_equivalents=200,
                 excluded_cash=300,qualifying_overdraft=50,cash_closing=2850)
        self.assertEqual(r.assess(rule,row),"within")
        self.assertEqual(r.assess(rule,dict(row,qualifying_overdraft=None)),"missing")
        self.assertEqual(r.assess(rule,dict(row,qualifying_overdraft=-50,cash_closing=2950)),"invalid")
        self.assertEqual(r.assess(rule,dict(row,measurement="unconfirmed")),"review")
        self.assertEqual(r.assess(rule,dict(row,cash_closing=3000)),"outside")
        self.assertEqual(r.assess(rule,dict(row,excluded_cash=3500)),"review")

    def test_ias36_does_not_require_both_values_in_all_circumstances(self):
        from dataguard import reporting_rules as r
        key="ifrs_ru.recoverable"
        rule=r.RULES[key]
        example=dict(r.example(key),value_in_use=3000,fair_value_less_costs=3200,recoverable=3200)
        self.assertEqual(r.assess(rule,example),"within")
        self.assertEqual(r.assess(rule,dict(example,recoverable=3000)),"outside")
        self.assertEqual(r.assess(rule,dict(example,fair_value_less_costs=None)),"review")
        self.assertEqual(r.assess(rule,dict(example,value_in_use=None,fair_value_less_costs=None)),"missing")

    def test_no_cancellation_across_groups_or_mixed_periods_and_broken_lineage(self):
        from dataguard import reporting_rules as r
        key="ifrs_ru.loss_allowance"
        rule=r.RULES[key]
        base=r.example(key)
        other=dict(base,loss_bucket="lifetime_sicr")
        self.assertNotEqual(base["loss_bucket"],other["loss_bucket"])
        n=int(base["allowance_closing"])
        out=r.evaluate([dict(base,allowance_closing=n+1),dict(other,allowance_closing=n-1)],rule,DAY)
        self.assertEqual((out["rounding"],out["differences"],out["breaches"]),(2,0,2))
        baseline=out["baseline"]
        self.assertEqual(r.evaluate([other,base],rule,DAY,baseline=baseline)["status"],"pass")
        bad=[dict(base,period_start="2024-01-01"),dict(base,perimeter=""),dict(base,currency=None),
             dict(base,version=""),dict(base,entity_id=None),dict(base,unit=None),dict(base,loss_bucket="all"),
             dict(base,reporting_standard="РСБУ"),dict(base,date="2025-02-29")]
        for row in bad:
            with self.subTest(kind=row):
                state=r.evaluate([row],rule,DAY)
                self.assertTrue(state["incomplete"])
                self.assertFalse(state["breaches"])
        for items in ([base],[base,base],[base,dict(other,version="another")],
                      [base,dict(other,unit="rubles")],[base,dict(other,perimeter="separate")]):
            answer=r.evaluate(items,rule,DAY,baseline=baseline)
            self.assertEqual(answer["status"],"unknown")
            self.assertTrue(answer["incomplete"])
            self.assertNotIn(base["entity_id"],str(answer))
