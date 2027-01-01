"""The crosswalk is a versioned extraction from specific public Office files, never a guess."""
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile


def docx(rows):
    def item(entry):
        text,status=entry if isinstance(entry,tuple) else (entry,None)
        merge={None:"","start":'<w:vMerge w:val="restart"/>',"next":"<w:vMerge/>"}[status]
        return f"<w:tc><w:tcPr>{merge}</w:tcPr><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:tc>"
    body="".join("<w:tr>"+"".join(map(item,row))+"</w:tr>" for row in [
        ["Вид расходов","КОСГУ","Примечания"],["Код","Наименование","Код","Наименование",""],*rows])
    buf=BytesIO()
    with zipfile.ZipFile(buf,"w") as archive:
        archive.writestr("word/document.xml",f"""<w:document
            xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>
            <w:p><w:r><w:t>ПРИМЕНЯЕМАЯ В 2026 ГОДУ</w:t></w:r></w:p>
            <w:tbl>{body}</w:tbl><w:p><w:r><w:t>* По соответствующим кодам статей и подстатей КОСГУ</w:t></w:r></w:p>
            </w:body></w:document>""")
    return buf.getvalue()


class Reference(unittest.TestCase):
    def test_explicit_merges_notes_and_unbound_codes_instead_of_forward_filling(self):
        from dataguard.budget_reference import operations
        data=operations(docx([
            ["210 Заголовок","Сверить основание"],
            [("211","start"),"Расходы","225","Работы",("Условие","start")],
            [("","next"),"","226","Услуги",("","next")],
            ["220 Раздел"],
            ["221","Расходы","220*","Услуги",""],
            ["","", "262","Выплаты","Примечание"],
            [("350","start"),"Субсидии",("296","start"),"Выплаты",""],
            [("","next"),"",("","next"),"","Особый случай"],
        ]),2026)
        self.assertEqual(data["pairs"]["211"],{"225":[[4],[3,4]],"226":[[5],[3,4]]})
        self.assertEqual(data["pairs"]["221"],{"220*":[[7],[]]})
        self.assertEqual(data["unbound"],{"262":[8]})
        self.assertEqual(data["pairs"]["350"]["296"],[[9,10],[10]])

    def test_impossible_merges_wrong_year_and_unknown_footnotes_stop_extraction(self):
        from dataguard.budget_reference import operations
        for rows,year in [
            ([[("","next"),"","225","Работы",""]],2026),
            ([["111","Оплата","211","Расходы",""],["120 Иной раздел"],
              [("","next"),"","212","Услуги",""]],2026),
            ([["111","Оплата","211","Работы",""]],2027),
            ([["111","Оплата","211**","Работы",""]],2026),
            ([["111","Оплата","211","Работы",""],["111","Иные","211","Работы",""]],2026),
        ]:
            with self.subTest(rows=rows),self.assertRaises(ValueError):
                operations(docx(rows),year)

    def test_spreadsheet_keeps_leading_zeros_and_never_uses_formulas(self):
        from dataguard.budget_reference import regional
        from openpyxl import Workbook
        def sheet(code,expense):
            book=Workbook()
            s=book.active
            s.append(["бюджетов субъектов Российской Федерации, начиная с бюджетов на 2026 год "
                      "и на плановый период 2027 и 2028 годов"])
            s.append(["", "Код"])
            s.append(["","Раздела / Подраздела","Вида расходов"])
            s.append(["Категория","0102"])
            s.append(["Расходы", code,expense])
            s.append(["* в части заключения срочных трудовых договоров для проведения работ по благоустройству"])
            buf=BytesIO()
            book.save(buf)
            book.close()
            return buf.getvalue()
        self.assertEqual(regional(sheet("0102",121),2026)["pairs"],{"0102":{"121":[[5],[]]}})
        self.assertEqual(regional(sheet("0503","121*"),2026)["pairs"],{"0503":{"121":[[5],[6]]}})
        for values in ((102,121),("0102","=120+1"),("0102","121**"),("0102",True),
                       ("0102","121*"),("0102","12A"),("01O2",121),("0102",None)):
            with self.subTest(values=values),self.assertRaises(ValueError):
                regional(sheet(*values),2026)

    def test_pinned_official_files_reproduce_the_distributed_index(self):
        from dataguard import budget_reference as ref
        if not all((ref.INBOX/p.name).is_file() for p in ref.SOURCES.values()):
            self.skipTest("Local public Ministry archive is optional")
        actual=ref.build(ref.INBOX)
        self.assertEqual(actual,ref.INDEX.read_bytes())
        self.assertEqual(ref.validate(actual),ref.catalog())

    def test_only_approved_files_before_parsing_and_no_partial_publication(self):
        from dataguard import budget_reference as ref
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for meta in ref.SOURCES.values():
                (root/meta.name).write_bytes(b"edited")
            with patch.object(ref,"regional",side_effect=AssertionError),patch.object(
                    ref,"operations",side_effect=AssertionError),self.assertRaises(ValueError):
                ref.build(root)
        for payload in (b"{}",ref.INDEX.read_bytes()+b"\n"):
            with self.assertRaises(ValueError):
                ref.validate(payload)

    def test_complete_real_snapshot_and_exception_paths(self):
        from dataguard import budget_reference as ref
        data=ref.catalog()
        self.assertEqual(set(data),{"region-2026","region-2027","operations-2026","operations-2027"})
        for cycle,records,links in [(2026,3071,457),(2027,3111,461)]:
            region=data["region-"+str(cycle)]["pairs"]
            kosgu=data["operations-"+str(cycle)]
            pairs=kosgu["pairs"]
            self.assertEqual(sum(map(len,region.values())),records)
            self.assertEqual(sum(map(len,pairs.values())),links)
            self.assertEqual(set(kosgu["unbound"]),{"262","290*"})
            self.assertEqual(region["0102"]["121"],[[6],[]])
            self.assertEqual(region["0503"]["121"][1],[3176 if cycle==2026 else 3215])
            self.assertEqual(pairs["111"]["211"],[[5],[]])
            self.assertEqual(pairs["111"]["266"],[[6],[]])
            self.assertEqual(pairs["112"]["220*"],[[9],[9]])
            self.assertIn(60,pairs["211"]["225"][1])
            self.assertIn(89,pairs["221"]["224"][1])
            self.assertNotIn("262",pairs["831"])
            self.assertIn("24A",pairs["816"])
            self.assertIn("24В",pairs["816"])
            self.assertEqual(("325" in region["0102"],"325" in pairs),(cycle==2027,)*2)
        self.assertEqual(set(data["operations-2027"]["pairs"]["325"]),{"226","261","263","340"})
        self.assertEqual(data["operations-2026"]["pairs"]["247"]["340"],[[154,155],[154]])
