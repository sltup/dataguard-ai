import hashlib
import tempfile
import unittest
from pathlib import Path


class MarkdownTests(unittest.TestCase):
    def test_roundtrip_keeps_physical_pages_and_neutralizes_embedded_markup(self):
        from dataguard.source_markdown import markdown, read_pages
        pages = ["Акт\n## Страница 999\n<img src='bad'>\n```", "", "1.1. Порог 5%"]
        doc = markdown("a"*64, pages)
        self.assertIn("## Страница 2", doc)
        self.assertIn("    <img", doc)
        self.assertNotIn("\n<img", doc)
        self.assertEqual(list(read_pages(doc)), list(enumerate(pages,1)))

    def test_changed_pdf_is_not_published(self):
        from dataguard.source_markdown import convert
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            f = root/"a.pdf"
            f.write_bytes(b"%PDF-wrong")
            with self.assertRaises(ValueError):
                convert(f, "b"*64, root)
            self.assertFalse(list(root.glob("*.md")))

    def test_candidate_requires_evidence_and_excludes_examples(self):
        from dataguard.source_markdown import candidates, markdown
        doc = markdown("a"*64, ["Пример. Сумма должна быть не менее 40%.", "",
                                 "3.1. Размер резерва не должен превышать 20 процентов.",
                                 "2.3. The ratio must be at least 3%."])
        items=list(candidates(doc,english=True))
        self.assertEqual([x["page"] for x in items],[3,4])
        self.assertIn("резерва", items[0]["text"])
        self.assertTrue(all(x["status"]=="candidate" for x in items))
        self.assertFalse(any("operator" in x for x in items))

class CorpusTests(unittest.TestCase):
    def test_candidate_index_is_atomic_deduplicated_and_traceable(self):
        from dataguard.regulatory_corpus import build, search
        from dataguard.source_markdown import markdown
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            source=("cbr","590-П","a"*64,markdown("a"*64,["","Резерв должен быть не менее 5 процентов."]))
            report=build(root, [source,source])
            self.assertEqual(report["candidates"],1)
            self.assertEqual(report["empty"],1)
            item,=search(root,"резерв",authority="cbr")
            self.assertEqual((item["page"],item["document"]),(2,"590-П"))
            self.assertEqual(item["status"],"candidate")
            self.assertEqual(search(root,"резерв",authority="basel"),[])
            with self.assertRaises(ValueError):
                build(root, [source,("basel","bad","c"*64,"unverified")])
            self.assertEqual(search(root,"резерв"),[item])

