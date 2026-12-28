"""An invariant depends on an edition and comparable measurements, never on a lucky pair of cells."""
from decimal import Decimal
import unittest


class StatementLinks(unittest.TestCase):
    def setUp(self):
        from dataguard import statement_links as links
        self.links=links

    def check(self, key, values, previous=None, year=2025):
        link=self.links.for_year(year)[key]
        return self.links.assess(link,values,previous)

    def test_cash_components_include_exchange_effect_and_no_implied_zero(self):
        values={"1250":"256.50","4500":"256,5","4450":"230.00","4400":"30.00","4490":"-3.50"}
        self.assertEqual(self.check("cash.composition",values),"matched")
        self.assertEqual(self.check("cash.movement",values),"matched")
        self.assertEqual(self.check("cash.movement",{**values,"4500":260}),"different")
        self.assertEqual(self.check("cash.movement",{**values,"4490":None}),"missing")
        self.assertEqual(self.check("cash.composition",{"1250":0,"4500":"0"}),"zero")
        self.assertEqual(self.check("cash.composition",{"1250":0,"4500":"1"}),"one_unit")
        for bad in (True,False,"NaN","Inf",["256.5"],"1e5","-",{}):
            self.assertEqual(self.check("cash.composition",{**values,"1250":bad}),"invalid")
        self.assertEqual(self.check("cash.composition",{"1250":Decimal("256.4999"),"4500":256.5}),"different")

    def test_profit_switches_to_a_signed_total_without_guessing_the_other_edition(self):
        for y in (2014,2024):
            self.assertNotIn("profit.signed",self.links.for_year(y))
            self.assertEqual(self.check("profit.increase",{"2400":23,"3311":23},year=y),"matched")
            self.assertEqual(self.check("profit.loss",{"2400":23,"3311":23},year=y),"outside")
            self.assertEqual(self.check("profit.increase",{"2400":-9,"3321":-9},year=y),"outside")
            self.assertEqual(self.check("profit.loss",{"2400":-9,"3321":-9},year=y),"matched")
            self.assertEqual(self.check("profit.loss",{"2400":-9,"3321":9},year=y),"scope")
            self.assertEqual(self.check("profit.increase",{"2400":23,"3311":23,"3321":-1},year=y),"scope")
        for y in (2025,2026):
            self.assertNotIn("profit.loss",self.links.for_year(y))
            self.assertEqual(self.check("profit.signed",{"2400":-9,"3311":-9},year=y),"matched")
            self.assertEqual(self.check("profit.signed",{"2400":-9,"3321":-9},year=y),"scope")
            self.assertEqual(self.check("profit.signed",{"2400":12,"3311":8,"3321":0},year=y),"different")

    def test_capital_before_and_after_correction_decouple_continuity_and_movements(self):
        base={"1300":995,"3300":995,"3200":960,"3210":-15,"3220":3,"3201":948,
              "3100":865,"3110":40,"3120":-13,"3101":892}
        self.assertEqual(self.check("equity.composition",base),"matched")
        self.assertEqual(self.check("equity.continuity",base,{"3300":960}),"matched")
        self.assertEqual(self.check("equity.continuity",base,{"3300":948}),"different")
        self.assertEqual(self.check("equity.restated",base),"matched")
        self.assertEqual(self.check("equity.earlier",base),"matched")
        self.assertEqual(self.check("equity.restated",{**base,"3201":960}),"different")
        self.assertEqual(self.check("equity.restated",{**base,"3210":None}),"missing")
        self.assertNotIn("equity.restated",self.links.for_year(2024))
        self.assertEqual(self.check("equity.continuity",base),"prior_missing")

    def test_targeted_funding_cannot_mix_signed_and_absolute_spending(self):
        row={"6100":125,"6200":250,"6300":-190,"6400":185}
        self.assertEqual(self.check("funds.movement",row),"matched")
        self.assertEqual(self.check("funds.movement",{**row,"6300":190,"6400":565}),"scope")
        self.assertEqual(self.check("funds.movement",{**row,"6300":0,"6400":375}),"matched")
        self.assertEqual(self.check("funds.continuity",row,{"6400":125}),"matched")
        self.assertEqual(self.check("funds.continuity",row,{"6400":126}),"one_unit")
        self.assertEqual(self.check("funds.continuity",row,{}),"missing")

    def test_every_configuration_has_a_working_pair_an_explanation_and_a_time_boundary(self):
        seen=set()
        for year in (2012,2024,2025,2026):
            for key,link in self.links.for_year(year).items():
                with self.subTest(key=key):
                    self.assertTrue(link.title and link.english and link.review and link.source.startswith("https://"))
                    values,prior=self.links.example(link)
                    self.assertEqual(self.check(key,values,prior,year),"matched")
                    self.assertEqual(self.check(key,{**values,link.left:values[link.left]+4},prior,year),"different")
                    self.assertEqual(self.check(key,{**values,link.left:None},prior,year),"missing")
                    if link.previous:
                        self.assertEqual(self.check(key,values,None,year),"prior_missing")
                    seen.add(key)
        self.assertEqual(seen,set(self.links.LINKS))
        self.assertGreaterEqual(len(seen),12)
        for year in (2011,2027,True,"2025"):
            with self.assertRaises(ValueError):
                self.links.for_year(year)
