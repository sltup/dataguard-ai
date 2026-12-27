"""Synthetic, multi-product policies. No customer data or external services."""
import itertools
import random
import unittest
from fractions import Fraction

from dataguard.consistency import portfolio
import test_live_monitoring as live


DAY = "2024-02-29"


def rule(key, terms, op, threshold, **overrides):
    base = dict(id=key, entity="firm", unit="RUB", authority="internal",
                valid_from="2024-01-01", valid_to=None, terms=terms, op=op, threshold=threshold)
    return {**base, **overrides}


def liquidity():
    return [
        rule("loans", {"credit.balance": "1"}, ">=", "600"),
        rule("funding", {"deposits.runoff": "1"}, ">=", "50"),
        rule("buffer", {"liquidity.assets": "1"}, "<=", "100", valid_from=DAY),
        rule("reserve", {"reserves.required": "1", "credit.balance": "-0.1"}, ">=", "0"),
        rule("cover", {"liquidity.assets": "1", "reserves.required": "-1",
                       "deposits.runoff": "-1"}, ">=", "0", valid_to="2024-03-01"),
    ]


class ProofTest(unittest.TestCase):
    def test_exact_explanation_for_a_one_day_conflict_over_four_products(self):
        rules = liquidity()
        result = portfolio(rules, DAY, explain=True)
        proof, = result["explanations"]
        self.assertEqual((proof["start"], proof["end"]), (DAY, "2024-03-01"))
        self.assertEqual(proof["kind"], "linear")
        # Holding every other condition, assets must cover at least 60 + 50.
        self.assertEqual(proof["bounds"]["buffer"], {"op": ">=", "value": "110"})
        self.assertEqual(proof["bounds"]["loans"], {"op": "<=", "value": "500"})
        # Verify the returned rational certificate independently of Z3.
        weights = {k: Fraction(v) for k, v in proof["weights"].items()}
        for field in set().union(*(row["terms"] for row in rules)):
            self.assertEqual(sum(weights[r["id"]] * Fraction(r["terms"].get(field,"0")) for r in rules), 0)
        self.assertGreater(sum(weights[r["id"]] * Fraction(r["threshold"]) for r in rules), 0)
        for day in ("2024-02-28", "2024-03-01"):
            self.assertEqual(portfolio(rules, day, explain=True)["explanations"], [])

    def test_strict_graph_cycle_equality_and_fractional_limit(self):
        cycle = [
            rule("to", {"pay.net":"1","cash.net":"-1"}, ">", "0"),
            rule("back", {"cash.net":"1","loan.net":"-1"}, "=", "0"),
            rule("equal", {"loan.net":"1","pay.net":"-1"}, ">=", "0"),
        ]
        proof, = portfolio(cycle, DAY, explain=True)["explanations"]
        self.assertEqual(proof["bounds"]["to"],dict(op="<=", value="0"))
        self.assertEqual(proof["bounds"]["equal"],dict(op="<", value="0"))
        pair = [rule("max", {"cards.debt":"3"}, "<=", "1"),
                rule("floor", {"cards.debt":"1"}, ">", "0.333333334",authority="basel")]
        result = portfolio(pair, DAY, explain=True)
        self.assertEqual(result["status"],"benchmark_gap")
        self.assertEqual(result["explanations"][0]["bounds"]["floor"],dict(op="<=",value="1/3"))

    def test_odd_number_of_entries_cannot_have_a_real_valued_proof(self):
        rules=[rule("pairs", {"orders.n":"2","posting.n":"-1"},"=","0",unit="COUNT"),
               rule("postings", {"posting.n":"1"},"=","17",unit="COUNT")]
        proof, = portfolio(rules, DAY, explain=True)["explanations"]
        self.assertEqual(proof["kind"],"integrality")
        self.assertNotIn("bounds", proof)

    def test_inactive_malformed_or_zero_weight_rule_cannot_hide_behind_dates(self):
        for terms in ({"credit.balance":"0"}, {"credit.balance":"-0.00"}, {"credit.balance":"١"}):
            with self.assertRaises(ValueError):
                portfolio([rule("invalid",terms,">=","1",valid_from="2025-01-01")],DAY)

    def test_seeded_integer_graphs_against_exhaustive_enumeration(self):
        rng = random.Random(1701)
        names = ("payments.legs","orders.count","fees.postings")
        operators = {"<":lambda a,b:a<b, "<=":lambda a,b:a<=b, ">":lambda a,b:a>b,
                     ">=":lambda a,b:a>=b, "=":lambda a,b:a==b}
        limits = [rule(f"{prefix}{i}", {field:"1"},op,k,unit="COUNT")
                  for i,field in enumerate(names) for prefix,op,k in [("min",">=","0"),("max","<=","5")]]
        for _ in range(40):
            rest = [rule(str(i), {x:str(rng.choice([-2,-1,1,2])) for x in rng.sample(names,rng.randrange(1,4))},
                         rng.choice(list(operators)),str(rng.randrange(-5,12)),unit="COUNT")
                    for i in range(rng.randrange(2,7))]
            def holds(values, clause):
                total = sum(int(w)*values[k] for k,w in clause["terms"].items())
                return operators[clause["op"]](total,int(clause["threshold"]))
            ok = any(all(holds(dict(zip(names,vals)),clause) for clause in rest)
                     for vals in itertools.product(range(6),repeat=3))
            batch = limits+rest
            rng.shuffle(batch)
            result = portfolio(batch, DAY)
            self.assertEqual(result["status"], "compatible" if ok else "conflict")
            for hit in result["findings"]:
                sub = [q for q in batch if q["id"] in hit["core"]]
                self.assertEqual(portfolio(sub, DAY)["status"], "conflict")


class RelationsAPI(unittest.TestCase):
    setUp = live.LiveMonitoringTest.setUp
    call = live.LiveMonitoringTest.call
    signup = live.LiveMonitoringTest.signup

    def test_exact_explanation_is_opt_in_and_does_not_read_sources(self):
        body = dict(rules=liquidity(), day=DAY)
        path = "rules/compatibility"
        self.assertNotIn("explanations", self.call(path,body,self.owner)[2])
        code, _, data = self.call(path,dict(**body,explain=True),self.owner)
        self.assertEqual(code,200)
        self.assertEqual(data["explanations"][0]["bounds"]["buffer"]["value"],"110")
        self.assertEqual(self.call("rules/conflicts",cookie=self.owner)[2]["items"],[])