class GraphTests(unittest.TestCase):
    def test_bad_date_does_not_echo_input(self):
        from dataguard.rule_graph import graph
        with self.assertRaisesRegex(ValueError,"Проверьте отчётную дату"):
            graph(day="untrusted_input")

    def test_scopes_and_formula_variants_have_stable_keys(self):
        from dataguard.rule_graph import catalog, graph
        from dataguard import finance_controls as f
        items=catalog()
        self.assertIn("cbr:universal:Н6",items)
        self.assertIn("basel:basel:LCR",items)
        self.assertTrue(any(r["product"]=="payments" for r in items.values()))
        self.assertTrue(any(r["product"]=="housing" for r in items.values()))
        self.assertEqual(len([r for r in items.values() if r["kind"]=="formula"]),
                         sum(len(list(f.formulas(form))) for form in f.FORMS))
        data=graph()
        nodes={n["id"] for n in data["nodes"]}
        self.assertTrue(all(e["from"] in nodes and e["to"] in nodes for e in data["edges"]))
        for key in items:
            self.assertGreaterEqual(sum(e["from"]==key and e["type"]=="checked_by" for e in data["edges"]),2)

    def test_same_threshold_on_wide_nested_and_long_structures(self):
        from dataguard.rule_graph import run
        cases=[("table",[{"amount":"26"}],{"Н6":"amount"}),
               ("json",'[{"report":{"risk":26}}]',{"Н6":"report.risk"}),
               ("xml","<row><amount>26</amount></row>",{"Н6":"amount"}),
               ("jsonl",'{"code":"Н6","value":"26"}',{})]
        for fmt,rows,fields in cases:
            result=run("cbr:universal:Н6","2026-03-31",fmt,rows,fields,"long" if not fields else "wide")
            self.assertEqual(result["status"],"outside")
            self.assertEqual(set(result),{"revision","signal","status"})
        self.assertEqual(run("basel:basel:LCR","2026-03-31","table",[{"LCR":92}])["status"],"review")
        for payload in ('{"Н6":20,"Н6":24}', '{"Н6":25}\n{"Н6":26}'):
            with self.assertRaises(ValueError):
                run("cbr:universal:Н6","2026-03-31","json",payload)
        with self.assertRaises(ValueError):
            run("cbr:universal:Н6","2022-01-01","table",[{"Н6":27}])

    def test_formula_requires_unique_values_and_applicable_period(self):
        from dataguard.rule_graph import run,catalog
        key=next(k for k,r in catalog().items() if r["product"]=="balance" and r["fields"]==["1600","1100","1200"])
        def check(data):
            return run(key,"2025-12-31","table",data,layout="long",organization="commercial")["status"]
        rows=[{"code":c,"value":n} for c,n in [("1600",9),("1100",4),("1200",5)]]
        self.assertEqual(check(rows),"within")
        self.assertEqual(check(rows[:-1]),"missing")
        self.assertEqual(check(rows+[rows[0]]),"invalid")
        with self.assertRaises(ValueError):
            run(key,"2025-12-31","table",[{}],organization="budget")

    def test_no_repeated_finance_controls(self):
        from dataguard.finance_controls import FORMS,formulas
        for form in FORMS:
            rows=[(k,op,tuple(parts)) for k,op,parts in formulas(form)]
            self.assertEqual(len(rows),len(set(rows)))

    def test_product_checks_reuse_payment_and_portfolio_sql(self):
        from dataguard.rule_graph import run
        row=dict(org="X",doc="D",attempt="A",kind="payment",issued="2026-01-01",submitted="2026-01-12")
        self.assertEqual(run("cbr:payment_days:presentation","2026-01-12","table",[row])["status"],"review")
        bucket=dict(org="X",segment="housing",scope="universal",report_date="2026-12-31",
                    complete=True,closed=True,total=100,part1=20,part2=5)
        self.assertEqual(run("cbr:mpl_universal:housing","2026-12-31","table",[bucket])["status"],"outside")

class MarkItTests(unittest.TestCase):
    def test_pdf_pages_converted_locally_without_plugins_or_files(self):
        from dataguard.source_markdown import pdf_markdown, read_pages
        from io import BytesIO
        import pypdfium2 as pdfium
        from unittest.mock import patch
        pdf = pdfium.PdfDocument.new()
        pdf.new_page(100,100)
        pdf.new_page(100,100)
        data = BytesIO()
        pdf.save(data)
        pdf.close()
        with patch("markitdown.converters.PdfConverter.convert") as converter:
            converter.return_value.markdown = "## Heading"
            doc=pdf_markdown(data.getvalue())
            self.assertEqual(list(read_pages(doc)),[(1,"## Heading"),(2,"## Heading")])
            self.assertEqual(converter.call_count,2)

class WatchTests(unittest.TestCase):
    def test_strict_outbound_bytes_redirect_and_failed_parse(self):
        import httpx
        from dataguard.publications import refresh, HOMES, changes
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            requests=[]
            def site(req):
                requests.append(req)
                if req.url.host=="minfin.gov.ru":
                    return httpx.Response(403,text="not available")
                if req.url.host=="www.bis.org":
                    return httpx.Response(302,headers={"Location":"https://untrusted.invalid"})
                return httpx.Response(200,text=PUBLIC)
            status=refresh(root,transport=httpx.MockTransport(site))
            self.assertEqual(len(requests),3)
            self.assertEqual(set(str(r.url) for r in requests),set(HOMES.values()))
            self.assertTrue(all(not r.content and "authorization" not in r.headers and "cookie" not in r.headers for r in requests))
            self.assertEqual(status["minfin"]["state"],"unavailable")
            self.assertEqual(status["basel"]["state"],"unavailable")
            self.assertEqual(status["cbr"]["new"],1)
            refresh(root,transport=httpx.MockTransport(site))
            self.assertEqual(len(changes(root)),1)
            self.assertEqual(changes(root)[0]["status"],"pending")
            refresh(root,transport=httpx.MockTransport(lambda r:httpx.Response(200,text="<html>Sorry</html>")))
            self.assertEqual(len(changes(root)),1)

    def test_changed_edition_queued_and_external_link_rejected(self):
        from dataguard.publications import discover
        self.assertEqual(len(discover("minfin",'<a href="/ru/document/?id_4=12345">Приказ</a>')),1)
        for src,html in (("minfin",'<a href="https://bad.invalid/ru/document/?id_4=5">test</a>'),
                         ("cbr",PUBLIC.replace("/Crosscut/LawActs/File/42","https://bad.invalid/file"))):
            with self.assertRaises(ValueError):
                discover(src,html)

