"""Fetch only RFSD v3.1.0, CC BY 4.0, https://doi.org/10.5281/zenodo.22257046.

Hashes and byte counts from the LFS tree at the following Hugging Face revision.
Standalone local research tool. It never accepts a URL or reads any workspace.
"""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
from urllib.parse import urlsplit

import httpx

REVISION = "d077893bb86d7d6b3634fd6a3ca131f20e27c964"
BATCH = "https://huggingface.co/datasets/irlspbru/RFSD.git/info/lfs/objects/batch"
CDN = "https://us.aws.cdn.hf.co/xet-bridge-us/67811eec51c64082940c0aed/"
FILES = {int(k):v for k,v in json.loads(Path(__file__).with_name("rfsd_3_1.json").read_text()).items()}
ROOT = Path("var/rfsd")


def _valid(path, spec):
    if path.is_symlink() or not path.is_file() or path.stat().st_size != spec["size"]:
        return False
    with path.open("rb") as src:
        return hashlib.file_digest(src,"sha256").hexdigest() == spec["sha256"]


def verified(year, root=ROOT):
    if type(year) is not int or year not in FILES:
        raise ValueError("Нет такого года в RFSD 3.1.0.")
    path=root/f"{year}.parquet"
    if not _valid(path,FILES[year]):
        raise ValueError("Раздел RFSD ещё не проверен.")
    return path


def _url(spec, transport):
    oid, size = spec["sha256"], spec["size"]
    data = {"operation":"download","transfers":["basic"],"objects":[{"oid":oid,"size":size}]}
    content = "application/vnd.git-lfs+json"
    headers = {"Accept":content,"Content-Type":content,"Accept-Encoding":"identity"}
    with httpx.Client(verify=True,trust_env=False,follow_redirects=False,timeout=30,transport=transport) as client:
        with client.stream("POST",BATCH,json=data,headers=headers) as res:
            if res.status_code!=200 or res.headers.get("content-encoding","identity")!="identity":
                raise ValueError
            raw=bytearray()
            for chunk in res.iter_bytes(8192):
                if len(raw)+len(chunk)>32768:
                    raise ValueError
                raw.extend(chunk)
    metadata=json.loads(raw)
    item,=metadata["objects"]
    if metadata["transfer"]!="basic" or item["oid"]!=oid or item["size"]!=size:
        raise ValueError
    url=item["actions"]["download"]["href"]
    # No redirect, no user-selected hosts, no forwarded client headers or cookies.
    if not url.startswith(CDN+spec["xet"]+"?") or not urlsplit(url).query or "#" in url or not url.isprintable():
        raise ValueError
    return url


def fetch(year, root=ROOT, *, transport=None):
    if type(year) is not int or year not in FILES:
        raise ValueError("Нет такого года в RFSD 3.1.0.")
    spec=FILES[year]
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    target=root/f"{year}.parquet"
    if _valid(target,spec):
        return target
    try:
        url=_url(spec,transport)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            part=Path(tmp)/"data.part"
            size=0
            started=time.monotonic()
            digest=hashlib.sha256()
            # A high-level Httpx client logs every URL at INFO, including CDN signatures.
            # Send one request directly on a fresh transport, with no redirects or cookies.
            request=httpx.Request("GET",url,headers={"Accept-Encoding":"identity"},
                                  extensions={"timeout":httpx.Timeout(90).as_dict()})
            with transport or httpx.HTTPTransport(verify=True,trust_env=False,retries=0) as channel:
                with closing(channel.handle_request(request)) as res, part.open("xb") as file:
                    if res.status_code!=200 or res.headers.get("content-encoding","identity")!="identity":
                        raise ValueError
                    if int(res.headers.get("content-length",spec["size"]))!=spec["size"]:
                        raise ValueError
                    for chunk in res.iter_bytes(256*1024):
                        size+=len(chunk)
                        if size>spec["size"] or time.monotonic()-started>3600:
                            raise ValueError
                        digest.update(chunk)
                        file.write(chunk)
            if size!=spec["size"] or digest.hexdigest()!=spec["sha256"]:
                raise ValueError
            part.chmod(0o600)
            os.replace(part,target)
    except (httpx.HTTPError,OSError,KeyError,ValueError,TypeError,AttributeError) as error:
        # Never pass URLs from a signed CDN link or raw response text into logs.
        raise ValueError("Раздел RFSD недоступен или повреждён. "+type(error).__name__) from None
    return target


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("year",type=int,choices=sorted(FILES),nargs="+")
    failures=[]
    for year in dict.fromkeys(parser.parse_args().year):
        try:
            path=fetch(year)
            print(year, "verified", path.stat().st_size, flush=True)
        except ValueError as error:
            print(year,str(error),flush=True)
            failures.append(year)
    return int(bool(failures))


if __name__=="__main__":
    raise SystemExit(main())
