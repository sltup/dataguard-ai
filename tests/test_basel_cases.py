"""Cross-template ambiguity and order-of-operations counterexamples."""

from decimal import Decimal
import unittest


class Investigations(unittest.TestCase):
    def test_conflicting_targets_appear_when_the_cap_changes_the_aggregate(self):
        from dataguard.basel_cases import market
        x=market("92")
        self.assertEqual((x["IMA"],x["k"],x["Surcharge"]),(80,Decimal("0.25"),5))
        self.assertEqual((x["MR2_r12"],x["MR2_r13"],x["MR2_r16"]),(85,20,92))
        self.assertEqual((x["DIS20"],x["DIS50"]),(85,72))
        self.assertEqual(market("105")["DIS50"],85)
        self.assertEqual(market("120")["DIS50"],85)
        self.assertEqual(market("104.999")["DIS50"],Decimal("84.999"))
        self.assertEqual((x["CMS1_DIS21_hypothesis"],x["CMS1_DIS50"]),(Decimal("1062.5"),1150))
        for value in ("-10","NaN","Infinity","",None):
            with self.assertRaises(ValueError):
                market(value)

    def test_average_absolute_book_outcomes_before_combining_books(self):
        from dataguard.basel_cases import books
        self.assertEqual(books([90,-90,0],[0,0,0]),(60,0))
        self.assertEqual(books([90,-90,0],[-90,90,0]),(120,0))
        self.assertEqual(books([90,90,90],[10,10,10]),(100,100))
        self.assertEqual(books(["0.3","-0.3","0"],[0,0,0]),(Decimal("0.2"),0))
        for incomplete in ([90,-90],[90,None,0],[False,0,0],[1,"NaN",2]):
            with self.assertRaises(ValueError):
                books(incomplete,[1,2,3])

    def test_worked_examples_with_ambiguous_routes_are_separate_from_enforcement(self):
        from dataguard import basel_math, basel_text_math
        from dataguard.basel_cases import cases
        ids={r["id"] for r in basel_math.graphics()+basel_text_math.shipped()}
        blocks={x["id"]:x for x in cases()}
        self.assertIn("mr2-cap",blocks)
        self.assertIn("book-sign",blocks)
        self.assertTrue(all(x["automatic"] is False and x["kind"]=="illustration"
                            and set(x["sources"])<=ids and x["rows"] for x in blocks.values()))
        self.assertTrue({"DIS20-B00205","DIS50-B00109","MAR33-007"}<=set(blocks["mr2-cap"]["sources"]))
        self.assertTrue({"OPE25-005","DIS60-B00085"}<=set(blocks["book-sign"]["sources"]))
        self.assertTrue(all(len(r)==len(x["columns"]) for x in blocks.values() for r in x["rows"]))
        import json
        json.dumps(blocks,allow_nan=False)
