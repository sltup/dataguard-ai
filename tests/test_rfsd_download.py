"""Only pinned RFSD release files may enter the offline benchmark."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx
from dataguard import rfsd_download as source


class PublicDataset(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.payload = b"PAR1 public synthetic dataset PAR1"
        self.sha = hashlib.sha256(self.payload).hexdigest()
        self.file = dict(size=len(self.payload), sha256=self.sha, xet="a"*64)
        self.url = "https://us.aws.cdn.hf.co/xet-bridge-us/67811eec51c64082940c0aed/"+"a"*64+"?example=hidden"
        self.calls = []
        self.status = 200
        self.returned = self.payload

    def send(self, request):
        self.calls.append(request)
        self.assertNotIn("cookie",request.headers)
        self.assertNotIn("authorization",request.headers)
        if request.method=="POST":
            self.assertEqual(str(request.url),"https://huggingface.co/datasets/irlspbru/RFSD.git/info/lfs/objects/batch")
            self.assertEqual(json.loads(request.content),dict(operation="download",transfers=["basic"],
                objects=[dict(oid=self.sha,size=len(self.payload))]))
            return httpx.Response(200,headers={"set-cookie":"sample=do-not-forward"},json=dict(transfer="basic",
                objects=[dict(oid=self.sha,size=len(self.payload),actions={"download":{"href":self.url}})]))
        return httpx.Response(self.status,content=self.returned)

    def download(self):
        with patch.dict(source.FILES,{2025:self.file}):
            return source.fetch(2025,self.root,transport=httpx.MockTransport(self.send))

    def test_only_local_complete_matching_file_is_cached(self):
        path = self.download()
        self.assertEqual(path.read_bytes(),self.payload)
        self.assertFalse(path.stat().st_mode & 0o077)
        self.assertEqual(self.download(),path)
        self.assertEqual(len(self.calls),2)
        self.assertEqual(path.name,"2025.parquet")
        path.write_bytes(b"PAR1"+b"x"*(len(self.payload)-8)+b"PAR1")
        self.assertEqual(self.download().read_bytes(),self.payload)
        self.assertEqual(len(self.calls),4)

    def test_signed_link_is_not_copied_to_http_library_logs(self):
        with self.assertLogs("httpx", level="INFO") as observed:
            self.download()
        self.assertIn("/info/lfs/objects/batch",str(observed.output))
        self.assertFalse(any("hidden" in entry for entry in observed.output))

    def test_does_not_follow_links_to_other_hosts_or_other_dataset_paths(self):
        first = self.url
        for link in (first.replace("https:","http:"),first.replace("hf.co","hf.co.example.com"),
                     first.replace("https://","https://guest@"),first.replace("6781","6782"),
                     first.replace("a"*64,"b"*64),first+"#secret",first.replace(".co/",".co:8443/")):
            with self.subTest():
                self.url=link
                self.calls.clear()
                with self.assertRaises(ValueError) as raised:
                    self.download()
                self.assertEqual(len(self.calls),1)
                self.assertNotIn("hidden",str(raised.exception))
                self.assertFalse(list(self.root.iterdir()))

    def test_oversize_corruption_non_200_or_timeout_never_replaces_verified_predecessor(self):
        dest=self.root/"2025.parquet"
        dest.write_bytes(b"old")
        for self.status,self.returned in ((200,b"X"*len(self.payload)),(200,self.payload+b"+"),
                                         (200,self.payload[:8]),(302,self.payload),(503,b"service response")):
            with self.subTest(code=self.status):
                with self.assertRaises(ValueError) as raised:
                    self.download()
                self.assertNotIn("hidden",str(raised.exception))
                self.assertEqual(list(self.root.iterdir()),[dest])
                self.assertEqual(dest.read_bytes(),b"old")
        with patch.object(self,"send",side_effect=httpx.ReadTimeout("confidential")):
            with self.assertRaises(ValueError) as raised:
                self.download()
            self.assertNotIn("confidential",str(raised.exception))

    def test_only_published_years_and_exact_byte_sizes(self):
        self.assertEqual(set(source.FILES),set(range(2011,2026)))
        self.assertEqual(sum(f["size"] for f in source.FILES.values()),7698421535)
        for f in source.FILES.values():
            self.assertRegex(f["sha256"],r"^[a-f0-9]{64}$")
            self.assertRegex(f["xet"],r"^[a-f0-9]{64}$")
        with self.assertRaises(ValueError):
            source.fetch(2027,self.root,transport=httpx.MockTransport(self.send))
        self.assertEqual(self.calls,[])
