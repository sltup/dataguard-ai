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
        for width in (84,223,256,257,2048):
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
            for count,limit in [(2049,500000),(223,222)]:
                with self.subTest(kind=kind,count=count):
                    path=self.root/"invalid.duckdb"
                    with patch.object(excel_source,"MAX_CELLS",limit),patch.object(structured_source,"MAX_CELLS",limit):
                        with self.assertRaises(ValueError):
                            upload(kind,{f"r{i}":"1" for i in range(count)},path)
                    self.assertFalse(path.exists())

    def test_a_very_wide_sparse_file_keeps_the_last_fact_and_respects_the_original_memory_budget(self):
        width=2048
        columns=["entity_id","date"]+[f"input_{i}" for i in range(width-3)]+["r1600"]
        rows=[";".join(columns)]
        for i in range(excel_source.MAX_CELLS//width):
            rows.append(f"company-{i};2025-12-31"+";"*(width-2)+"100")
        body="\n".join(rows).encode()
        path=self.root/"complete.duckdb"
        sheet=import_csv(body,path,"all_inputs")[0]
        with closing(open_sandbox(path,read_only=True)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*), SUM(r1600::BIGINT) FROM all_inputs").fetchone(),
                             (len(rows)-1,100*(len(rows)-1)))
        self.assertEqual(sheet["columns"],width)
        with self.assertRaises(ValueError):
            import_csv(body+b"\n"+rows[-1].encode(),self.root/"too_big.duckdb","large")

    def test_wide_write_releases_its_workspace_before_next_sheet_and_keeps_external_access_disabled(self):
        path=self.root/"multi.duckdb"
        def limits(db):
            return db.execute("""SELECT current_setting('memory_limit'),current_setting('threads'),
                current_setting('enable_external_access'),current_setting('temp_directory')""").fetchone()
        with closing(open_sandbox(path,read_only=False)) as db:
            initial=limits(db)
            self.assertEqual(initial[1:],(1,False,""))
            columns=[f"f_{i}" for i in range(2048)]
            for name in ("first","next"):
                excel_source.insert_sheet(db,name,columns,[["тест"]*2048])
                self.assertEqual(limits(db),initial)
            with self.assertRaises(Exception):
                excel_source.insert_sheet(db,"first",columns,[["тест"]*2048])
            self.assertEqual(limits(db),initial)
        with closing(open_sandbox(path,read_only=True)) as db:
            self.assertEqual(limits(db),initial)
            for name in ("first","next"):
                self.assertEqual(db.execute(f'SELECT * FROM "{name}"').fetchone(),tuple(["тест"]*2048))

    def test_columnar_write_preserves_decimal_precision_order_nulls_and_sql_quoting(self):
        from datetime import date
        from decimal import Decimal
        path=self.root/"types.duckdb"
        columns=["entity_id","date",'a"; DROP TABLE t; --']+[f"f_{i}" for i in range(2045)]
        amount=Decimal("12345678901234567890123.000001")
        tail=[None]*2044
        rows=[["001",date(2025,12,31),amount,*tail,None],["002",None,-amount,*tail,"тест"]]
        with closing(open_sandbox(path,read_only=False)) as db:
            excel_source.insert_sheet(db,"t",columns,rows)
            self.assertEqual(db.execute("SELECT * FROM t ORDER BY entity_id").fetchall(),list(map(tuple,rows)))
