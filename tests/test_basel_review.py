"""Offline provenance, scoring boundaries and resumable public snapshots."""
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from dataguard import basel, basel_edition as edition, basel_review as review, basel_snapshot as snapshot


class BaselReview(unittest.TestCase):
    def test_examples_are_not_executable_and_dependency_does_not_count_as_direct_coverage(self):
        passage = "For example, the ratio may be 20% if the national discretion is used."
        result = review.triage(passage,[])
        self.assertIn("local",result["tags"])
        self.assertIn("quantity",result["tags"])
        self.assertEqual(result["case"],"illustration")
        self.assertEqual(review.triage("Banks shall document their process.",[])["case"],"qualitative")
        self.assertEqual(review.triage("The threshold is 10%.",[])["case"],"quantitative")
        self.assertEqual(review.triage(passage,["rule"])["case"],"linked")
        self.assertEqual(set(review.FAMILIES),{k[:3] for k in edition.chapters()})

    def test_dis51_old_and_current_columns_remain_distinguishable(self):
        row={"id":"DIS51-B00039"}
        binding={"keys":["old","new"],"formula":"CVA1_r3_b = OV1_r10_a"}
        catalogue={"old":dict(valid_from="2026-01-01",valid_to="2027-01-01",expression=binding["formula"]),
                   "new":dict(valid_from="2027-01-01",valid_to="2028-01-01",expression="CVA1_r3_b = OV1_r10_c")}
        detail=review.expression(row,binding,catalogue)
        self.assertEqual(detail["current_keys"],["new"])
        self.assertEqual(detail["source_formula_2026"],binding["formula"])
        self.assertIn("OV1_r10_c",detail["formula"])
        catalogue["new"]["expression"]=binding["formula"]
        with self.assertRaises(ValueError):
            review.expression(row,binding,catalogue)

    def test_acquisition_stops_on_missing_mismatched_or_redirected_pdf(self):
        folder=Path(self.enterContext(tempfile.TemporaryDirectory()))
        for response in (httpx.Response(200,content=b"wrong"),
                         httpx.Response(302,headers={"Location":"https://untrusted.invalid/"})):
            with self.assertRaises(ValueError):
                snapshot.acquire(folder,transport=httpx.MockTransport(lambda req:response))
            self.assertFalse((folder/snapshot.PDF).exists())
        with self.assertRaises(ValueError):
            snapshot.read("https://www.bis.org:443@untrusted.invalid/",None)
        with self.assertRaises(ValueError):
            snapshot.acquire(folder,offline=True)
        existing=folder/snapshot.PDF
        existing.write_bytes(b"earlier")
        with self.assertRaises(ValueError):
            snapshot.acquire(folder,offline=True)
        self.assertEqual(existing.read_bytes(),b"earlier")

    def test_partial_download_resumes_without_replacing_verified_sources(self):
        folder=Path(self.enterContext(tempfile.TemporaryDirectory()))
        pdf=b"%PDF-local-synthetic"
        key="RBC20"
        meta=edition.chapters()[key]
        path=meta["url"].replace("https://www.bis.org","")
        requests=[]
        def serve(req):
            url=str(req.url)
            requests.append(url)
            self.assertNotIn("cookie",req.headers)
            self.assertNotIn("authorization",req.headers)
            if url==basel.PDF:
                return httpx.Response(200,content=pdf,headers={"Set-Cookie":"untrusted=ignore"})
            if url==basel.ROOT:
                return httpx.Response(200,text=f'<a href="{path}">Source</a>')
            if len(requests)==3:
                return httpx.Response(503)
            self.assertEqual(url,meta["url"])
            return httpx.Response(200,text="confirmed")
        with (patch.object(edition,"PDF",sha256(pdf).hexdigest()),
              patch.object(edition,"chapters",return_value={key:meta}),
              patch.object(edition,"verify_chapter") as verify):
            with self.assertRaises(ValueError):
                snapshot.acquire(folder,transport=httpx.MockTransport(serve))
            self.assertTrue((folder/snapshot.INDEX).is_file())
            self.assertFalse((folder/(key+".html")).exists())
            result=snapshot.acquire(folder,transport=httpx.MockTransport(serve))
            self.assertEqual(result["reused"],2)
            self.assertEqual(result["downloaded"],1)
            verify.assert_called_once_with(key,"confirmed")
            self.assertEqual(snapshot.acquire(folder,offline=True)["downloaded"],0)
            self.assertEqual(requests,[basel.PDF,basel.ROOT,meta["url"],meta["url"]])

    @unittest.skipUnless((edition.ROOT/"bilingual.jsonl").exists(),"requires verified local January bilingual index")
    def test_complete_local_coverage_register_rebinds_originals(self):
        folder=Path(self.enterContext(tempfile.TemporaryDirectory()))
        report=review.build(dest=folder)
        self.assertEqual(report["paragraphs"],3460)
        self.assertEqual(sum(report["cases"].values()),3460)
        self.assertEqual(report["expressions"]["with_method"],401)
        self.assertEqual(report["principles"],{"E":236,"A":9})
        with (folder/"basel-paragraphs.jsonl").open(encoding="utf-8") as source:
            self.assertTrue(all(json.loads(line)["review_only"] for line in source))
