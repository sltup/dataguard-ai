from contextlib import closing
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from openpyxl import Workbook

from dataguard import analytics, excel_source, structured_source
from dataguard.excel_source import import_csv, import_workbook, open_sandbox


def workbook(row):
    book=Workbook()
    sheet=book.active
    sheet.append(list(row))
    sheet.append(list(row.values()))
    buffer=BytesIO()
    book.save(buffer)
    book.close()
    return buffer.getvalue()


def upload(kind,row,path):
    if kind=="xlsx":
        return import_workbook(workbook(row),path)
    if kind=="csv":
        data=";".join(row)+"\n"+";".join(map(str,row.values()))
        return import_csv(data.encode(),path,"sheet")
    if kind=="xml":
        data="<root><item>"+"".join(f"<{k}>{v}</{k}>" for k,v in row.items())+"</item></root>"
    else:
        data=json.dumps(row)
    return structured_source.import_records(kind,data.encode(),path,"sheet")


class WideFiles(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)

    def test_full_form_and_rfsd_width_without_wider_distributed_sql_reads(self):
        self.assertEqual(analytics.MAX_COLUMNS,64)
        for width in (84,223,256):
            row={f"r{i+1000}":str(i+1) for i in range(width)}
            for kind in ("csv","xlsx","json","jsonl","xml"):
                with self.subTest(width=width,kind=kind):
                    path=self.root/f"{width}-{kind}.duckdb"
                    sheets=upload(kind,row,path)
                    self.assertEqual(sheets[0]["columns"],width)
                    with closing(open_sandbox(path,read_only=True)) as db:
                        table=excel_source.quoted(sheets[0]["table"])
                        result=db.execute(f"SELECT * FROM {table}")
                        self.assertEqual([col[0] for col in result.description],list(row))
                        self.assertEqual(str(result.fetchone()[-1]),str(width))

    def test_files_beyond_width_or_total_cell_limits_are_not_partially_imported(self):
        for kind in ("csv","xlsx","json","jsonl","xml"):
            for count,limit in [(257,500000),(223,222)]:
                with self.subTest(kind=kind,count=count):
                    path=self.root/"invalid.duckdb"
                    with patch.object(excel_source,"MAX_CELLS",limit),patch.object(structured_source,"MAX_CELLS",limit):
                        with self.assertRaises(ValueError):
                            upload(kind,{f"r{i}":"1" for i in range(count)},path)
                    self.assertFalse(path.exists())
