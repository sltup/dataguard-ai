"""Keep public spreadsheet coordinates, accounting codes and paragraph markers outside the translator."""
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch,Mock
from dataguard.discovery import discover
from dataguard.regulatory_corpus import build
from dataguard.source_markdown import markdown
from dataguard import parallel_text as pt


class StructuredTranslation(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        dictionary={"Социальные пособия":"Social benefits","Расходы":"Expenses",
                    "Текущая стоимость.":"Current value.","Стоимость подтверждена.":"Cost is confirmed.",
                    "Поступления":"Receipts","Стоимость":"Cost"}
        self.engine=self.enterContext(patch("dataguard.translation.translate_many",
            side_effect=lambda inputs,key:[dictionary.get(t) for t in inputs]))

    def create(self,bodies,locator="worksheet"):
        doc=markdown("a"*64,bodies)
        build(self.root/"minfin",[("minfin","Минфин № 313119 · КВР","a"*64,doc,
              "https://minfin.gov.ru/ru/document?id_4=313119",locator)])

    def test_cells_are_translated_once_codes_leading_zeroes_and_footnote_stars_survive(self):
        first="Лист «Бюджет», строка 8 · A8 = Социальные пособия | B8 = 0102 | C8 = 121*"
        second="Лист «Бюджет», строка 9 · A9 = Социальные пособия | B9 = 0503 | C9 = 129*"
        self.create([first+"\n"+second])
        result=pt.populate(self.root,article=313119)
        self.assertEqual(result["published"],1)
        self.engine.assert_called_once_with(["Социальные пособия"],"ru_en")
        entry=discover(self.root,"КВР")["items"][0]
        data=pt.read(self.root,entry["parallel_key"])
        self.assertEqual("".join(p["original"] for p in data["segments"]),first+"\n"+second)
        english="".join(p["translation"] for p in data["segments"])
        self.assertEqual(english,'Sheet «Бюджет», row 8 · A8 = Social benefits | B8 = 0102 | C8 = 121*\n'
                                 'Sheet «Бюджет», row 9 · A9 = Social benefits | B9 = 0503 | C9 = 129*')

    def test_word_tables_never_fill_blank_merged_cells_or_invent_numbers(self):
        raw="Таблица 1, строка 33 ·  |  | 266 | Социальные пособия |  \nТаблица 1, строка 34 · 121 | Расходы | 011 | Поступления | "
        self.create([raw],"supplement")
        data=pt.read(self.root,discover(self.root,"КВР")["items"][0]["parallel_key"])
        self.assertEqual(data["status"],"translated")
        english="".join(p["translation"] for p in data["segments"])
        self.assertIn("Table 1, row 33 ·  |  | 266 | Social benefits |",english)
        self.assertIn("Table 1, row 34 · 121 | Expenses | 011 | Receipts |",english)

    def test_paragraph_and_clause_number_are_anchors_not_model_output(self):
        self.create(["Абзац 86 · 22. Текущая стоимость.\nАбзац 87 · Стоимость подтверждена."],"supplement")
        result=pt.read(self.root,discover(self.root,"КВР")["items"][0]["parallel_key"])
        self.assertEqual(result["status"],"translated")
        self.engine.assert_called_once_with(["Текущая стоимость.","Стоимость подтверждена."],"ru_en")
        out="".join(p["translation"] for p in result["segments"])
        self.assertEqual(out,"Paragraph 86 · 22. Current value.\nParagraph 87 · Cost is confirmed.")

    def test_a_bad_cell_blocks_the_passage_and_no_sheet_or_paragraph_data_reaches_shared_search(self):
        for body in ("Лист «Бюджет», строка 88 · A88 = Расходы | B88 = Непереведено",
                     "Лист «Тест», строка 3 · A4 = Стоимость", "Лист «Тест», строка 3 · A3 = 001 | A3 = Расходы"):
            self.create([body])
            key=discover(self.root,"КВР")["items"][0]["parallel_key"]
            answer=pt.read(self.root,key)
            self.assertEqual(answer["status"],"unverified")
            self.assertTrue(all(not p["translation"] for p in answer["segments"]))
            with patch("dataguard.language_search.expansion",return_value=[]):
                self.assertFalse(discover(self.root,"expenses")["items"])

    def test_repeated_public_values_are_reused_without_retranslating_the_same_cell_across_batches(self):
        self.create([f"Лист «Лист», строка {i} · A{i} = Расходы | B{i} = {i}" for i in range(1,27)])
        result=pt.populate(self.root,limit=30)
        self.assertEqual(result["published"],26)
        self.engine.assert_called_once_with(["Расходы"],"ru_en")

    def test_multiline_excel_header_is_one_cell_and_does_not_consume_the_following_row(self):
        body=("Лист «Бюджет», строка 1 · A1 = Социальные  \nпособия\n"
              "Лист «Бюджет», строка 2 · A2 = Расходы | B2 = 0102")
        self.create([body])
        entry=pt.read(self.root,discover(self.root,"КВР")["items"][0]["parallel_key"])
        self.assertEqual(len(entry["segments"]),2)
        self.assertEqual("".join(p["original"] for p in entry["segments"]),body)
        self.assertEqual(entry["segments"][0]["translation"],"Sheet «Бюджет», row 1 · A1 = Social benefits\n")
        self.assertEqual(entry["segments"][1]["translation"],"Sheet «Бюджет», row 2 · A2 = Expenses | B2 = 0102")

    def test_header_continuations_cannot_inject_or_replace_an_anchor(self):
        self.create(["Лист «Лист», строка 1 · A1 = Расходы\nЛист «Лист», строка 2 · A1 = Расходы"])
        data=pt.read(self.root,discover(self.root,"КВР")["items"][0]["parallel_key"])
        self.assertEqual(data["status"],"unverified")
        self.assertFalse(any(x["translation"] for x in data["segments"]))

    def test_form_blanks_cannot_turn_into_invented_company_data_and_preserve_footnotes(self):
        body=("Абзац 8 · от 04.10.2023 № 157н\n"
              "Таблица 1, строка 1 · Организация________ | За ______ 20__ г.3\n"
              "Таблица 1, строка 2 · Расходы | На ____ 20__ г.2")
        self.create([body],"supplement")
        item=pt.read(self.root,discover(self.root,"КВР")["items"][0]["parallel_key"])
        self.assertEqual(item["status"],"translated")
        text="".join(s["translation"] for s in item["segments"])
        self.assertIn("dated 04.10.2023 No. 157н",text)
        self.assertIn("Organization________",text)
        self.assertIn("For ______ 20__ (year).3",text)
        self.assertIn("As of ____ 20__ (year).2",text)
        self.engine.assert_called_once_with(["Расходы"],"ru_en")
