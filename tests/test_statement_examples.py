"""All website examples run through all five local import readers."""
from io import BytesIO
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from openpyxl import Workbook

from dataguard import finance_controls, statement_monitor, structured_source
from dataguard.excel_source import import_csv, import_workbook


class Examples(unittest.TestCase):
    def setUp(self):
        from dataguard import statement_examples
        self.module=statement_examples
        self.cards=statement_monitor.catalog()

    def test_examples_are_deterministic_only_synthetic_and_match_the_manual_register(self):
        pack=self.module.archive()
        self.assertEqual(self.module.archive(),pack)
        with ZipFile(BytesIO(pack)) as files:
            self.assertEqual(len(files.namelist()),len(self.cards)+1)
            text=files.read("README.md").decode()
            self.assertTrue("единый результат со знаком" in text)
            self.assertTrue("«РСБУ»" in text and "«Связи форм и остатков»" in text)
            self.assertEqual((Path(__file__).parents[1]/"docs/STATEMENT_CHECKS.md").read_text(),text)
            for card in self.cards:
                name=card["key"]+".csv"
                self.assertIn(name,text)
                self.assertIn(card["title"],text)
                self.assertIn(card["review"],text)
                self.assertIn(card["formula"],text)
                csv=files.read(name)
                self.assertEqual(csv,self.module.csv_example(card))
                self.assertTrue(csv.startswith(b"\xef\xbb\xbfentity_id;date;unit;currency;"))
                self.assertIn(b"demo-3",csv)
                self.assertNotIn(b"private-",csv)

    def test_web_template_and_local_download_agree_byte_for_byte(self):
        node=shutil.which("node")
        if not node:
            self.skipTest("Node required for JS/Python artifact parity")
        program="""import {statementCSV} from './dataguard/workspace_assets/custom_rules.mjs';
        import {readFileSync} from 'node:fs';
        const cards=JSON.parse(readFileSync(0,'utf-8'));
        process.stdout.write(JSON.stringify(cards.map(c=>statementCSV(c,c.example[0].date))));"""
        value=subprocess.run([node,"--input-type=module","-e",program],
                             input=json.dumps(self.cards).encode(),capture_output=True,timeout=20,check=True)
        for card,js in zip(self.cards,json.loads(value.stdout),strict=True):
            self.assertEqual(self.module.csv_example(card),js.encode())

    def test_importers_have_identical_aggregation_results(self):
        with TemporaryDirectory() as folder:
            for card in self.cards:
                records=self.module.rows(card)
                headers=list(records[0])
                for kind in ("xlsx","csv","json","jsonl","xml"):
                    with self.subTest(key=card["key"],kind=kind):
                        path=Path(folder)/(card["key"]+"-"+kind+".duckdb")
                        if kind=="csv":
                            sheets=import_csv(self.module.csv_example(card),path,"reports")
                        elif kind=="xlsx":
                            book=Workbook()
                            book.active.append(headers)
                            for record in records:
                                book.active.append([record[k] for k in headers])
                            buf=BytesIO()
                            book.save(buf)
                            book.close()
                            sheets=import_workbook(buf.getvalue(),path)
                        else:
                            if kind=="xml":
                                root=ET.Element("data")
                                for record in records:
                                    row=ET.SubElement(root,"row")
                                    for k,v in record.items():
                                        ET.SubElement(row,k).text="" if v is None else str(v)
                                content=ET.tostring(root,encoding="utf-8")
                            elif kind=="json":
                                content=json.dumps(records).encode()
                            else:
                                content="\n".join(map(json.dumps,records)).encode()
                            sheets=structured_source.import_records(kind,content,path,"reports")
                        profile=dict(id=1,engine="duckdb",sheets=sheets,_sandbox_path=path)
                        report=finance_controls.run(profile,sheets[0]["table"],
                            dict(form="links",organization=card["organization"],day=records[0]["date"],link=card["key"]))
                        self.assertEqual((report["status"],report["rounding"],report["differences"]),("breach",1,1))
                        self.assertEqual(report["checks"][0]["passed"],1)
                        self.assertFalse(report["incomplete"])
                        self.assertNotIn("demo-",str(report))
