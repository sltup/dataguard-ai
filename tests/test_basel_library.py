"""Translation gates exercised without downloading any documents or models."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from dataguard import basel, basel_alignment as alignment, basel_edition as edition
from dataguard import basel_language as language, basel_library as lib, translation

REF = "SRP36.20"
EN = "Banks must maintain risk data under SRP36.20 with a limit of 15%."
RU = "Банки должны вести данные о рисках по SRP36.20 с лимитом 15%."


class ParallelLibrary(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = self.folder/lib.OUTPUT
        self.edits = {REF:dict(sha256=lib.digest(EN),ru=RU)}

    def seed(self):
        pair = lib.pair(REF, EN, None, self.edits)
        self.assertEqual(pair["status"], lib.VALIDATED, pair)
        with closing(sqlite3.connect(self.file)) as db, db:
            db.executescript(lib.SCHEMA)
            lib.insert(db, pair)
        with closing(sqlite3.connect(self.folder/edition.INDEX)) as db, db:
            db.execute(basel.SCHEMA)
            db.execute("INSERT INTO basel VALUES(?,?,?,?,?,?,?,?,?)",(
                EN, REF, 1, 1, edition.chapters()["SRP36"]["effective"], "pdf", edition.locator(REF), edition.PDF,
                "2027-01-01"))

    def test_numeric_obligations_and_terminology(self):
        self.assertFalse(alignment.reason(EN, RU))
        for before, after in (("15%", "51%"), ("SRP36.20", "SRP36.21"), ("должны", "могут")):
            self.assertTrue(alignment.reason(EN, RU.replace(before, after)))
        self.assertEqual(alignment.reason("Exposure at default.", "Сумма по умолчанию."), "terminology")
        self.assertTrue(alignment.reason("There must be at least 3 records.", "Должно быть не более 3 записей."))
        self.assertFalse(alignment.reason("The bank will be required to report.",
                                          "Банк обязан представить отчёт."))
        self.assertTrue(alignment.reason("The bank will be required to report.", "Банк может представить отчёт."))
        self.assertFalse(alignment.reason("Roles and responsibilities of data owners.",
                                           "Роли и обязанности владельцев данных."))
        self.assertTrue(alignment.reason("CET1 and TLAC are different.", "CET1 и TLАC различаются."))
        self.assertEqual(alignment.restored("CET1 4.5%", "Доля CET1 4,5%"), "Доля CET1 4.5%")
        self.assertEqual(alignment.restored("CET1 4.5%", "Доля CET1 5,4%"), "Доля CET1 5,4%")

    def test_search_rechecks_original_edition_citations_and_translation(self):
        self.seed()
        self.assertEqual(lib.translation_for(self.folder, REF, EN), RU)
        self.assertFalse(lib.translation_for(self.folder, REF, EN + " extra"))
        self.assertEqual(lib.lookup_refs(self.folder, "Basel 2027 данные рисках")[0], [REF])
        self.assertFalse(edition.search(REF,folder=self.folder))  # synthetic text cannot match a pinned PDF
        with patch.object(edition, "correct_passage", return_value=True):
            for query in ("перевод SRP36.20 2027", "Basel 2027 данные рисках"):
                hit, = edition.search(query, folder=self.folder)
                self.assertIn(RU, hit["summary"])
                self.assertEqual(hit["original_excerpt"], EN)
                self.assertFalse(hit["translation_official"])
            self.assertIn(EN, edition.search(REF,folder=self.folder)[0]["summary"])
            with closing(sqlite3.connect(self.file)) as db, db:
                db.execute("UPDATE pairs SET russian=?", (RU.replace("вести", "искажать"),))
            self.assertIsNone(lib.translation_for(self.folder,REF,EN))
            self.assertFalse(edition.search("Basel 2027 данные рисках", folder=self.folder))
            hit, = edition.search("перевод SRP36.20 2027",folder=self.folder)
            self.assertIn(EN, hit["summary"])
            self.assertEqual(hit["translation_status"], "unavailable")
            with closing(sqlite3.connect(self.folder/edition.INDEX)) as db, db:
                db.execute("UPDATE basel SET url='https://invalid.example/'")
            self.assertFalse(edition.search(REF,folder=self.folder))

    def test_domain_terms_are_grounded_in_the_original_and_never_fill_missing_codes(self):
        fix=alignment.restored
        self.assertEqual(fix("The CCP's exposures in the banking book.",
                             "Позиции КПК в банковской книге."),"Позиции CCP в банковском портфеле.")
        self.assertEqual(fix("A supervisor reviews default risk.","Руководитель оценивает риск по умолчанию."),
                         "Надзорный орган оценивает риск дефолта.")
        self.assertEqual(fix("Management contacts a supervisor.","Руководитель обращается к надзору."),
                         "Руководитель обращается к надзору.")
        self.assertEqual(fix("An internal control.","Проверка КПК."),"Проверка КПК.")
        self.assertFalse(alignment.reason("G‐SIBs use higher rates.","G-SIB применяют более высокие ставки."))
        self.assertTrue(alignment.reason("G-SIBs use higher rates.","D-SIB применяют более высокие ставки."))
        self.assertTrue(alignment.reason("Banks use higher rates.","Банки применяют более низкие ставки."))
        self.assertTrue(alignment.reason("Banks use higher rates.","Банки применяют ставки."))
        self.assertTrue(alignment.reason("The lower rate is 5%.","Ставка менее 5%."))
        self.assertFalse(language.recommendation("A bank should assess risk but must report capital."))
        self.assertTrue(language.recommendation("A bank should assess risk."))
        self.assertTrue(alignment.candidate("Reports should cover risks.","Отчёты охватывают риски.","context").issues)
        self.assertFalse(alignment.candidate("Reports should cover risks.","Риски следует отражать в отчётах.","context").issues)

    def test_whole_hypotheses_and_common_span_boundaries_only(self):
        xyz=alignment.Span
        a=[xyz("A B","Первый","context",()),xyz(" C","сломано","context",("operator",))]
        b=[xyz("A","а","model",()),xyz(" B","б","model",()),xyz(" C"," второй","model",())]
        self.assertEqual(alignment.complete(list(alignment.combine(a,b))),"Первый второй")
        b[-1]=xyz(" C"," второй","lexicon",())
        self.assertEqual(list(alignment.combine(a,b)),a)
        with closing(sqlite3.connect(self.folder/"cache")) as db,db:
            db.execute("CREATE TABLE metadata(name,digest)")
            db.execute("INSERT INTO metadata VALUES('model',?)",
                       (lib.digest(translation.VERSION+translation.PACKAGES["en_ru"][1]),))
            for name in (*language.TABLES,language.RETRIES):
                db.execute(f"CREATE TABLE {name}(source,target)")
            db.execute("INSERT INTO context_v1 VALUES(?,?)",(EN,RU.replace("15%","51%")))
            db.execute(f"INSERT INTO {language.RETRIES} VALUES(?,?)",
                       (EN,json.dumps([RU.replace("должны","могут"),RU])))
        self.assertEqual(lib.read_cache(self.folder/"cache")[2][EN],RU)

    def test_inclusive_comparisons_and_loss_of_negation(self):
        self.assertIsNone(translation.rejection("Data as at end-2026.","Данные на конец 2026 года.","en_ru"))
        self.assertEqual(translation.rejection("The amount is -2026.","Сумма равна 2026.","en_ru"),"literal")
        self.assertEqual(translation.rejection("A bank would also be required to report.",
                                             "Банк также может подать отчёт.","en_ru"),"obligation")
        for text,ru,wrong in (
                ("A non-risk-based ratio.","Коэффициент, не основанный на риске.","Коэффициент, основанный на риске."),
                ("Events no longer relevant.","События уже не актуальны.","События актуальны."),
                ("Equal to or above EUR 20,000.","Равна или выше EUR 20,000.","Выше EUR 20,000."),
                ("A limit of €1bn.","Лимит €1 млрд.","Лимит €1 млн."),
                ("A larger value is the higher of two sums.","Значение равно большей из двух сумм.",
                 "Значение равно меньшей из двух сумм.")):
            self.assertIsNone(translation.rejection(text,ru,"en_ru"))
            self.assertEqual(translation.rejection(text,wrong,"en_ru"),"operator")

    def test_sentence_boundaries_and_empty_or_bad_drafts(self):
        original = " " + ("Aggregate this long observation in a report. "*18)+"See SRP36.20. 1. Data: 20%."
        for split in (language.sentences, alignment.break_text):
            spans=list(split(original))
            self.assertEqual("".join(p for p,_ in spans),original)
            self.assertEqual(sum("SRP36.20" in p for p,_ in spans),1)
        self.assertEqual(lib.pair("front-1","1 / 1430",None,{})["status"],lib.ORIGINAL)
        with self.assertRaises(ValueError):
            lib.pair(REF,EN+" changed",None,self.edits)
        bad = {REF:dict(sha256=lib.digest(EN),ru=RU.replace("15%","51%"))}
        self.assertEqual(lib.pair(REF,EN,None,bad)["status"],lib.REVIEW)
        self.assertEqual(lib.pair(REF,EN,alignment.Aligner({},{},{}),{})["status"],lib.REVIEW)
        forced = alignment.Span(EN,RU,"lexicon",())
        with patch.object(alignment.Aligner, "assemble", return_value=forced):
            self.assertEqual(lib.pair(REF, EN, alignment.Aligner({}, {}, {}), {})["status"], lib.REVIEW)

    def test_build_rejects_stale_or_incomplete_model_data_without_loosening_anchor_checks(self):
        cache=self.folder/"source.sqlite"
        with closing(sqlite3.connect(cache)) as db, db:
            db.execute("CREATE TABLE metadata(name,digest)")
            db.execute("INSERT INTO metadata VALUES('model','wrong')")
            for tab in language.TABLES:
                db.execute(f"CREATE TABLE {tab}(source,target)")
        with self.assertRaises(ValueError):
            lib.read_cache(cache)
        self.seed()
        with closing(sqlite3.connect(cache)) as db, db:
            db.execute("UPDATE metadata SET digest=?", (lib.digest(translation.VERSION+translation.PACKAGES["en_ru"][1]),))
        with patch.object(language, "originals", return_value=[(REF,1,1,"2027-01-01",EN)]):
            with self.assertRaises(ValueError):
                lib.build(self.folder,cache)
            self.assertEqual(lib.translation_for(self.folder, REF, EN),RU)
            with closing(sqlite3.connect(cache)) as db, db:
                for s,need in alignment.break_text(EN):
                    if need:
                        db.execute("INSERT INTO english VALUES(?,?)",(s,"тест"))
                db.execute("INSERT INTO context_v1 VALUES(?,?)",(EN,RU))
            self.assertEqual(lib.build(self.folder,cache)["statuses"][lib.VALIDATED],1)
            row=json.loads((self.folder/"bilingual.jsonl").read_text())
            self.assertEqual(row["russian"],RU)
            self.assertTrue(row["review_only"])
            self.assertEqual(row["source_sha256"],edition.PDF)
