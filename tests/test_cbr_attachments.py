from contextlib import closing
import io
import json
from pathlib import Path
import sqlite3
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch,Mock
import zipfile

from dataguard import cbr
from dataguard.public_ocr import sha


def fake_doc():
    # Physical order differs from CP order. Endnotes after ccpText must not leak into the main body.
    word=bytearray(4096)
    parts=[("Норматив ",False,2000),("Н2",True,1200),(" и ликвидность.\r",False,2500),
           ("DO_NOT_PUBLISH",True,2900)]
    struct.pack_into("<HH6xH",word,0,0xa5ec,193,0x200)
    struct.pack_into("<II",word,24,1024,3100)
    struct.pack_into("<I",word,76,sum(len(v) for v,_,_ in parts[:-1]))
    positions=[0]
    rows=b""
    for text,compressed,offset in parts:
        raw=text.encode("cp1251" if compressed else "utf-16le")
        word[offset:offset+len(raw)]=raw
        positions.append(positions[-1]+len(text))
        rows+=struct.pack("<HIH",0,(offset*2)|0x40000000 if compressed else offset,0)
    plc=struct.pack("<5I",*positions)+rows
    clx=b"\x02"+struct.pack("<I",len(plc))+plc
    struct.pack_into("<II",word,0x1a2,3,len(clx))
    return word,b"abc"+clx


def bundle(name="issue.doc",extra=False):
    data=io.BytesIO()
    with zipfile.ZipFile(data,"w") as z:
        z.writestr(name,b"synthetic")
        if extra:
            z.writestr("other.doc",b"irrelevant")
    return data.getvalue()


