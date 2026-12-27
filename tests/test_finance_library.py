import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dataguard.finance_library import DOCUMENTS, search, build
from dataguard.finance_controls import evaluate


class OfflineLibraryTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def _index_fixture(self, key, raw):
        if key == "vat":
            raw = b"\n"*4550 + raw  # Inside the VAT instructions, beyond the cover order.
        digest = hashlib.sha256(raw).hexdigest()
        mock = patch.dict(DOCUMENTS[key], sha256=digest)
        mock.start()
        self.addCleanup(mock.stop)
        (self.root/(key+".txt")).write_bytes(raw)
        build(self.root, {key:digest})

    def test_cards_without_database(self):
        for question, text, framework in (
            ("Как проверить строку 1600 баланса?", "1600 = 1100 + 1200", "minfin"),
            ("НДС раздел 3 строка 190", "190 = 120 + 130", "fns"),
            ("0503737 строка 450 графа 9", "450_c9 = 010_c9 − 200_c9", "minfin"),
            ("Минфин 23-01-12/111739", "ГАДБ", "minfin"),
            ("Минфин 33н", "0503737", "minfin"),
        ):
            with self.subTest(question=question):
                facts = search(question, self.root)
                self.assertTrue(facts)
                self.assertIn(text, facts[0]["summary"])
                self.assertIn("DataGuard",facts[0]["clause"])
                self.assertEqual(facts[0]["framework"],framework)
        for q in ["ЦБ РФ НДС", "Basel баланс", "НДС строка 999", "Минфин приказ 999н", "ФСБУ 99/2000"]:
            self.assertFalse(search(q, self.root),q)

    def test_never_substitute_a_generic_match_for_an_exact_line(self):
        data = "строка 120 налог налог\nБАЛАНС (актив) | 1600".encode()
        self._index_fixture("fsbu", data)
        facts = search("ФСБУ 4/2023 строка 1600 налог", self.root)
        self.assertIn("БАЛАНС",facts[0]["summary"])
        self.assertIn("строка снимка 2",facts[0]["clause"])
        self.assertTrue(any("1100 + 1200" in f["summary"] for f in facts))
        self.assertFalse(search("ФСБУ баланс строка 9999",self.root))

    def test_new_fields_need_new_confirmation(self):
        row = dict(entity_id="a",date="2025-12-31",r1600=100,r1700=100)
        args = ("commercial","balance",row["date"])
        first = evaluate([row],*args)
        next_run = evaluate([dict(row,r1100=0,r1200=0)],*args,baseline=first["baseline"])
        self.assertEqual(next_run["status"],"unknown")
        self.assertFalse(next_run["checks"])

    def test_section_limits_and_natural_questions(self):
        for question, text in (
            ("Как проверить строку 2400 финансовых результатов?", "2400 = 2300"),
            ("НДС раздел 3 строка 190", "190 = 120"),
            ("ФСБУ 4/2023 строка 2100", "2100 = 2110"),
        ):
            with self.subTest(question=question):
                facts = search(question, self.root)
                self.assertTrue(facts)
                self.assertIn(text, facts[0]["summary"])
        self.assertFalse(search("НДС раздел 8 строка 190", self.root))
        self.assertFalse(search("НДС раздел 3 строка 190 графа 6", self.root))

    @unittest.skipUnless(Path("var/finance/library.sqlite3").is_file(), "Local text archive")
    def test_actual_snapshot_anchors(self):
        for question, anchor in (("НДС раздел 3 строка 190","38.20."),
                                 ("0503737 строка 450 графа 9","40. По строке 450"),
                                 ("ФСБУ 4/2023 строка 1600","БАЛАНС (актив)")):
            with self.subTest(question=question):
                snippets = [x for x in search(question) if "sha256" in x]
                self.assertIn(anchor,snippets[0]["summary"])

    def test_receivables_interest_is_in_cash_inflows_and_missing_is_not_zero(self):
        data = dict(entity_id="A", date="2025-12-31", r4110=100, r4111=70, r4112=10,
                    r4113=4, r4114=13, r4119=3)
        args = "commercial", "flow", data["date"]
        self.assertEqual(evaluate([data],*args)["status"], "pass")
        self.assertEqual(evaluate([dict(data,r4110=87)],*args)["status"], "breach")
        del data["r4114"]
        self.assertEqual(evaluate([data],*args)["status"], "unknown")

    def test_changed_formula_requires_fresh_preview(self):
        from dataguard.finance_controls import TOTALS
        data = dict(entity_id="A", date="2025-12-31", r4110=100, r4111=70, r4112=10,
                    r4113=4, r4114=13, r4119=3)
        args = [data], "commercial", "flow", data["date"]
        with patch.dict(TOTALS["flow"], {"4110":"4111 4112 4113 4119"}):
            old = evaluate(*args)
        self.assertEqual(evaluate(*args,baseline=old["baseline"])["status"],"unknown")

    def test_informal_reporting_names(self):
        for question, expected in (
            ("Как рассчитать валовую прибыль?", "2100 = 2110 + 2120"),
            ("Из чего складывается чистая прибыль в ОФР?", "2400 = 2300"),
            ("Проверка суммы оборотных активов", "1200 = 1210"),
            ("Как проверить внеоборотные активы баланса?", "1100 = 1105"),
            ("ОДДС итог поступлений от текущих операций", "4110 = 4111 + 4112 + 4113 + 4114 + 4119"),
            ("ДДС остаток денег на конец периода", "4500 = 4450"),
            ("Как рассчитать НДС к возмещению?", "210 = max(0, 190 − 118)"),
            ("Форма 0503737 r450_c9", "450_c9 = 010_c9"),
        ):
            with self.subTest(question=question):
                results = search(question, self.root)
                self.assertTrue(results)
                self.assertIn(expected,results[0]["summary"])

    def test_exact_paragraph_and_no_unrelated_fallback(self):
        from dataguard.regulations import lookup_with_hint
        text = "38.2. Другой пункт\n38.20. Контроль вычетов по строке 190.\n38.21. Лишнее"
        raw = text.encode()
        self._index_fixture("vat", raw)
        for q in ["НДС п. 38.20", "Приказ ЕД-7-3/989@ пункт 38.20"]:
            facts = search(q,self.root)
            self.assertEqual(len(facts),1)
            self.assertIn("Контроль вычетов",facts[0]["summary"])
        for q in ["НДС п. 38.2000", "НДС раздел 8 строка 190",
                  "ФСБУ 99/2000 чистая прибыль", "ФСБУ 4/2023 и 33н", "НДС 190 графа 2",
                  "0503737 строка 450 графа 22", "ОФР строка 1600", "НДС строка 190 и 210"]:
            with self.subTest(q=q), patch("dataguard.regulations._lookup",return_value=[{"framework":"cbr"}]):
                facts, hint = lookup_with_hint(q)
                self.assertEqual(facts,[])
                self.assertTrue(hint)
        with patch("dataguard.regulations._lookup",return_value=[{"framework":"cbr"}]):
            self.assertEqual(lookup_with_hint("Н6 ЦБ РФ")[0][0]["framework"],"cbr")

    def test_follow_standalone_heading_only_to_next_clause(self):
        raw = "38.17.\nОбъяснение показателя\n38.18. Другой вопрос".encode()
        self._index_fixture("vat", raw)
        facts = search("НДС пункт 38.17", self.root)
        self.assertEqual(len(facts), 1)
        self.assertIn("Объяснение", facts[0]["summary"])
        self.assertNotIn("Другой", facts[0]["summary"])

    def test_no_false_choice_or_zero_without_evidence(self):
        from dataguard.regulations import lookup_with_hint
        for question in ["ОФР прибыль", "ОФР валовая прибыль и чистая прибыль", "НДС 190 и 210",
                         "НДС пункт 38.999", "0503737 строка 450 графа 10 формула"]:
            with self.subTest(question=question):
                results, hint = lookup_with_hint(question)
                self.assertFalse(results)
                self.assertTrue(hint)

    @unittest.skipUnless(Path("var/finance/library.sqlite3").is_file(), "Local text archive")
    def test_pinned_paragraph_ranges_skip_cover_orders_and_appendices(self):
        for question, line in (("ФСБУ 4/2023 п. 1",52), ("33н пункт 1",74),
                               ("НДС п. 38.20",4885), ("0503737 п. 40",560)):
            with self.subTest(question=question):
                facts = search(question)
                self.assertEqual(len(facts),1)
                self.assertIn(f"строка снимка {line} ·", facts[0]["clause"])
        self.assertFalse(search("ФСБУ 4/2023 приложение 1 пункт 1"))
        self.assertFalse(search("НДС раздел 3 п. 33.1"))

    def test_conflicting_names_and_ids_do_not_suggest_a_formula(self):
        for q in ["ОФР валовая прибыль строка 2400", "0503737 r450_c9 графа 7",
                  "НДС к уплате строка 210", "Минфин 133н", "ДДС строка 4110 графа 3"]:
            with self.subTest(q=q):
                self.assertFalse(search(q, self.root))

    def test_exact_paragraph_does_not_match_another_heading(self):
        raw = "38.20.1. Иное\n38.20.2. Иное\n38.20. Искомое".encode()
        self._index_fixture("vat", raw)
        facts = search("НДС п. 38.20",self.root)
        self.assertEqual(len(facts),1)
        self.assertIn("Искомое",facts[0]["summary"])

    def test_short_queries_and_unknown_standard(self):
        self.assertIn("1600 = 1100",search("ФСБУ 1600", self.root)[0]["summary"])
        for q in ["ФСБУ 25/2018","ФСБУ 25","Минфин приказ 1157н","ФСБУ 4/2023 неизвестный термин"]:
            self.assertFalse(search(q, self.root),q)

    def test_answer_explains_the_property_before_its_signed_form_formula(self):
        answer = search("как проверить валовую прибыль", self.root)[0]["summary"]
        self.assertTrue(answer.startswith("Валовая прибыль равна выручке за вычетом себестоимости продаж."), answer)
        self.assertIn("Проверка по полям формы. 2100 = 2110 + 2120", answer)
        self.assertIn("со знаком минус", answer)

    def test_outdated_index_never_labeled_as_current_edition(self):
        for key, raw, question in [
            ("vat", b"\n"*4550 + b"38.20. stale", "НДС п. 38.20"),
            ("fsbu", b"stale 1600", "ФСБУ 1600"),
        ]:
            with self.subTest(key=key):
                (self.root / (key+".txt")).write_bytes(raw)
                build(self.root, {key:hashlib.sha256(raw).hexdigest()})
                self.assertFalse(any("stale" in f["summary"] for f in search(question, self.root)))

    def test_examples_forms_and_repealed_text_do_not_outvote_the_instruction(self):
        raw = ("ПРИМЕР. Расчет лимита 999.\n" * 6
               + "Образец формы расчета лимита\n"
               + "Код лимита │ │ │ │ │\n"
               + "Справка о размере лимита утратила силу.\n"
               + "12. Размер лимита определяется на отчетную дату.\n"
               + "12. Размер лимита определяется на отчетную дату.\n").encode()
        self._index_fixture("vat",raw)
        facts = search("НДС лимита",self.root)
        self.assertEqual(len(facts),1)
        self.assertIn("отчетную дату",facts[0]["summary"])
        self.assertIn("sha256",facts[0])

    def test_mixed_clause_preserves_exceptions_but_drops_sample_numbers(self):
        raw = ("14. Код ОКТМО (например, 12345678) заполняется, кроме специальных случаев. "
               "Например, для образца указан 98765432. При отсутствии кода ставится прочерк.\n"
               "15. Утратил силу.\n16. Например, код 23456789.").encode()
        self._index_fixture("vat", raw)
        for q in ["НДС п. 14","НДС ОКТМО"]:
            facts = search(q,self.root)
            self.assertTrue(facts)
            answer = facts[0]["summary"]
            self.assertIn("кроме специальных случаев",answer)
            self.assertIn("При отсутствии кода",answer)
            self.assertNotRegex(answer, "12345678|98765432|например")
        self.assertFalse(search("НДС п. 15",self.root))
        self.assertFalse(search("НДС п. 16",self.root))

    def test_no_lucky_hits_on_generic_words_or_on_removed_example(self):
        self._index_fixture("vat", ("14. Порядок заполнения декларации. Например, тестовыйпоказатель.\n"
                                    "15. Порядок ведения учета.").encode())
        for q in ["НДС порядок несуществующегополя","НДС тестовыйпоказатель"]:
            self.assertFalse(search(q,self.root),q)

    @unittest.skipUnless(Path("var/finance/library.sqlite3").is_file(), "Local text archive")
    def test_live_templates_are_not_explanations(self):
        for question in ("НДС ОКТМО", "ФСБУ бухгалтерского баланса", "ФСБУ заголовочная часть"):
            with self.subTest(question=question):
                facts = search(question)
                self.assertTrue(facts)
                for fact in facts:
                    self.assertNotRegex(fact["summary"],r"(?i)образец|например|│|12445698")
        self.assertIn("14.",search("НДС ОКТМО")[0]["summary"])
        self.assertIn("пример",search("ФСБУ п. 7")[0]["clause"].lower())

    def test_examples_can_span_lines_and_new_clauses_end_them(self):
        from dataguard.finance_library import lookup_finance
        self._index_fixture("vat", ("14. Размер лимита утверждается отдельно.\n"
                                    "Пример расчета.\n"
                                    "Допустим, размер лимита составляет 600 рублей в месяц.\n"
                                    "Платеж по условиям примера составляет 333 рубля.\n"
                                    "15. Размер лимита пересматривается на отчетную дату.").encode())
        examples = []
        facts, _ = lookup_finance("НДС размер лимита",self.root,examples=examples)
        self.assertEqual(len(facts),2)
        self.assertNotIn("600",str(facts))
        self.assertIn("600",str(examples))
        exact = []
        facts, _ = lookup_finance("НДС п. 14",self.root,examples=exact)
        self.assertIn("600",str(exact))
        self.assertNotIn("пересматривается",str(exact))
        self.assertNotIn("333",str(facts))

    def test_multisentence_example_never_leaves_a_hypothetical_amount_as_a_rule(self):
        from dataguard.finance_library import lookup_finance
        self._index_fixture("vat", ("14. Базу определяют отдельно. Например, возьмем выручку 888. "
                                    "Тогда сумма составит 777. При отсутствии сведений расчет запрещен.").encode())
        examples = []
        facts, _ = lookup_finance("НДС п. 14",self.root,examples=examples)
        self.assertNotIn("777",str(facts))
        self.assertIn("777",str(examples))
        self.assertIn("расчет запрещен",facts[0]["summary"])

    @unittest.skipUnless(Path("var/finance/library.sqlite3").is_file(), "Local text archive")
    def test_example_following_real_clause_only_appears_separately(self):
        from dataguard.regulations import lookup_with_hint
        examples = []
        facts, _ = lookup_with_hint("ФСБУ 4/2023 п. 61",examples=examples)
        self.assertNotIn("Например",facts[0]["summary"])
        self.assertIn("Например",examples[0]["summary"])
        self.assertIn("314",examples[0]["clause"])

    def test_explicit_guide_requests_never_override_precise_search(self):
        from dataguard.regulations import lookup_with_hint
        for question,word in (("Объясни 33н","450"),("ФСБУ 4/2023 простыми словами","1600"),
                              ("Что такое НДС к возмещению простыми словами?","210"),
                              ("Разбор 23-01-12/111739","администратором")):
            with self.subTest(question=question):
                facts, hint = lookup_with_hint(question)
                self.assertTrue(facts)
                self.assertIn(word,facts[0]["summary"])
                self.assertIn("DataGuard",facts[0]["clause"])
        for question in ("Разбор ФСБУ 99/2000","Объясни 33н и 157н","Объясни НДС раздел 8"):
            with self.subTest(question=question):
                self.assertFalse(lookup_with_hint(question)[0])
        self.assertIn("2100 = 2110",lookup_with_hint("Как рассчитать валовую прибыль?")[0][0]["summary"])

    def test_no_generic_walkthrough_for_other_topics_or_periods(self):
        from dataguard.regulations import lookup_with_hint
        for question in ("Объясни НДС на импорт","Что такое ставка НДС в 2020 году?",
                         "Объясни отмену ФСБУ 4/2023","Объясни 33н за 2018 год",
                         "Разбор 590-П про криптовалюту","Что такое 590-П и 33н?",
                         "Объясни письмо Минфина 23-01-12/111739 и НДС"):
            with self.subTest(question=question):
                facts, _ = lookup_with_hint(question)
                self.assertFalse(any(f.get("guide") for f in facts))
