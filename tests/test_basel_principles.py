"""BCP40 document checks never turn a gap in an assessment into a legal finding."""
from collections import Counter
import json
import unittest

from dataguard import basel_edition, basel_examples, basel_lineage, basel_principles as bp, regulatory_monitor

DAY = "2027-01-31"


class PrincipalEvidence(unittest.TestCase):
    def control(self,n=16):
        return bp.catalogue()[bp.PREFIX+f"evidence_{n:02}"]

    def evaluate(self,n=16,mutate=None,**changes):
        item=self.control(n)
        row=basel_examples.sample(item,DAY)
        if mutate:
            entries=json.loads(row["records"])
            mutate(entries)
            row["records"]=json.dumps(entries)
        return bp.evaluate(item,[{**row,**changes}],DAY)

    def test_exact_criteria_and_all_29_templates(self):
        self.assertEqual(len(bp.catalogue()),29)
        direct,related=basel_lineage.mapping()
        codes=set()
        counts=Counter()
        for key,card in bp.catalogue().items():
            with self.subTest(key=key):
                self.assertIn(key,related[card["intro"]])
                row=basel_examples.sample(card,DAY)
                self.assertEqual(list(row),card["fields"])
                self.assertEqual(row["process"],"supervision" if card["principle"]<=13 else "prudential")
                method=regulatory_monitor.plan(key,DAY)["method"]
                self.assertEqual(method["source"]["url"],basel_edition.locator(card["clause"]))
                for c in card["criteria"]:
                    self.assertNotIn(c["code"],codes)
                    self.assertIn(key,direct[c["ref"]])
                    counts[c["kind"]]+=1
                    codes.add(c["code"])
                normal=bp.evaluate(card,[row],DAY)
                self.assertEqual(normal["status"],"pass")
                changed=bp.evaluate(card,[basel_examples.changed(card,row)],DAY)
                self.assertEqual(changed["status"],"breach")
                self.assertEqual(changed["signals"],["regulatory_quality"])
                self.assertEqual(normal["baseline"],changed["baseline"])
                self.assertEqual(self.evaluate(card["principle"],complete=0)["status"],"unknown")
        self.assertEqual(counts,{"E":236,"A":9})

    def test_essential_vs_additional_and_no_duplicate_or_untrusted_rows(self):
        def core(entries):
            entries[:]=[e for e in entries if ".E" in e["criterion"]]
        self.assertEqual(self.evaluate(mutate=core,assessment="essential")["status"],"pass")
        self.assertEqual(self.evaluate(mutate=core)["differences"],3)
        self.assertEqual(self.evaluate(assessment="essential")["status"],"unknown")
        self.assertEqual(self.evaluate(mutate=lambda e:e.append(e[0]))["status"],"breach")
        for change in (dict(process="supervision"),dict(principle="11"),dict(records="[{}]"),
                       dict(records='[{"criterion":"P16.E01","criterion":"P16.E02"}]'),
                       dict(records="[1]"),dict(assessment="anything"),dict(applicable=False),
                       dict(records="[]"*40000),dict(records=None),dict(policy_id="")):
            self.assertEqual(self.evaluate(**change)["status"],"unknown",change.keys())
        self.assertEqual(self.evaluate(1,process="prudential")["status"],"unknown")

    def test_exclusion_and_open_gap_are_not_evidence_of_compliance(self):
        def modify(**fields):
            return self.evaluate(mutate=lambda e:e[0].update(**fields))["status"]
        self.assertEqual(modify(outcome="excluded"),"unknown")
        self.assertEqual(modify(outcome="excluded",basis_id="LOCAL-1"),"review")
        self.assertEqual(modify(outcome="gap",action_id="PLAN-1",due=DAY),"review")
        self.assertEqual(modify(outcome="gap",action_id="PLAN-1",due="2027-01-30",reviewed_on="2027-01-15"),"breach")
        self.assertEqual(modify(reviewed_on="2027-02-01"),"unknown")
        self.assertEqual(modify(criterion="P17.E01"),"unknown")
        self.assertEqual(modify(evidence_id=""),"unknown")
        self.assertEqual(modify(remark="unreviewed"),"unknown")

    def test_personal_evidence_identifiers_not_returned_or_used_as_population_keys(self):
        result=self.evaluate(mutate=lambda e:e[0].update(evidence_id="SENSITIVE"))
        self.assertNotIn("SENSITIVE",json.dumps(result))
        self.assertEqual(result["baseline"],self.evaluate()["baseline"])
        card=self.control()
        row=bp.sample(card,DAY)
        for other in (row,dict(row,object_id="FILE2",policy_id="OTHER")):
            self.assertTrue(bp.evaluate(card,[row,other],DAY)["incomplete"])

    @unittest.skipUnless((basel_edition.ROOT/"BCP40.html").exists(),"requires verified January BIS edition")
    def test_local_bis_lists_are_first_level_only(self):
        rows=bp.source_criteria()
        self.assertEqual(len(rows),245)
        self.assertEqual(Counter(r["kind"] for r in rows),{"E":236,"A":9})
        self.assertEqual(rows[-1]["code"],"P29.E14")
        self.assertTrue(all(r["english"] and r["url"]==basel_edition.locator(r["ref"]) for r in rows))
