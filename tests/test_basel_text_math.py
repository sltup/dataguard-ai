"""Structured mathematical evidence from the entire frozen Basel publication."""

from collections import Counter
import unittest

from dataguard import basel_evidence as evidence


def chapter(*items):
    return '<div class="chapters-content">'+"".join(
        f'<div class="framework-paragraph" id="{key}"><div class="paragraph-body">{body}</div></div>'
        for key,body in items)+'</div>'


class TextInventory(unittest.TestCase):
    def test_fragment_outside_its_markdown_paragraph_is_never_used_for_location(self):
        from dataguard.basel_text_math import blocks,align
        x=blocks("RBC30",chapter(("30.4","<p>First capital table</p><p>&gt;7.0% | 0%</p>"),
                                 ("30.18","<p>Repeated capital table</p><p>&gt;7.0% | 0%</p>"
                                          "<p>&gt;7.0% | 40%</p><p>First capital table</p>")))
        align(x,[(158,"First capital table >7.0% 0%"),
                 (167,"Repeated capital table >7.0% 0% <7.0% 40%")],
              {"RBC30.4":(158,158),"RBC30.18":(167,167)})
        self.assertEqual([r["page"] for r in x],[158,158,167,167,167,167])
        self.assertEqual(x[1]["match"],"literal")
        self.assertEqual(x[3]["match"],"literal")
        self.assertEqual(x[4]["match"],"paragraph")
        self.assertEqual(x[5]["match"],"paragraph")

    def test_equalities_must_agree_with_numbered_paragraph_even_when_the_wording_matches(self):
        from dataguard.basel_text_math import align,blocks
        x=blocks("RBC20",chapter(("20.3","<p>RWA = market plus credit</p>")))
        with self.assertRaises(ValueError):
            align(x,[(144,"20.3 different text"),(145,"RWA = market plus credit")],{"RBC20.3":(144,144)})

    def test_repeated_values_are_disambiguated_with_same_page_context(self):
        from dataguard.basel_text_math import blocks, align
        x=blocks("CAP99",chapter(("99.1","<p>First senior row</p><p>Junior 100</p><p>First table ends</p>"),
                                 ("99.2","<p>Next senior row</p><p>Junior 100</p><p>Next table ends</p>")))
        align(x,[(5,"First senior row Junior 100 First table ends"),(9,"Next senior row Junior 100 Next table ends")])
        self.assertEqual([(r["page"],r["match"]) for r in x if r["text"]=="Junior 100"],
                         [(5,"context"),(9,"context")])

    def test_published_text_annotations_include_all_signs_without_requiring_raw_archive(self):
        from dataguard import basel_text_math as tm
        rows=tm.shipped()
        self.assertGreaterEqual(len(rows),324)
        self.assertEqual(sum(r["signs"] for r in rows),315)
        self.assertEqual(len([r for r in rows if r["signs"]]),215)
        by_id={r["id"]:r for r in rows}
        self.assertEqual(by_id["CRE99-B00081"]["page"],519)
        self.assertEqual(by_id["CRE99-B00170"]["page"],524)
        self.assertEqual({by_id[x]["page"] for x in ("DIS20-B00205","DIS50-B00109")},{1151,1276})
        self.assertTrue(all(not r["automatic"] and r["kind"] not in ("review","diagram") for r in rows))
        self.assertEqual(by_id["DIS60-B00085"]["expressions"][0]["text"],
                         "FC = mean(abs(NetPL_trading))+mean(abs(NetPL_banking))")
        for contents in [tm.MAP.read_bytes()+b" ",tm.MAP.read_bytes()[:-3]]:
            with self.assertRaises(ValueError):
                tm.checked(contents,tm.NOTES.read_bytes())
        with self.assertRaises(ValueError):
            tm.checked(tm.MAP.read_bytes(),tm.NOTES.read_bytes().replace(b"MR2_r16",b"MR2_r12"))

    def test_reviewed_equations_have_no_embedded_fragments_and_no_implicit_authority(self):
        from dataguard.basel_text_math import blocks, align, reviewed
        x=blocks("CRE99",chapter(("99.19","<p>First rate = 20 + 15 = 35 and second rate = 40</p>"),
                                 ("99.20","<p>The threshold is at least 3%</p>")))
        align(x,[(42,"First rate = 20 + 15 = 35 and second rate = 40. The threshold is at least 3%")])
        notes=("CRE99-B00001\tillustration\tПервая ставка\tFirst rate\tR = 20+15 = 35\n"
               "CRE99-B00001.2\tillustration\tВторая ставка\tSecond rate\tS = 40\n")
        a,b=reviewed(x,notes)
        self.assertEqual(a["reference"],"CRE99.19")
        self.assertEqual(a["signs"],3)
        self.assertEqual(b["signs"],0)
        self.assertEqual(a["source_sha256"],x[0]["digest"])
        self.assertFalse(a["automatic"])
        self.assertNotIn("First rate = 20",str(a))
        self.assertEqual(a["expressions"][0]["arithmetic"]["status"],"exact")
        for invalid in ("",notes+notes,notes.replace("00001","00002"),notes.replace("20+15","open()"),
                        notes.replace("00001.2","00001.4")):
            with self.assertRaises(ValueError):
                reviewed(x,invalid)

    def test_column_reading_order_is_verified_with_both_cells_not_just_page_number(self):
        from dataguard.basel_text_math import align
        rows=[dict(key="CAP99-B00043",reference="CAP99.6",table=1,row=2,
                   text="Consolidated capital (d) = (c) * (b)/(a) | Amount in consolidated capital (e) = (b) – (d)")]
        align(rows,[(132,"(a) (e) = (b) – (b) (d) (d) =(c) * (b)/(a) Common Equity")])
        self.assertEqual(rows[0]["equals"],[132,132])
        with self.assertRaises(ValueError):
            align(rows,[(132,"(a) (e) = (b) – (b) (d) (d) =(c) * (x)/(a) Common Equity")])


    def test_equations_span_styles_not_scripts_footnote_indices_or_image_titles(self):
        from dataguard.basel_text_math import blocks
        rows=blocks("CRE99",chapter(("99.19",'<p>a<sub>k</sub><strong> = </strong>b<sup>2</sup> + c <img alt="foo=37"></p>'),
                                    ("(3)",'<p>R = 19 + 21 = 40</p><script>leak=1</script>'),
                                    ("",'<h4>Floor = 3% or more</h4>'),
                                    ("99.20",'<p>At least 25% of exposures.</p>')))
        self.assertEqual(len(rows),4)
        self.assertIn("a_{k} = b^{2} + c",rows[0]["text"])
        self.assertEqual(rows[1]["reference"],"CRE99.19(3)")
        self.assertEqual(rows[1]["anchor"],"99.19")
        self.assertEqual(rows[2]["anchor"],"99.20")
        self.assertEqual(sum(r["text"].count("=") for r in rows),4)
        self.assertEqual([r["location"] for r in rows],["paragraph","subpoint","heading","paragraph"])
        self.assertIn("bound",rows[-1]["tags"])
        self.assertTrue(all(not r["automatic"] for r in rows))
        self.assertNotIn("leak",str(rows))

    def test_unambiguous_table_coordinates_and_disclosure_linkages(self):
        from dataguard.basel_text_math import blocks
        src=chapter(("TABLE.1",'<table><tr><th>Capital</th><th>Formula</th></tr>'
                    '<tr><td>Tier one</td><td><span>A</span> = B + C</td></tr>'
                    '<tr><td colspan="2"><p>Amount in [KM1:1/a] is equal to [CC1:29/a]</p>'
                    '<p>Amount in [KM1:2/a] is equal to [CC1:45/a]</p></td></tr></table>'))
        rows=blocks("DIS20",src)
        self.assertEqual(rows[1]["reference"],"DIS20.TABLE.1")
        self.assertEqual(rows[1]["anchor"],"TABLE.1")
        self.assertEqual(rows[1]["table"],1)
        self.assertEqual(rows[1]["row"],2)
        self.assertIn("equation",rows[1]["tags"])
        self.assertEqual(sum("link" in r["tags"] for r in rows),2)
        self.assertEqual(len({r["key"] for r in rows}),len(rows))

    def test_do_not_silently_drop_or_relocate_equal_signs_on_page_boundaries(self):
        from dataguard.basel_text_math import align, blocks
        src=chapter(("20.1","<p>First rate = total loss divided by capital.</p>"),
                    ("20.2","<p>Second ratio = minimum of outstanding and collateral.</p>"))
        rows=blocks("RBC20",src)
        a=(10,"20.1 First rate = total loss divided by capital.")
        b=(11,"20.2 Second ratio = minimum of outstanding and collateral.")
        align(rows,[a,b])
        self.assertEqual([r["equals"] for r in rows],[[10],[11]])
        self.assertEqual([r["page"] for r in rows],[10,11])
        self.assertTrue(all("calculation" in r["tags"] for r in rows))
        with self.assertRaises(ValueError):
            align(rows,[a])
        with self.assertRaises(ValueError):
            align(rows,[a,(11,"unrelated text = 123")])
        self.assertTrue(all("script" not in str(r) for r in rows))

    def test_all_chapters_and_non_numbered_material(self):
        from dataguard.basel_text_math import inventory, manifest, MAP, NOTES
        if not (evidence.CHAPTERS/"index.html").is_file() or not (evidence.MARKDOWN/(evidence.basel.PINNED+".md")).exists():
            self.skipTest("Requires the local frozen Markdown and HTML sources")
        rows=inventory()
        self.assertEqual(len({x["key"] for x in rows}),len(rows))
        self.assertEqual(len({x["chapter"] for x in rows}),124)
        from dataguard.basel_markdown import passages
        mapping={ref:(s,t) for ref,s,t,_,_ in passages(evidence.read_markdown()[0])}
        for r in rows:
            if span:=mapping.get(r["reference"].split("(")[0]):
                self.assertTrue(span[0]<=r["page"]<=r["last"]<=span[1],r["key"])
        self.assertTrue(all(r["page"]==167 for r in rows if r["reference"]=="RBC30.18"))
        self.assertEqual(len({x["reference"] for x in rows if x["location"]=="disclosure"}),81)
        self.assertEqual(Counter(page for x in rows for page in x["equals"]),
                         Counter(page for page,text in evidence.read_markdown()[0] for _ in range(text.count("="))))
        self.assertEqual(sum(len(x["equals"]) for x in rows),315)
        self.assertEqual(sum(len(x["equals"]) for x in rows if x["location"]=="paragraph"),298)
        self.assertEqual(sum(len(x["equals"]) for x in rows if x["reference"]=="CRE99.19(3)"),4)
        self.assertEqual(sum(len(x["equals"]) for x in rows if x["location"]=="heading"),2)
        self.assertTrue(all(not x["automatic"] for x in rows))
        self.assertTrue(all(x["page"]<=x["last"] for x in rows))
        self.assertTrue(any(x["chapter"]=="DIS75" and "link" in x["tags"] for x in rows))
        self.assertEqual(manifest(rows,NOTES.read_bytes()),MAP.read_bytes())
        self.assertTrue(any(x["key"]=="DIS50-B00048" and "link" in x["tags"] for x in rows))
