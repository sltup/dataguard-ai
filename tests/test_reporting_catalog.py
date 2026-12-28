"""Link each annual check to its Russian authority, annual period and semantic fields."""
from pathlib import Path
import json
import unittest

from dataguard import reporting_rules as r
from dataguard.rule_graph import catalog,graph,run

DAY="2025-12-31"


class Catalog(unittest.TestCase):
    def test_approval_regime_and_period_are_edges_of_each_check_not_part_of_the_abstract_property(self):
        items={k:v for k,v in catalog().items() if v["kind"]=="reporting"}
        self.assertEqual(len(items),12)
        self.assertEqual({k for k in items},{"minfin:"+i.replace(".",":") for i in r.RULES})
        self.assertEqual(len({v["revision"] for v in items.values()}),12)
        self.assertEqual(len({v["property_id"] for v in items.values()}),9)
        for standard,n in [("rsbu",4),("ifrs_ru",8)]:
            data=graph(day=DAY,standard=standard)
            rows=[row for row in data["nodes"] if row["kind"]=="reporting"]
            self.assertEqual(len(rows),n)
            for x in rows:
                self.assertEqual(x["authority"],"minfin")
                self.assertEqual(x["standard"],standard)
                self.assertEqual(x["report_dates"],list(r.DAYS))
                self.assertIn("Минфина",x["order"])
                self.assertTrue(x["order_url"].startswith("https://"))
                self.assertIn("https:",x["url"])
                self.assertNotIn("standard",items[x["id"]]["property"])
                self.assertTrue(any(t["from"]==x["id"] and t["type"]=="reporting_standard" for t in data["edges"]))
                self.assertTrue(any(t["from"]==x["id"] and t["type"]=="introduced_by" for t in data["edges"]))
                self.assertTrue(any(t["from"]==x["id"] and t["type"]=="report_date" for t in data["edges"]))
            for date in ("2024-12-31","2025-01-01","2026-03-31","2027-12-31"):
                self.assertFalse(any(o["kind"]=="reporting" for o in graph(day=date,standard=standard)["nodes"]))
        for code in ("inventory","equipment","provisions"):
            self.assertEqual(items["minfin:rsbu:"+code]["property"],items["minfin:ifrs_ru:"+code]["property"])
            self.assertNotEqual(items["minfin:rsbu:"+code]["document"],items["minfin:ifrs_ru:"+code]["document"])
        with self.assertRaises(ValueError):
            graph(standard="iasb")

    def test_each_binding_runs_in_wide_long_and_nested_layouts_without_mixing_standards(self):
        for key,rule in r.RULES.items():
            ref="minfin:"+key.replace(".",":")
            for bad in (False,True):
                row=r.example(key,changed=bad)
                want="outside" if bad else "within"
                data={k:row[k] for k in rule.fields}
                nested=json.dumps({"facts":data,"source":{"gaap":row["reporting_standard"]}})
                fields={k:"facts."+k for k in data}
                long=[{"code":k,"value":v,"date":DAY,"gaap":row["reporting_standard"]} for k,v in data.items()]
                for fmt,values,mapping,mode in [("table",[row],None,"wide"),("json",nested,fields,"wide"),
                                                ("table",long,None,"long")]:
                    with self.subTest(key=key,bad=bad,fmt=fmt,mode=mode):
                        result=run(ref,DAY,fmt,values,mapping,mode,"commercial")
                        self.assertEqual(result["status"],want)
                        self.assertEqual(result["signal"],"review" if bad else "within")
                for invalid in (dict(row,date="2024-12-31"),dict(row,period_start="2024-01-01"),
                                dict(row,reporting_standard="US GAAP")):
                    self.assertEqual(run(ref,DAY,"table",[invalid],organization="commercial")["status"],"invalid")
                long[-1]["entity_id"]="another"
                self.assertEqual(run(ref,DAY,"table",long,layout="long",organization="commercial")["status"],"invalid")
            for day in ("2026-01-31","2027-12-31"):
                with self.assertRaises(ValueError):
                    run(ref,day,"table",[row],organization="commercial")

    def test_sources_of_a_similar_number_are_not_interchangeable(self):
        from dataguard.property_search import search
        expected=[
            ("IAS 7 cash flows", "cash_flow"),("МСФО (IAS) 7 пункт 45","cash_composition"),
            ("МФСО денежные потоки курсовой эффект","cash_flow"),("IFRS 7 35H expected credit losses","loss_allowance"),
            ("МСФО (IFRS) 7 кредитный риск","loss_allowance"),("IAS 2 inventories","inventory"),
            ("МСФО (IAS) 36 возмещаемая сумма","recoverable"),("IAS 37 provisions","provisions"),
            ("ФСБУ 5/2019 резерв под обесценение запасов","inventory_reserve"),
            ("ПБУ 8/2010 движение оценочных обязательств","provisions")]
        for query,want in expected:
            with self.subTest(query=query):
                results=search(query)["items"]
                self.assertTrue(results)
                self.assertEqual(results[0]["id"],"reporting."+want)
                basis="rsbu" if query.startswith(("ФСБУ","ПБУ")) else "ifrs_ru"
                for record in results:
                    self.assertTrue(all(catalog()[key].get("standard")==basis for key in record["cases"]))
        for q in ["IFRS 77","IAS 77","IAS 7 Н2","МСФО 1600","МСФО (IFRS) 77"]:
            self.assertFalse(search(q)["items"],q)
        self.assertFalse(search("денежные потоки",standard="ifrs_ru",day="2027-12-31")["items"])
        self.assertFalse(search("IAS 7",standard="rsbu")["items"])
        self.assertEqual(search("IAS7 para 46")["items"][0]["id"],"reporting.cash_composition")
        self.assertEqual({catalog()[k]["document"] for h in search("МСФО 7")["items"]
                          for k in h["cases"]},{"МСФО (IAS) 7","МСФО (IFRS) 7"})
        self.assertFalse(search("ФСБУ 5/2020")["items"])
        self.assertEqual({catalog()[k]["scope"] for h in search("ФСБУ 4/2023")["items"]
                          for k in h["cases"]} & {"balance"},{"balance"})
        self.assertFalse(search("ПБУ 8/2011")["items"])
        self.assertEqual({catalog()[k]["standard"] for h in search("запасы РСБУ и МСФО")["items"]
                          for k in h["cases"]},{"rsbu","ifrs_ru"})

    def test_observed_cash_reconciliation_points_to_local_markdown_and_six_published_amounts(self):
        from dataguard.casebook import observed
        row=observed("minfin:ifrs_ru:cash_flow")
        self.assertEqual(row["day"],DAY)
        self.assertEqual(row["status"],"within")
        self.assertEqual(row["unit"],"млн руб.")
        self.assertEqual(row["values"],dict(cash_opening="109776",operating_net="274431",investing_net="-321939",
                                            financing_net="15927",fx_effect="-229",cash_closing="77966"))
        self.assertIn("14",row["location"])
        self.assertIn("15",row["location"])
        path=Path("var/public-observations")/(row["sha256"]+".md")
        if path.exists():
            from dataguard.source_markdown import read_pages
            pages=dict(read_pages(path.read_text()))
            self.assertEqual(len(pages),89)
            for field,value in row["values"].items():
                n=int(value)
                self.assertIn(f"({abs(n):,})" if n<0 else f"{n:,}",pages[14]+pages[15])