class PublicIssues(unittest.TestCase):
    def test_native_offsets_and_logical_order_without_office_processes_or_endnotes(self):
        from dataguard.cbr_attachments import decode_story
        word,table=fake_doc()
        with patch("subprocess.run",side_effect=AssertionError):
            text=decode_story(word,table)
        self.assertEqual(text,"Норматив Н2 и ликвидность.\r")
        self.assertNotIn("DO_NOT",text)

    def test_short_tables_duplicate_positions_bad_offsets_and_encrypted_docs_fail_closed(self):
        from dataguard.cbr_attachments import decode_story
        word,table=fake_doc()
        for source,index,fmt,value in [
            ("word",0,"H",0),("word",2,"H",196),("word",10,"H",0x300),
            ("word",76,"I",9999999),("word",0x1a2,"I",len(table)+10),
            ("table",3,"B",7),("table",4,"I",700),("table",12,"I",0),("table",8,"I",2),
            ("table",30,"I",len(word)-1),("table",30,"I",5),("table",30,"I",1<<31)]:
            w,t=bytearray(word),bytearray(table)
            struct.pack_into("<"+fmt,w if source=="word" else t,index,value)
            with self.subTest(source=source,index=index,value=value),self.assertRaises(ValueError):
                decode_story(w,t)
        with self.assertRaises(ValueError):
            decode_story(word[:32],table)
        with self.assertRaises(ValueError):
            decode_story(word,table[:-1])

    def test_legacy_cyrillic_body_respects_its_own_character_count_and_skips_trailer(self):
        from dataguard.cbr_attachments import decode_story
        word=bytearray(2048)
        text="ВЕСТНИК БАНКА РОССИИ\rГлава 1. Депозиты."
        encoded=text.encode("cp1251")+b"xyz"
        for version in (101,104):
            struct.pack_into("<HH6xH",word,0,0xa5dc,version,0x1c)
            struct.pack_into("<II",word,24,768,768+len(encoded))
            struct.pack_into("<I",word,52,len(text))
            word[768:768+len(encoded)]=encoded
            self.assertEqual(decode_story(word,None),text)
            struct.pack_into("<H",word,0,0xa5ec)
            with self.assertRaises(ValueError):
                decode_story(word,None)
            struct.pack_into("<H",word,0,0xa5dc)
            struct.pack_into("<I",word,52,len(text)+25)
            with self.assertRaises(ValueError):
                decode_story(word,None)

    def test_field_instructions_and_unbalanced_fields_are_never_visible(self):
        from dataguard.cbr_attachments import visible
        text=visible("До \x13HYPERLINK remote\x14текст \x13EMBED outside\x14ссылки\x15\x15 после.\x07Сальдо\rСтрока.")
        self.assertIn("текст ссылки",text)
        self.assertIn("Сальдо",text)
        self.assertNotRegex(text,"EMBED|HYPERLINK|remote|outside")
        for raw in ("\x13bad", "after\x15", "\x14partial"):
            with self.assertRaises(ValueError):
                visible(raw)

    def test_sections_keep_identifiers_and_nearby_evidence_together(self):
        from dataguard import cbr_attachments as ca
        prefix="Раздел и условия. " * 540 + "\r"
        parts=prefix+"я"*(9997-len(prefix))+" 220-И. Пример со ссылкой.\r"+"а"*21000
        with patch.object(ca,"word_text",return_value=parts):
            _,sections=ca.unpack(bundle())
        self.assertIn("220-И. Пример со ссылкой.","|".join(sections))
        self.assertEqual("".join(sections),ca.visible(parts))
        self.assertTrue(all(0<len(s)<=10000 for s in sections))

    def test_closed_zip_scope_and_wrong_hash_stop_before_reading_contents(self):
        from dataguard import cbr_attachments as ca
        for raw in (bundle(extra=True),bundle("../wrong.doc"),bundle("file.docx"),bundle("doc.exe")):
            with patch.object(ca,"word_text",side_effect=AssertionError),self.assertRaises(ValueError):
                ca.unpack(raw)

    def test_multiple_records_for_a_whole_issue_yield_one_markdown_and_never_approve_a_rule(self):
        from dataguard import cbr_attachments as ca,regulatory_corpus
        from dataguard.discovery import discover
        root=Path(self.enterContext(TemporaryDirectory()))
        folder=root/"cbr"
        (folder/"files").mkdir(parents=True)
        with closing(sqlite3.connect(folder/"index.sqlite3")) as db,db:
            db.execute("CREATE TABLE acts(id,number,url,status,digest)")
            for i in ("1","2"):
                row={"id":i,"url":"https://cbr.ru/na/"+i}
                f=cbr.local_path(row,folder).with_suffix(".attachment")
                f.write_bytes(bundle())
                digest=sha(f)
                db.execute("INSERT INTO acts VALUES(?,?,?,?,?)",(i,"999-П",row["url"],"attachment",digest))
        with patch.object(ca,"word_text",return_value="ВЕСТНИК БАНКА РОССИИ\rСм. 220-И.\rСумма резерва не должна превышать доход.") as decoder:
            result=ca.build(root)
            self.assertEqual(decoder.call_count,1)
        self.assertEqual((result["archives"],result["cards"],result["documents"]),(1,2,1))
        self.assertEqual(result.get("candidates",0),0)
        hits=discover(root/"knowledge","220-И")
        self.assertTrue(hits["items"])
        self.assertEqual(hits["items"][0]["match"],"mention")
        self.assertEqual(hits["items"][0]["quality"],"review")
        self.assertNotIn("parallel_key",hits["items"][0])
        self.assertFalse(discover(root/"knowledge","999-П")["items"])
        self.assertFalse(regulatory_corpus.search(root/"knowledge","Сумма резерва"))
        folder=root/"knowledge/annex"
        manifest=json.loads((folder/"manifest.json").read_text())
        self.assertEqual(manifest[0]["container"],digest)
        self.assertEqual(manifest[0]["cards"],["1","2"])
        self.assertEqual(manifest[0]["markdown"],sha(folder/"markdown"/(manifest[0]["digest"]+".md")))
        f.write_bytes(b"bad")
        with patch.object(ca,"word_text",side_effect=AssertionError),self.assertRaises(ValueError):
            ca.build(root)
        self.assertEqual(discover(root/"knowledge","220-И")["total"],hits["total"])
