"""Coverage must be demonstrated by occurrences, never inferred from full-text search hits."""
from collections import Counter
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import httpx

from dataguard import basel

PREFIX = "/sites/default/files/committees/bcbs/basel-framework-images/"


class SourceEvidence(unittest.TestCase):
    def test_graphical_inventory_available_without_site_and_rejects_partial_or_wrong_snapshot(self):
        from dataguard import basel_evidence as ev
        data=ev.shipped()
        self.assertEqual(len(data["assets"]),495)
        self.assertEqual(len({t["reference"] for t in data["assets"]}),225)
        self.assertEqual(len({t["page"] for t in data["assets"]}),147)
        self.assertEqual(len([v for v in data["assets"] if "source_sha256" in v]),70)
        self.assertEqual(data["pdf"],basel.PINNED)
        self.assertEqual(data["chapters"]["CRE31"]["effective"],"2023-01-01")
        for raw in [b"{}",ev.MAP.read_bytes()+b"\n"]:
            with self.assertRaises(ValueError):
                ev.checked_map(raw)
        with patch.object(ev.basel,"snapshot_bytes",side_effect=AssertionError):
            with self.assertRaises(ValueError):
                ev.read_markdown(Path("/nonexistent-basel-math"))
    def test_pinned_intrinsic_dimensions_cannot_be_substituted_by_a_new_web_revision(self):
        from dataguard import basel_evidence as ev
        sizes=ev.verified_dimensions(ev.SIZE_FILE.read_bytes())
        self.assertEqual(len(sizes),70)
        self.assertEqual(sizes["CRE56_20230101_2.svg"][:2],[200,69])
        for raw in (b"{}",ev.SIZE_FILE.read_bytes()+b"\n"):
            with self.assertRaises(ValueError):
                ev.verified_dimensions(raw)

    def test_titles_are_not_inferred_from_an_inline_chapter_reference_at_page_start(self):
        from dataguard.basel_evidence import headings
        pages=[(1,"Basel"), (2,"LCR20 Principles Version effective as of 15 December 2019"),
               (3,"LCR30 and LCR40. 20.5 The ratio"),(4,"LCR30 Liquidity Version effective as of 1 January 2023")]
        self.assertEqual(headings(pages),{"LCR20":(2,"2019-12-15"),"LCR30":(4,"2023-01-01")})
        with self.assertRaises(ValueError):
            headings(pages+[(5,pages[1][1])])

    def test_sha_and_physical_order_required_before_examining_any_images(self):
        from dataguard import basel_evidence as evidence
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            folder=root/"html"
            folder.mkdir()
            path=root/(basel.PINNED+".md")
            with patch.object(evidence,"pdf_images",side_effect=AssertionError):
                for broken in ("", "# SHA-256 "+basel.PINNED+"\n\n## Страница 2\n\n    X\n",
                        "# SHA-256 "+"d"*64+"\n\n## Страница 1\n\n    X\n"):
                    path.write_text(broken)
                    with self.assertRaises(ValueError):
                        evidence.inventory(root,folder)

    def test_unmarked_assets_and_repeated_occurrences_keep_exact_references_and_no_network(self):
        from dataguard.basel_evidence import assets
        src=PREFIX+"MAR21_20220101_199.svg"
        body=f"""<img src="https://invalid.invalid/">
          <div class="framework-paragraph mb-5" id="21.4"><h5>21.4</h5><p>one
          <img width="81" src="{src}"></p></div>
          <div class="framework-paragraph" id="21.5"><h5>21.5</h5><table><tr><td>
          <img class="bcbsformula bcbsformula-inline" src="{src}"></td></tr></table></div>"""
        items=assets("MAR21",body)
        self.assertEqual([x["reference"] for x in items],["MAR21.4","MAR21.5"])
        self.assertEqual([x["tagged"] for x in items],[False,True])
        self.assertTrue(items[1]["table"])
        self.assertEqual(items[0]["file"],items[1]["file"])
        for sneaky in (src+"/../x", src+"?x=1", "//outside.invalid"+src, src.replace("MAR21","MAR23")):
            with self.subTest(path=sneaky),self.assertRaises(ValueError):
                assets("MAR21",body.replace(src,sneaky))
        with self.assertRaises(ValueError):
            assets("MAR21",body.replace("framework-paragraph","other"))

    def test_no_positional_shift_after_extra_or_missing_image_or_inconsistent_chapter(self):
        from dataguard.basel_evidence import align
        one=dict(reference="CRE31.1",file="CRE31_20220101_1.svg",width=100,height=100)
        two=dict(reference="CRE31.2",file="CRE31_20220101_2.svg",width=600,height=40)
        a=dict(width=180,height=180,page=5,image=1)
        b=dict(width=1020,height=68,page=6,image=1)
        self.assertEqual([i["reference"] for i in align("CRE31",[one,two],[a,b])],["CRE31.1","CRE31.2"])
        for html,pdf in [([one],[a,b]),([one,two],[b,a]),([dict(one,reference="CRE33.1")],[a]),([one,two],[a,a])]:
            with self.assertRaises(ValueError):
                align("CRE31",html,pdf)

    def test_table_only_illustrations_are_not_attributed_to_numbered_paragraphs(self):
        from dataguard.basel_evidence import assets
        markup=f'<div class="framework-paragraph" id="TABLE.2"><img src="{PREFIX}DIS85_20190101_1.svg"></div>'
        info,=assets("DIS85",markup)
        self.assertEqual(info["reference"],"DIS85.TABLE.2")
        self.assertTrue(info["table"])
        with self.assertRaises(ValueError):
            assets("DIS85",markup.replace("TABLE.2","TABLE.9"))

    def test_external_dimension_check_never_sends_customer_or_pdf_data_and_rejects_redirects(self):
        from dataguard.basel_evidence import source_size
        asset="CRE56_20230101_2.svg"
        requested=[]
        def verify(request):
            requested.append(str(request.url))
            self.assertEqual(request.method,"GET")
            self.assertEqual(request.read(),b"")
            self.assertEqual(str(request.url),"https://www.bis.org"+PREFIX+asset)
            self.assertNotIn("authorization",request.headers)
            self.assertNotIn("cookie",request.headers)
            return httpx.Response(200,headers={"content-type":"image/svg+xml"},
                content=b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 170 36"></svg>')
        with httpx.Client(transport=httpx.MockTransport(verify)) as client:
            for name in ("../"+asset,asset+"?secret","http://invalid.invalid/"+asset,"", "x.svg"):
                with self.assertRaises(ValueError):
                    source_size(client,name)
            self.assertEqual(source_size(client,asset)[:2],[170,36])
        self.assertEqual(len(requested),1)
        for reply in [httpx.Response(302,headers={"location":"https://invalid.invalid/"}),
                      httpx.Response(200,content=b"not an image"),
                      httpx.Response(200,headers={"content-type":"image/svg+xml"},content=b'<!DOCTYPE svg><svg/>'),
                      httpx.Response(200,headers={"content-type":"image/svg+xml"},content=b'<svg viewBox="0 0 10 0"/>')]:
            with httpx.Client(transport=httpx.MockTransport(lambda req:reply)) as client,self.assertRaises(ValueError):
                source_size(client,asset)

    def test_all_physical_pages_and_all_numbered_chapters_in_both_pinned_local_sources(self):
        from dataguard import basel_evidence as ev
        if not (ev.CHAPTERS/"index.html").exists() or not (ev.MARKDOWN/(basel.PINNED+".md")).exists():
            self.skipTest("Independent build from local public BIS archive")
        data=ev.inventory()
        self.assertEqual(data,ev.shipped())
        self.assertEqual(data["pdf"],basel.PINNED)
        self.assertEqual(data["pages"],1430)
        self.assertEqual(len(data["chapters"]),124)
        self.assertEqual(sum(r["paragraphs"] for r in data["chapters"].values()),3460)
        self.assertEqual(data["chapters"]["LCR30"]["start_page"],825)
        items=data["assets"]
        self.assertEqual(len(items),495)
        self.assertEqual(sum(r["tagged"] for r in items),235)
        self.assertEqual(len(set(x["file"] for x in items)),494)
        self.assertEqual(len(set(x["id"] for x in items)),495)
        self.assertEqual(len({(i["page"],i["image"]) for i in items}),495)
        self.assertEqual(Counter(a["reference"] for a in items)["CRE31.5"],4)
        self.assertEqual({a["page"] for a in items if a["reference"]=="CRE31.5"},{265})
        self.assertEqual({a["page"] for a in items if a["reference"]=="LCR20.4"},{823})
        self.assertEqual(sum(x["file"].endswith(".png") for x in items),7)
        self.assertEqual(len({a["reference"][:5] for a in items}),35)
        self.assertTrue(all(len(x["image_sha256"])==64 for x in items))
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(ev,"ASSETS",Path(tmp)):
                ev.extract_images(data)
                images=list(Path(tmp).glob("*.png"))
                self.assertEqual(len(images),495)
                self.assertTrue(all(p.read_bytes().startswith(b"\x89PNG") for p in images))
                data["assets"][0]["image_sha256"]="0"*64
                with self.assertRaises(ValueError):
                    ev.extract_images(data)