PUBLIC="""<div class="results_counter">1 документ найден</div>
<div class="cross-result" data-doc-id="42"><span class="number col-md-3">№ 112-П</span>
<span class="date col-md-2">от 01.02.2020</span>
<div class="title"><a href="/Crosscut/LawActs/File/42">О резервах</a></div>
<div class="subtitle">Опубликовано</div><div class="source">Положение Банка России</div></div>"""

class UpdateTests(unittest.TestCase):
    def test_isolated_feed_to_markdown_and_candidate_no_pdf_and_no_auto_activation(self):
        import httpx
        from unittest.mock import patch
        from dataguard.publications import refresh, ingest, changes
        from dataguard.source_markdown import markdown
        from dataguard.regulatory_corpus import search
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            raw=b"%PDF-test"
            digest=hashlib.sha256(raw).hexdigest()
            transport=httpx.MockTransport(lambda req: httpx.Response(200,content=PUBLIC.encode() if req.url.path=="/na/" else raw))
            refresh(root,transport)
            with patch("dataguard.publications.convert_public",return_value=markdown(digest,["Капитал должен быть выше порога."])):
                ingest(root,transport=transport)
            self.assertFalse(list(root.rglob("*.pdf")))
            self.assertEqual(changes(root)[0]["status"],"review")
            item,=search(root,"капитал")
            self.assertEqual((item["digest"],item["status"]),(digest,"candidate"))

class CitationTests(unittest.TestCase):
    def test_issue_article_never_inherits_a_specific_act_number(self):
        from dataguard.regulatory_corpus import source_label
        issue=source_label("issue","590-П","a"*64)
        self.assertIn("Вестник",issue)
        self.assertNotIn("590-П",issue)

    def test_dedicated_act_link_and_exact_version(self):
        from dataguard.regulatory_corpus import build, search, citation
        from dataguard.source_markdown import markdown
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            source=("cbr","590-П","a"*64,markdown("a"*64,["Резерв должен быть выше порога."]))
            url="https://cbr.ru/Crosscut/LawActs/File/42"
            build(root,[(*source,url,"page")])
            item,=search(root,"резерв")
            self.assertEqual(item["url"],url)
            self.assertEqual(citation(root,item["id"])["locator"],"page")
            with self.assertRaises(ValueError):
                build(root,[(*source,"https://outside.invalid/x","page")])

class ExportTests(unittest.TestCase):
    def test_graph_snapshot_impact_and_safe_local_explorer(self):
        import sqlite3
        from dataguard.rule_graph import export
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d)
            export(folder)
            html=(folder/"rules.html").read_text()
            self.assertIn("Content-Security-Policy",html)
            self.assertIn("Н6",html)
            self.assertNotIn("innerHTML",html)
            from contextlib import closing
            with closing(sqlite3.connect(folder/"graph.sqlite3")) as db:
                links=db.execute("""SELECT target FROM edges WHERE origin=? and relation='supports'""",
                                 ("clause:220-И · 26.05.2025 § 5.10",)).fetchall()
                self.assertEqual({x for x, in links},{"cbr:universal:Н6","cbr:systemic:Н6"})

    def test_every_configuration_explicitly_bounds_coverage(self):
        from dataguard.rule_graph import catalog,graph
        for rule in catalog().values():
            self.assertLess(rule["valid_from"],rule["valid_to"])
            self.assertEqual(rule["period_kind"],"configuration")
        selected=graph(day="2026-10-01")
        self.assertFalse(any(n.get("product")=="balance" for n in selected["nodes"]))
        self.assertTrue(any(n.get("product")=="housing" for n in selected["nodes"]))

