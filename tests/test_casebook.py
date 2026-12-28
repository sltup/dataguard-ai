"""Public aggregates, artificial boundary probes and a deliberately absent observation."""
import json
from pathlib import Path
import unittest

from dataguard.rule_graph import catalog, run


class DisclosureTests(unittest.TestCase):
    def test_examples_are_tables_with_independent_realistic_context_for_all_variants(self):
        from dataguard.casebook import explorer,render
        from dataguard.control_examples import scenarios
        records={s.number:s for s in scenarios()}
        text=render()
        seen=set()
        for key,rule in explorer()["rules"].items():
            spec=catalog()[key]
            for sample in rule["examples"]:
                ident=sample["number"]
                self.assertNotIn(ident,seen)
                seen.add(ident)
                s=records[ident]
                self.assertEqual(s.key,key)
                self.assertEqual(sample["normal"],s.normal)
                self.assertEqual(sample["after"],s.after)
                self.assertEqual(sample["labels"],s.labels)
                self.assertEqual(sample["focus"],["r"+k if spec["kind"]=="formula" else k
                                  for k in spec["fields"] if spec["kind"]=="formula" or k in s.normal])
                self.assertIn(s.column,sample["focus"])
                self.assertIn(f'<a id="sample-{ident}"></a>',text)
                part=text.split(f'<a id="sample-{ident}"></a>',1)[1].split('<a id="',1)[0]
                self.assertIn(s.story,part)
                self.assertIn(s.reason,part)
                self.assertIn("| Показатель | Поле | Исходно | После изменения |",part)
                self.assertIn(s.labels[s.column],part)
            self.assertEqual(rule["sample"]["expected"],rule["examples"][0]["expected"])
        self.assertEqual(seen,set(records))

    def test_one_date_one_column_only(self):
        from dataguard.casebook import observed
        row=observed("basel:basel:NSFR")
        self.assertEqual(row["day"],"2026-03-31")
        self.assertEqual(row["values"],{"NSFR":"116.93"})
        self.assertIn("KM1",row["location"])
        self.assertIn("с. 7",row["location"])
        self.assertEqual(observed("basel:basel:LCR")["values"],{"LCR":"177.83"})
        self.assertEqual(observed("cbr:universal:Н2")["values"],{"Н2":"55.893"})
        self.assertEqual(observed("cbr:group:Н20.2")["values"],{"Н20.2":"10.90"})
        self.assertIsNone(observed("cbr:basic:Н6"))
        self.assertIsNone(observed("cbr:settlement_group:Н20.0"))
        self.assertIsNone(observed("cbr:universal:Н6"))

    def test_observed_case_is_not_the_rule_and_displayed_absences_stay_empty(self):
        from dataguard.casebook import observed
        ind=observed("minfin:balance:1600-equal-1700")
        self.assertEqual(ind["values"],dict.fromkeys(("1600","1700"),"1521634077"))
        self.assertEqual(ind["day"],"2025-12-31")
        self.assertIn("тыс.",ind["unit"])
        self.assertEqual(ind["status"],"within")
        key=next(k for k in catalog() if k.startswith("minfin:flow:4120-sum"))
        flow=observed(key)
        self.assertEqual(flow["values"]["4126"],"-11942142")
        self.assertEqual(flow["status"],"review")
        key=next(k for k in catalog() if k.startswith("minfin:f0503737:200_c10-"))
        budget=observed(key)
        self.assertEqual(budget["values"]["200_c10"],"384335.30")
        self.assertEqual(budget["day"],"2026-01-01")
        self.assertEqual(budget["status"],"within")
        key=next(k for k in catalog() if k.startswith("minfin:f0503737:200_c9-"))
        incomplete=observed(key)
        self.assertNotIn("200_c6",incomplete["values"])
        self.assertIn("200_c6",incomplete["missing"])
        self.assertEqual(incomplete["status"],"missing")
        self.assertIsNone(observed("minfin:f0503737:730_c9-zero"))

    def test_every_configuration_has_runnable_probes_both_ways_and_an_honest_basis(self):
        from dataguard.casebook import cases
        book=cases()
        self.assertEqual(set(book),set(catalog()))
        count=0
        for key,case in book.items():
            with self.subTest(key):
                self.assertGreater(len(case["question"]),24)
                self.assertGreater(len(case["caution"]),30)
                self.assertEqual(case["kind"],"synthetic")
                for name in ("normal","changed"):
                    values=case[name]
                    for fmt,raw in (("table",[values]),("json",json.dumps(values))):
                        actual=run(key,case["day"],fmt,raw,organization=case["organization"])
                        want="within" if name=="normal" else case["expected"]
                        self.assertEqual(actual["status"],want)
                self.assertIn(case["expected"],{"outside","review"})
                differences=[field for field in case["normal"] if case["normal"][field]!=case["changed"][field]]
                self.assertEqual(differences,[case["change"]])
                data=case["observation"]
                if data:
                    count+=1
                    self.assertRegex(data["sha256"],r"^[0-9a-f]{64}$")
                    self.assertTrue(data["location"])
                    self.assertTrue(data["url"].startswith("https://"))
                    self.assertTrue(data["values"])
                    self.assertEqual(data["kind"],"public")
                    self.assertNotIn(data["status"],("outside","invalid"))
                    self.assertEqual(data["status"],run(key,data["day"],"table",[data["values"]],
                                                      organization=data["organization"])["status"])
        self.assertGreater(count,50)
        self.assertLess(count,len(book))

    def test_publishable_reference_is_reproducible_and_clearly_separates_sources(self):
        from dataguard.casebook import render
        content=render()
        self.assertEqual(content,Path("docs/CASEBOOK.md").read_text())
        for key in catalog():
            self.assertIn(key,content)
        self.assertIn("МТС",content)
        self.assertIn("синтет",content.lower())
        self.assertIn("совпадение",content.lower())
        self.assertNotIn("1600 = 1700",content)
        self.assertNotIn("file://",content)

    def test_explicit_dimensions_and_ratio_aliases_are_checked_during_dry_run(self):
        key="minfin:balance:1600-equal-1700"
        names={"assets_total":"assets","liabilities_and_equity":"funding","currency":"ccy"}
        def probe(row):
            return run(key,"2025-12-31","table",[row],names,organization="commercial")["status"]
        self.assertNotEqual(probe({"assets":1,"funding":1}),"within")
        self.assertEqual(probe({"assets":1,"funding":1,"ccy":"RUB"}),"within")
        self.assertEqual(run("cbr:group:Н20.2","2026-10-01","table",[{"H20_2":"10.90"}])["status"],"within")
        self.assertEqual(run("cbr:group:Н20.2","2026-10-01","table",[{"Н20.2":"9","H20_2":"10.90"}])["status"],"invalid")
        self.assertEqual(run("cbr:basic:Н6","2026-10-01","table",[{"Н6":22,"Н6_2":12}])["status"],"invalid")

    def test_every_nonfinancial_observation_rejects_mismatched_days_even_when_metric_is_valid(self):
        key="cbr:universal:Н2"
        for name in ("date","report_date","as_of"):
            with self.subTest(name):
                self.assertEqual(run(key,"2026-10-01","table",[{"Н2":"18",name:"2026-09-01"}])["status"],"invalid")
        self.assertEqual(run(key,"2026-10-01","table",[{"Н2":"18","stamp":"2026-09-01"}],{"date":"stamp"})["status"],"invalid")

    def test_numeric_codes_in_structured_reports_never_overwrite_another_path(self):
        from dataguard.structured_source import import_records
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as d:
            root=Path(d)/"upload.duckdb"
            for fmt,src in (("json",'{"Н1.0":"9.2"}'),("xml","<report><Н1.0>9.2</Н1.0></report>")):
                headers=import_records(fmt,src.encode(),root,"capital")[0]
                self.assertEqual(headers["headers"],["Н1.0"])
                self.assertEqual(run("cbr:universal:Н1.0","2026-03-31",fmt,src)["status"],"within")
            for src in ('{"Н1.0":"9.2","Н1":{"0":"4.2"}}','{"test.0":4.2}',
                        '{"Н1.0":{"value":3}}','[{"Н1.0":"9.2"},{"Н1":{"0":"4.2"}}]'):
                with self.assertRaises(ValueError):
                    import_records("json",src.encode(),root,"capital")
            with self.assertRaises(ValueError):
                run("cbr:universal:Н1.0","2026-03-31","json",'{"Н1.0":"9.2","Н1":{"0":"4.2"}}')

    def test_every_configuration_round_trips_with_named_xml_and_ndjson_fields(self):
        from dataguard.casebook import cases
        for key,c in cases().items():
            with self.subTest(key):
                for name in ("normal","changed"):
                    fields={field:"v"+str(i) for i,field in enumerate(c[name])}
                    sample={fields[k]:v for k,v in c[name].items()}
                    xml="<report>"+"".join(f"<{k}>{v}</{k}>" for k,v in sample.items())+"</report>"
                    for fmt,body in (("xml",xml),("ndjson",json.dumps(sample)+"\n"),("jsonl",json.dumps(sample))):
                        outcome=run(key,c["day"],fmt,body,fields,organization=c["organization"])
                        self.assertEqual(outcome["status"],"within" if name=="normal" else c["expected"],fmt)

    def test_short_review_list_covers_all_properties_once_and_links_to_every_binding(self):
        import re
        text=Path("docs/RULES.md").read_text()
        example=Path("docs/CASEBOOK.md").read_text()
        rows=re.findall(r"^([0-9]{2})\. \*\*(.+?)\*\* (.+?) \[Варианты · (\d+)\]\(CASEBOOK.md#p(\d+)\)$",text,re.M)
        self.assertEqual(len(rows),len({s["property_id"] for s in catalog().values()}))
        self.assertEqual([int(row[0]) for row in rows],list(range(1,len(rows)+1)))
        seen=set()
        for no,title,body,count,anchor in rows:
            self.assertGreater(len(body),43,title)
            self.assertNotIn(anchor,seen)
            seen.add(anchor)
            section=example.split(f'<a id="p{anchor}"></a>',1)[1].split('<a id="p',1)[0]
            self.assertEqual(len(re.findall(r"^### ",section,re.M)),int(count),title)
            self.assertIn("## "+title,section)
        self.assertEqual(sum(int(row[3]) for row in rows),len(catalog()))
        self.assertNotIn("1600 = 1700",text)

    def test_role_first_language_for_financial_guides_and_aliases_on_both_sides(self):
        from dataguard.finance_library import _card
        from dataguard.reporting_guides import GUIDES
        for line in ("1600","1700"):
            text=_card("fsbu",line,None)[0]["summary"]
            self.assertIn("Итог актива равен итогу пассива",text)
            self.assertIn("в форме",text.lower())
            self.assertIn("одн",text.lower())
            self.assertNotRegex(text,r"1600\s*=\s*1700")
        self.assertIn("капитал",GUIDES["fsbu"][1].lower())

    def test_online_and_offline_catalog_use_identical_property_descriptions_and_revisions(self):
        from dataguard.casebook import explorer
        from dataguard.rule_graph import export
        from tempfile import TemporaryDirectory
        import base64,hashlib,re
        items=explorer()
        self.assertEqual(len(items["properties"]),72)
        self.assertEqual(len(items["rules"]),206)
        for key,row in items["rules"].items():
            prop=items["properties"][row["property_id"]]
            self.assertIn(prop["description"],Path("docs/RULES.md").read_text())
            self.assertEqual(row["revision"],catalog()[key]["revision"])
            self.assertEqual(row["property_id"],catalog()[key]["property_id"])
            self.assertTrue(row["sample"]["normal"])
            self.assertGreater(len(row["search_text"]),45)
        with TemporaryDirectory() as d:
            export(Path(d))
            html=(Path(d)/"rules.html").read_text()
            self.assertIn("Список правил",html)
            for pointer in ('select id="standard"', 'value="rsbu"', 'value="ifrs_ru"',
                            '$("#standard").value', 'r.order_url', 'r.extra_urls'):
                self.assertTrue(pointer in html,pointer)
            self.assertNotIn("innerHTML",html)
            self.assertNotIn("fetch(",html)
            self.assertNotIn("localStorage",html)
            script=html.split("<script>")[1].split("</script>")[0]
            self.assertTrue(all(k in script for k in ("exampleCSV(","URL.createObjectURL","URL.revokeObjectURL",
                                                       ".download=","Исходный CSV","Изменённый CSV",
                                                       "После изменения","sample.focus")))
            digest=base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
            self.assertIn("script-src 'sha256-"+digest+"'",html)
            data=json.loads(re.search(r'<script type="application/json" id="data">(.*?)</script>',html,re.S)[1])
            self.assertEqual(items,data)
            self.assertNotIn("1600 = 1700",html)
