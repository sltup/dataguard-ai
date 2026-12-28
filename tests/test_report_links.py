"""Cross-form and same-entity, adjacent-period comparison on anonymous synthetic partitions."""
from collections import Counter
import csv
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import duckdb

from dataguard import statement_links as spec


def company(subject,registration,adjusted=0,**fields):
    flags={"inn":subject,"ogrn":registration,"filed":1,"imputed":0,"simplified":0,"totals_adjustment":adjusted}
    flags.update({k:v for k,v in fields.items() if not k.startswith("r")})
    flags.update({"line_"+k[1:]:v for k,v in fields.items() if k.startswith("r")})
    return flags


class RealisticAnnualSections(unittest.TestCase):
    def setUp(self):
        from dataguard import report_links as runner
        self.runner=runner
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db=duckdb.connect(config={"threads":1})
        self.addCleanup(self.db.close)
        self.present=[
            company("secret-A","org-1",r1250=120,r4500=120,r4450=110,r4400=14,r4490=-4,
                    r1300=865,r3300=865,r3200=960,r3210=-15,r3220=3,r3201=948,r2400=-92,r3311=-92),
            company("secret-A","org-2",1,r1250=121,r4500=120,r4450=220,r4400=-99,r4490=-1,
                    r1300=960,r3300=865,r3200=1120,r3311=20,r2400=20),
            company("secret-B","org-3",None,r1250=0,r4500=0,r4450=0,r4400=0,r4490=0,r3300=0,r3200=0),
            company("secret-C","org-4",r1250=117,r4500=108,r4450=0,r4400=108,r2400=11,r3311=11,r3321=-8),
            company("secret-D","org-5",r1250=103,r4500=103,r4450=0,simplified=1),
            company("secret-E","org-6",r1250=103,r4500=103,r4450=0,filed=0,imputed=1),
        ]
        self.prior=[
            company("secret-A","org-2",r4500=110,r3300=220),
            company("secret-A","org-1",1,r4500=110,r3300=960),
            company("secret-B","org-3",r4500=0,r3300=0,simplified=1),
            company("secret-C","org-4",r4500=0,r3300=0,filed=0,imputed=1),
        ]
        self.files={2025:self.save(2025,self.present),2024:self.save(2024,self.prior)}

    def save(self,year,rows):
        keys=list(dict.fromkeys(k for row in rows for k in row))
        schema=", ".join(k+(" VARCHAR" if k in ("inn","ogrn") else " DOUBLE") for k in keys)
        self.db.execute("CREATE OR REPLACE TABLE current_test("+schema+")")
        self.db.executemany("INSERT INTO current_test VALUES ("+",".join("?" for _ in keys)+")",
                            [[row.get(k) for k in keys] for row in rows])
        path=self.root/f"{year}.parquet"
        self.db.execute("COPY current_test TO ? (FORMAT PARQUET)",[str(path)])
        return path

    def execute(self,years=(2025,2024)):
        with patch("dataguard.rfsd_download.verified",side_effect=lambda year,root:self.files[year]) as check:
            data=self.runner.generate(list(years),self.root)
        self.assertEqual(sorted(c.args[0] for c in check.call_args_list),sorted(years))
        self.assertNotIn("secret-",json.dumps(data))
        self.assertNotIn("org-",json.dumps(data))
        self.assertNotIn("1120",json.dumps(data))
        self.assertEqual(json.loads((self.root/"links.json").read_text()),data)
        return data["years"]["2025"]

    def test_complete_comparisons_keep_a_denominator_and_separate_provider_adjustments_and_zeroes(self):
        data=self.execute()
        self.assertEqual(data["full"],4)
        links=data["links"]
        for key,stats in links.items():
            self.assertEqual(set(stats["counts"]),set(spec.STATES))
            self.assertEqual(sum(stats["counts"].values()),4,key)
            self.assertEqual(stats["counts"]["matched"],stats["detected"],key)
            for k,value in stats["counts"].items():
                self.assertEqual(sum(b[k] for b in stats["bands"].values()),value)
        a=links["cash.composition"]
        self.assertEqual([a["counts"][key] for key in ("matched","zero","one_unit","different")],[1,1,1,1])
        self.assertEqual(a["bands"]["adjusted"]["one_unit"],1)
        self.assertEqual(a["bands"]["unknown"]["zero"],1)
        self.assertEqual(links["profit.signed"]["counts"]["scope"],1)
        self.assertEqual(links["funds.movement"]["counts"]["missing"],4)
        self.assertEqual(links["cash.movement"]["counts"]["missing"],1)
        self.assertEqual(links["equity.restated"]["counts"]["matched"],1)

    def test_export_checks_bands_before_writing_and_keeps_source_specific_diagnostics_separate(self):
        self.execute()
        data=json.loads((self.root/"links.json").read_text())
        output=self.runner.export(data,self.root)
        with output.open(encoding="utf-8-sig") as file:
            items=list(csv.DictReader(file,delimiter=";"))
        row,=[r for r in items if r["year"]=="2025" and r["key"]=="cash.composition" and r["band"]=="all"]
        self.assertEqual([row[k] for k in ("observations","matched","one_unit","different","zero")],["4","1","1","1","1"])
        self.assertNotIn("secret-",output.read_text())
        original=output.read_bytes()
        data["years"]["2025"]["links"]["cash.composition"]["bands"]["adjusted"]["matched"]+=1
        with self.assertRaises(ValueError):
            self.runner.export(data,self.root)
        self.assertEqual(output.read_bytes(),original)

    def test_legacy_recalculation_is_a_hypothesis_only_and_keeps_original_values_unchanged(self):
        base=[company("test","A",1,r3200=960,r3201=960,r3210=125,r3220=-5,r3211=100,r3212=25,r3227=-5),
              company("test","B",0,r3200=960,r3201=978,r3210=22,r3220=-4,r3211=20,r3212=87),
              company("test","C",1,r3200=400,r3201=400,r3210=0,r3220=0,r3211=0,r3227=0),
              company("test","D",None,r3200=410,r3201=410,r3210=2,r3220=0,r3211=2),
              company("test","E",1,r3200=900,r3201=900,r3210=2,r3220=0,r3211=2,simplified=1)]
        path=self.save(2025,base)
        before=path.read_bytes()
        with patch("dataguard.rfsd_download.verified",return_value=path):
            data=self.runner.diagnose_2025(self.root)
        self.assertEqual(data["adjusted"],dict(complete=2,with_corrections=1,disagreement=1,
                          same_base_legacy_sum=1,legacy_overlap=1))
        self.assertEqual(data["unchanged"]["legacy_overlap"],0)
        self.assertEqual(data["unknown"]["legacy_overlap"],1)
        self.assertEqual(before,path.read_bytes())
        self.assertNotIn("test",str(data))

    def test_exact_two_column_entity_identity_imputed_and_simplified_counterparts_are_unavailable(self):
        data=self.execute()
        c=data["links"]["cash.continuity"]
        self.assertEqual(c["counts"]["prior_missing"],2)
        self.assertEqual(c["counts"]["matched"],1)
        self.assertEqual(c["counts"]["different"],1)
        self.assertEqual(c["bands"]["adjusted"]["matched"],1)
        self.assertEqual(c["bands"]["adjusted"]["different"],1)
        self.assertEqual(data["links"]["equity.continuity"]["counts"]["matched"],1)
        without=self.execute((2025,))
        self.assertEqual(without["links"]["cash.continuity"]["counts"]["prior_missing"],4)
        self.files[2023]=self.save(2023,self.prior)
        self.assertEqual(self.execute((2023,2025)),without)

    def test_duplicates_invalid_flags_and_reserved_identifiers_do_not_replace_last_report(self):
        self.execute()
        old=(self.root/"links.json").read_bytes()
        for change in (self.present[:1], [dict(self.present[0],inn=None)],
                       [dict(self.present[0],ogrn=None)], [dict(self.present[0],filed=0,imputed=4)]):
            self.files[2025]=self.save(2025,self.present+change)
            with self.assertRaises(ValueError):
                self.execute()
            self.assertEqual((self.root/"links.json").read_bytes(),old)
        self.files[2025]=self.save(2025,[{k:v for k,v in self.present[0].items() if k!="ogrn"}])
        with self.assertRaises(ValueError):
            self.execute()

    def test_compiled_warehouse_checks_agree_with_decimal_reference_for_every_case(self):
        for year in (2024,2025):
            current=[]
            previous=[]
            all_values=[]
            links=spec.for_year(year)
            for key,link in links.items():
                values,prior=spec.example(link)
                for value in (values[link.left],values[link.left]+1,values[link.left]-5,None,float("inf"),float("nan")):
                    now={**values,link.left:value}
                    reg=f"org-{len(current)}"
                    all_values.append((now,prior))
                    current.append(company("secret-examples",reg,**{"r"+k:v for k,v in now.items()}))
                    if prior:
                        previous.append(company("secret-examples",reg,**{"r"+k:v for k,v in prior.items()}))
            self.files={year:self.save(year,current),year-1:self.save(year-1,previous)}
            with patch("dataguard.rfsd_download.verified",side_effect=lambda y,root:self.files[y]):
                report=self.runner.generate([year,year-1],self.root)["years"][str(year)]
            for key,link in links.items():
                counts=Counter(spec.assess(link,now,prior) for now,prior in all_values)
                actual=report["links"][key]
                self.assertEqual(counts,Counter(actual["counts"]),key)
                self.assertGreaterEqual(actual["detected"],1,key)
                self.assertEqual(counts["matched"],actual["detected"])