class ConflictTests(unittest.TestCase):
    def test_strict_boundary_dates_and_integer_gap(self):
        from dataguard.rule_timeline import conflicts
        def spec(op,n,**kw):
            return dict(dict(kind="value",field="risk",op=op,limit=n,valid_from="2025-01-01",
                             valid_to="2026-04-01",day_column="day",day="2026-01-01"),**kw)
        old=spec(">=","10")
        self.assertTrue(conflicts(old,spec("<","10")))
        self.assertFalse(conflicts(old,spec("<=","10")))
        self.assertTrue(conflicts(old,spec("=","9.99")))
        self.assertFalse(conflicts(old,spec("<","9",field="another")))
        self.assertFalse(conflicts(old,spec("<","9",day="2026-01-02")))
        self.assertFalse(conflicts(old,spec("<","8",valid_from="2026-04-01")))
        self.assertTrue(conflicts(spec(">","2",kind="rows"),spec("<","3",kind="rows")))

class JointTests(unittest.TestCase):
    def test_conflict_requires_three_rules_and_ignores_irrelevant_fields(self):
        from dataguard.consistency import analyze
        from dataguard.custom_rules import interpret
        cols=[(n,"INTEGER") for n in ("A","B","C")]
        rules={i:interpret(t,cols,"duckdb") for i,t in enumerate(
            ("Значение «A» >= 60","Значение «B» >= 50","Сумма «A» и «B» <= 100","Значение «C» > 1"))}
        result=analyze(rules)
        self.assertEqual(result["status"],"conflict")
        self.assertEqual(set(result["core"]),{0,1,2})
        for i in [0,1,2]:
            self.assertEqual(analyze({k:v for k,v in rules.items() if k!=i})["status"],"compatible")

    def test_fraction_cannot_demand_half_a_record(self):
        from dataguard.consistency import analyze
        from dataguard.custom_rules import interpret
        conditions=["Количество строк = 3","Доля NULL в «a» = 50%"]
        specs={i:interpret(t,[("a","INTEGER")],"duckdb") for i,t in enumerate(conditions)}
        self.assertEqual(analyze(specs)["status"],"conflict")

    def test_sum_is_executable_and_missing_contributors_cannot_pass(self):
        import duckdb
        from dataguard.custom_rules import aggregate,interpret
        cols=[("a","INTEGER"),("b","INTEGER")]
        rule=interpret("Сумма «a» и «b» <= 100",cols,"duckdb")
        self.assertEqual(rule["status"],"ready")
        self.assertEqual(interpret("Сумма «a» и «unknown» <= 100",cols,"duckdb")["status"],"clarify")
        sql=aggregate("duckdb",dict(cols),rule)
        self.assertEqual(duckdb.sql(f"SELECT {sql} FROM (VALUES (60,50),(20,80),(20,NULL)) t(a,b)").fetchone()[0],2)

