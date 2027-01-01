"""Obtain the exact evidence expected by basel_edition from BIS, or resume a partial local copy.

A newer PDF at the rolling URL is a different edition. Never use it to complete
a dated snapshot. This operator command has no write access to workspace policies.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile
import time

import httpx

from . import basel, basel_edition as edition, publications

PDF = "basel-framework.pdf"
INDEX = "index.html"


def read(url, transport):
    if url not in (basel.PDF,basel.ROOT) and not re.fullmatch(publications.BIS,url):
        raise ValueError("Unrecognised BIS URL")
    limit=32*1024**2 if url==basel.PDF else 10_000_000
    with httpx.Client(timeout=45,trust_env=False,verify=True,follow_redirects=False,transport=transport) as client:
        with client.stream("GET",url,headers={"Accept-Encoding":"identity"}) as response:
            if response.status_code!=200 or response.headers.get("content-encoding","identity")!="identity":
                raise ValueError("BIS publication unavailable")
            data=bytearray()
            for chunk in response.iter_bytes(65536):
                if len(data)+len(chunk)>limit:
                    raise ValueError("BIS publication exceeds size limit")
                data.extend(chunk)
            return bytes(data)


def check(name,data):
    if name==PDF:
        if sha256(data).hexdigest()!=edition.PDF:
            raise ValueError("BIS PDF changed. Supply the verified dated original for this edition.")
    elif name==INDEX:
        current=basel.chapter_links(data.decode("utf-8-sig"))
        expected={k:(v["url"],v["effective"]) for k,v in edition.chapters().items()}
        if current!=expected:
            raise ValueError("BIS index changed. Supply the verified dated index for this edition.")
    else:
        key=name.removesuffix(".html")
        if key not in edition.chapters() or name!=key+".html":
            raise ValueError("Unknown Basel chapter")
        edition.verify_chapter(key,data.decode("utf-8-sig"))


def acquire(folder=edition.ROOT,*,transport=None,offline=False):
    """Reuse only verified files. Interrupted copies are never visible as complete."""
    folder=Path(folder)
    if folder.is_symlink():
        raise ValueError("Invalid snapshot directory")
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    urls={PDF:basel.PDF,INDEX:basel.ROOT,**{k+".html":v["url"] for k,v in edition.chapters().items()}}
    acquired=0
    for name,url in urls.items():
        dest=folder/name
        if dest.is_symlink():
            raise ValueError("Invalid snapshot object")
        if dest.is_file():
            if dest.stat().st_size>(32*1024**2 if name==PDF else 10_000_000):
                raise ValueError("Invalid local object size")
            check(name,dest.read_bytes())
            continue
        if offline:
            raise ValueError("Missing local source "+name)
        if acquired and transport is None:
            time.sleep(1.05)
        data=read(url,transport)
        check(name,data)
        with tempfile.TemporaryDirectory(dir=folder) as temp:
            path=Path(temp)/name
            path.write_bytes(data)
            # Atomic create without replacing a source written by another process.
            os.link(path,dest)
        acquired+=1
    return dict(edition=edition.EDITION,verified=len(urls),downloaded=acquired,reused=len(urls)-acquired)


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--folder",type=Path,default=edition.ROOT)
    cli.add_argument("--offline",action="store_true")
    args=cli.parse_args()
    print(json.dumps(acquire(args.folder,offline=args.offline),sort_keys=True))