class CrossProductTests(unittest.TestCase):
    def test_leap_day_cycle_with_strict_cent_and_advisory_shadow(self):
        from dataguard.consistency import portfolio
        # A >= B, B >= C, C >= A+0.01. No absolute upper or lower bound.
        a,b,c="payments.net","treasury.cash","credit.drawn"
        def edge(key,x,y,start,end,amount="0",authority="internal"):
            return dict(id=key,terms={x:"1",y:"-1"},op=">=",threshold=amount,unit="RUB",
                        entity="firm",valid_from=start,valid_to=end,authority=authority)
        cycle=[edge("A",a,b,"2024-01-01","2024-03-01"),
               edge("B",b,c,"2024-02-29",None),
               edge("C",c,a,"2024-02-28","2024-03-20","0.01")]
        for day in ("2024-02-28","2024-03-01"):
            self.assertEqual(portfolio(cycle,day)["status"],"compatible")
        benchmark=edge("D",b,a,"2024-02-29",None,"0.02","basel")
        for group in (cycle,cycle[::-1],[benchmark,*cycle]):
            result=portfolio(group,"2024-02-29")
            self.assertEqual(result["status"],"conflict")
            self.assertEqual(set(result["core"]),{"A","B","C"})
        cycle[2]["threshold"]="0"
        self.assertEqual(portfolio(cycle,"2024-02-29")["status"],"compatible")
        self.assertEqual(portfolio(cycle+[benchmark],"2024-02-29")["status"],"benchmark_gap")

    def setUp(self):
        def limit(key,terms,op,threshold):
            return dict(id=key,terms=terms,op=op,threshold=threshold,unit="RUB",entity="scope1",
                        valid_from="2025-01-01",valid_to="2026-04-01",authority="cbr")
        self.rules=[
            limit("loans",{"credit.balance":"1"},">=","600"),
            limit("funding",{"deposits.runoff":"1"},">=","50"),
            limit("buffer",{"liquidity.assets":"1"},"<=","100"),
            limit("reserve",{"reserves.required":"1","credit.balance":"-0.1"},">=","0"),
            limit("cover",{"liquidity.assets":"1","reserves.required":"-1","deposits.runoff":"-1"},">=","0"),
            limit("extra",{"budget.cost":"1"},">","50")]
    def test_only_five_together_impossible_including_proportional_reserve(self):
        from dataguard.consistency import portfolio
        result=portfolio(self.rules,"2026-01-01")
        self.assertEqual(result["status"],"conflict")
        self.assertEqual(set(result["core"]),{"loans","funding","buffer","reserve","cover"})
        for i in range(5):
            self.assertEqual(portfolio(self.rules[:i]+self.rules[i+1:],"2026-01-01")["status"],"compatible")
        self.rules[2]["threshold"]="110"
        self.assertEqual(portfolio(self.rules,"2026-01-01")["status"],"compatible")
        self.rules[2]["op"]="<"
        self.assertEqual(portfolio(self.rules,"2026-01-01")["status"],"conflict")
    def test_no_implicit_fx_or_entity_join_or_basel_as_mandate(self):
        from dataguard.consistency import portfolio
        for override in (dict(unit="USD"),dict(entity="scope2"),dict(valid_to="2026-01-01"),dict(authority="basel")):
            group=[dict(r) for r in self.rules]
            group[1].update(override)
            self.assertNotEqual(portfolio(group,"2026-01-01")["status"],"conflict")
        self.assertEqual(portfolio(self.rules,"2026-04-01")["status"],"outside_period")

    def test_independent_currency_integer_parity_and_benchmark_conflicts_together(self):
        from dataguard.consistency import portfolio
        # Two legs per order. An odd count cannot be the sum of complete pairs.
        pair=dict(self.rules[0],id="orders",terms={"orders.complete":"2","payments.legs":"-1"},
                  threshold="0",op="=",unit="COUNT",authority="internal")
        legs=dict(pair,id="legs",terms={"payments.legs":"1"},threshold="17")
        extra=dict(self.rules[-1],id="benchmark",authority="basel",op="<=",threshold="50")
        distractor=dict(legs,id="other",entity="scope2",threshold="16")
        rules=[extra,legs,distractor,*self.rules,pair]
        for batch in (rules,rules[::-1]):
            result=portfolio(batch,"2026-01-01")
            self.assertEqual(result["status"],"conflict")
            self.assertEqual([(x["status"],sorted(x["core"])) for x in result["findings"]],
                [("conflict",["buffer","cover","funding","loans","reserve"]),
                 ("conflict",["legs","orders"]),("benchmark_gap",["benchmark","extra"])])
            self.assertNotIn("scope2",str(result))
        pair["unit"]=legs["unit"]="RUB"
        self.assertEqual(portfolio([pair,legs],"2026-01-01")["status"],"compatible")
    def test_ambiguous_duplicates_and_untrusted_expressions(self):
        from dataguard.consistency import portfolio
        for invalid in [self.rules[0],dict(self.rules[0],id="x",terms={"exec('x')":"1"}),
                        dict(self.rules[1],id="x",threshold="NaN")]:
            with self.assertRaises(ValueError):
                portfolio(self.rules+[invalid],"2026-01-01")
