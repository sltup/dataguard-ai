"""Translation must be local and faithful enough for retrieval, never authority."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch,Mock
import os


class Translation(unittest.TestCase):
    def test_basel_paragraphs_and_disclosure_cells_cannot_be_substituted_or_reordered(self):
        from dataguard.translation import consistent
        examples=[
            ("CRE31.5 and OPE25.8","MAR31.5 и OPE25.8"),
            ("OPE25.8 and CRE25.8","CRE25.8 и OPE25.8"),
            ("DIS20.TABLE.4","DIS20.TABLE.5"),
            ("OV1 22/c","OV1 22/d"),("[KM1:1/a]","[KM1:1/b]"),
            ("MR2 12/a","MR3 12/a"),("SRP31.129","RBC31.129"),
            ("MGN20.1","NSF20.1"),("BCP02.11","BCP02.10"),("SCO60.2","SCO99.2"),
            ("RBC20.1","RBC20.1.1"),
        ]
        for right,wrong in examples:
            with self.subTest(reference=right):
                en="See the capital risk calculation in "+right+"."
                ru="См. расчёт риска капитала в "+wrong+"."
                self.assertFalse(consistent(en,ru,"en_ru"))
                self.assertFalse(consistent(ru,en,"ru_en"))
                self.assertTrue(consistent(en,"См. расчёт риска капитала в "+right+".","en_ru"))

    def test_diagnostics_return_only_closed_categories_and_never_partially_approve(self):
        from dataguard.translation import consistent,rejection
        for before,after,reason in [
                ("Риск",None,"empty"),("Риск","Риск","language"),
                ("Итог 20 рублей","Total 21 roubles","literal"),
                ("Платёж не требуется","Payment is required","operator"),
                ("Сумма в рублях","Amount in dollars","unit"),
                ("Срок три месяца","A period of four months","period"),
                ("Он должен платить","He can pay","obligation"),
                ("Потери","Losses",None),
                ("Риск","Risk "*60,"length"),
                ("Регуляторный капитал банка","Risk "*5,"repeat")]:
            with self.subTest(reason=reason):
                self.assertEqual(rejection(before,after,"ru_en"),reason)
                self.assertEqual(consistent(before,after,"ru_en"),reason is None)
    def test_numeric_repairs_share_one_batch_and_keep_each_source_value(self):
        from dataguard.translation import translate_many
        texts=["Сумма от 50 рублей.", "Сумма от 75 рублей.", "Сумма от 60 евро.", "Сумма от 50 рублей."]
        phrases={"Сумма от":"Amount from","рублей.":"rubles.","евро.":"euros."}
        engine=Mock(side_effect=lambda xs:[phrases.get(x,"Amount from 0 rubles.") for x in xs])
        self.assertEqual(translate_many(texts,"ru_en",translator=engine),[
            "Amount from 50 rubles.","Amount from 75 rubles.","Amount from 60 euros.","Amount from 50 rubles."])
        self.assertEqual([x.args[0] for x in engine.call_args_list],[texts,list(phrases)])

    def test_repair_cannot_move_a_denial_across_a_number_or_replace_good_neighbours(self):
        from dataguard.translation import translate_many
        phrases={"Не применять ставку":"Apply rate","при расчете.":"not in calculation.",
                 "Доля":"Share","Активы":"Assets"}
        engine=Mock(side_effect=lambda xs:[phrases.get(x,"Missing number") for x in xs])
        self.assertEqual(translate_many(["Не применять ставку 5% при расчете.","Доля 6%","Активы"],
                                         "ru_en",translator=engine),[None,"Share 6%","Assets"])

    def test_many_numeric_repairs_are_bounded_and_keep_good_rows_when_batch_is_short(self):
        from dataguard.translation import translate_many
        texts=["Left"+chr(65+i//26)+chr(65+i%26)+" 50 right"+chr(65+i//26)+chr(65+i%26) for i in range(201)]
        engine=Mock(side_effect=lambda xs:["Без числа"]*len(xs) if "50" in xs[0] else ["Слово"]*len(xs))
        self.assertEqual(translate_many(texts,"en_ru",translator=engine),["Слово 50 Слово"]*201)
        sizes=[len(c.args[0]) for c in engine.call_args_list]
        self.assertEqual(sizes,[201,256,146])
        short=Mock(side_effect=[["Bad","Bank"],["Amount"]])
        self.assertEqual(translate_many(["Сумма 12 рублей","Банк"],"ru_en",translator=short),[None,"Bank"])

    def test_real_weights_are_optional_and_both_directions_are_offline(self):
        from dataguard import translation as tr
        if not all(tr.package_path(tr.ROOT,key).is_file() for key in tr.PACKAGES):
            self.skipTest("Optional local model pair")
        with patch("socket.socket.connect",side_effect=AssertionError("network")):
            for direction,src,match in [
                ("ru_en","Движение денежных средств","cash"),
                ("en_ru","Capital adequacy requirements","капитал"),
            ]:
                other=tr.translate_many([src],direction)[0]
                self.assertIn(match,other.lower())

    def test_no_download_on_missing_or_changed_weights_even_when_given_a_path(self):
        from dataguard import translation as tr
        with tempfile.TemporaryDirectory() as folder,patch("socket.socket.connect",side_effect=AssertionError):
            folder=Path(folder)
            with self.assertRaises(ValueError):
                tr.Runtime(folder,"../wrong")
            with self.assertRaises(ValueError):
                tr.Runtime(folder,"ru_en")
            tr.package_path(folder,"ru_en").write_bytes(b"not model data")
            with self.assertRaises(ValueError):
                tr.Runtime(folder,"ru_en")
            with patch.object(tr,"ROOT",folder):
                self.assertEqual(tr.translate_many(["Отчётность"],"ru_en"),[None])

    def test_structural_fields_preserved_even_if_engine_rewrites_numbers(self):
        from dataguard import translation as tr
        raw="Приказ 5 96-П от 31.12.2025. По 220-И норматив Н1.0 не менее 8,0%."
        def fake(items):
            import re
            return [re.sub("[0-9]","9",t).replace("Приказ","Order").replace("от","of")
                    .replace("По","Under").replace("норматив","ratio").replace("не менее","at least") for t in items]
        translated=tr.translate_many([raw],"ru_en",translator=fake)[0]
        self.assertIn("Order",translated)
        for literal in ("5 96-П","31.12.2025","220-И","Н1.0","8,0%"):
            self.assertIn(literal,translated)
        self.assertNotIn("999",translated)

    def test_observable_polarity_or_unit_loss_and_untranslated_output_disable_copy(self):
        from dataguard import translation as tr
        cases=[
            ("Обязательство не признаётся.","The liability is recognised."),
            ("Ставка не менее 8%.","The rate is less than 8%."),
            ("Доля не более 20%.","The share is at least 20%."),
            ("Порог более 10%.","The threshold is at least 10%."),
            ("Не допускается превышение.","Excess is allowed."),
            ("Ставка не ниже 4%.","The rate must not exceed 4%."),
            ("Капитал банка","Капитал банка"),
            ("Денежные потоки",""),
            ("Минимум 8%.","Minimum 80%."),
            ("Сумма в тыс. рублей.","The amount in millions of roubles."),
            ("Ликвидность","Liquidity "+"word "*240),
        ]
        for raw,bad in cases:
            with self.subTest(raw=raw):
                self.assertFalse(tr.consistent(raw,bad,"ru_en"))
        for raw,good in [("Доля не более 20%.","The share is at most 20%."),
                         ("Норматив не ниже 4%.","Ratio of at least 4%."),
                         ("Нет данных.","No data."),
                         ("Отчётность не представляется.","The report is not submitted.")]:
            self.assertTrue(tr.consistent(raw,good,"ru_en"),raw)
        self.assertFalse(tr.consistent("The borrower must not pay.","Заемщик должен платить.","en_ru"))

    def test_argos_localization_is_restored_only_for_equivalent_literals_in_same_order(self):
        from dataguard import translation as tr
        raw="В соответствии с 220-И значение норматива Н1.0 не менее 8,0%."
        out="In accordance with 220-I, the value of the standard H1.0 is not less than 8.0%."
        expected="In accordance with 220-И, the value of the standard Н1.0 is not less than 8,0%."
        self.assertEqual(tr.translate_many([raw],"ru_en",translator=lambda _:[out]),[expected])
        self.assertEqual(tr.translate_many([raw],"ru_en",translator=lambda _:[out.replace("8.0","9.0")]),[None])
        for before,after in [("Остаток 1,000","Balance 1.000"),("Порог -8", "Limit 8"),
                             ("Меньше 4%, больше 6%.","More than 4%, less than 6%."),
                             ("От 20% до 30%","From 30% to 20%")]:
            self.assertFalse(tr.consistent(before,after,"ru_en"))
        raw="Показатель менее 25%."
        self.assertEqual(tr.translate_many([raw],"ru_en",translator=lambda _:["The ratio is less than 25 %."]),
                         ["The ratio is less than 25%."])

    def test_runtime_cannot_publish_mutated_packages(self):
        from dataguard import translation as tr
        with tempfile.TemporaryDirectory() as folder,patch("socket.socket.connect",side_effect=AssertionError):
            folder=Path(folder)
            path=tr.package_path(folder,"ru_en")
            path.write_bytes(b"old")
            response=Mock(status_code=200)
            response.iter_bytes.return_value=iter([b"not model data"])
            with patch("httpx.stream") as remote:
                remote.return_value.__enter__.return_value=response
                with self.assertRaises(ValueError):
                    tr.install(folder,"ru_en")
                self.assertEqual(path.read_bytes(),b"old")
                self.assertFalse(remote.call_args.kwargs["follow_redirects"])
                self.assertFalse(remote.call_args.kwargs["trust_env"])
                self.assertEqual(remote.call_args.args,
                    ("GET","https://argos-net.com/v1/translate-ru_en-1_9.argosmodel"))
                for code in (301,302,307,308,401,404,429,500):
                    response.status_code=code
                    with self.assertRaises(ValueError):
                        tr.install(folder,"ru_en")
                    self.assertEqual(path.read_bytes(),b"old")
            self.assertEqual(list(folder.iterdir()),[path])

    def test_order_number_is_not_a_denial_and_explicit_exceptions_cannot_disappear(self):
        from dataguard.translation import consistent
        for ru,en in [
                ("Приказ № 107н", "Order No. 107n"),
                ("Исключение по приказу N 132н", "Exclusion under Order No. 132n"),
                ("Отразить, если иное не установлено настоящим Положением.",
                 "Report unless otherwise provided by this Regulation."),
                ("За месяц или более короткий период.","For one month or a shorter period."),
                ("На срок до трех месяцев.","For up to three months."),
                ("По обязательным неснижаемым остаткам.","For mandatory minimum balances."),
                ("Недоступные для использования остатки.","Balances not available for use."),
        ]:
            with self.subTest(ru):
                self.assertTrue(consistent(ru,en,"ru_en"))
                self.assertTrue(consistent(en,ru,"en_ru"))
        for ru,en in [
                ("Сумма по приказу 107н","No amount under Order No. 107n"),
                ("Лимит по приказу 107н","No. No. 107n"),
                ("Если иное не указано, сумма включается.","The amount is included."),
                ("Расходы включаются, кроме процентов.","Expenses are included."),
                ("Лимит более 5%.","The limit is 5%."),
                ("Срок до трех месяцев.","For up to six months."),
                ("Ставка не более 5%.","The rate is above 5%."),
                ("Лимит не применяется.","Unless the limit applies."),
                ("Не менее 15 млн рублей.","At least 15 million dollars."),
                ("Срок 5 рабочих дней.","A period of 5 calendar days."),
                ("Платежи по договорам.","Payments must be made under the contracts."),
        ]:
            with self.subTest(ru):
                self.assertFalse(consistent(ru,en,"ru_en"))

    def test_one_bad_translation_does_not_replace_a_good_neighbour(self):
        from dataguard import translation as tr
        words=["Сумма кредита","Материальные запасы","Бухгалтерский баланс"]
        results=tr.translate_many(words,"ru_en",translator=lambda xs:["Loan amount","","Balance sheet"])
        self.assertEqual(results,["Loan amount",None,"Balance sheet"])
        with self.assertRaises(ValueError):
            tr.translate_many(["a"]*257,"ru_en")
        with self.assertRaises(ValueError):
            tr.translate_many(["а"*8200],"ru_en")
        with self.assertRaises(ValueError):
            tr.translate_many(["данные"],"xx")
        self.assertEqual(tr.translate_many(["Сумма кредита"],"ru_en",translator=lambda _:[]),[None])
        with patch.dict(os.environ,{"DATAGUARD_TRANSLATION":"off"}),patch.object(tr,"Runtime",side_effect=AssertionError):
            self.assertEqual(tr.translate_many(words,"ru_en"),[None]*3)

    def test_exception_does_not_log_private_text_retain_it_or_trigger_fallback_service(self):
        from dataguard import translation as tr
        private="Сверка PRIVATE-EMAIL-TAG"
        with patch("socket.socket.connect",side_effect=AssertionError),patch("builtins.print") as output:
            translator=Mock(side_effect=RuntimeError(private))
            self.assertEqual(tr.translate_many([private],"ru_en",translator=translator),[None])
            output.assert_not_called()

    def test_long_text_is_segmented_without_dropping_the_last_clause_or_adding_numbers(self):
        from dataguard import translation as tr
        raw="Сумма кредита. "*120+"Остаток обязательств."
        chunks=[]
        def translator(parts):
            chunks.extend(parts)
            return [p.replace("Сумма кредита","Loan amount").replace("Остаток обязательств","Outstanding liabilities")
                    for p in parts]
        translated=tr.translate_many([raw],"ru_en",translator=translator)[0]
        self.assertTrue(translated.endswith("Outstanding liabilities."))
        self.assertEqual(translated.count("Loan amount"),120)
        self.assertGreater(len(chunks),1)
        self.assertLessEqual(max(map(len,chunks)),480)

    def test_short_headers_have_a_small_decoding_budget_and_never_lose_their_original_order(self):
        from dataguard.translation import Runtime
        from types import SimpleNamespace
        runtime=object.__new__(Runtime)
        runtime.codec=Mock()
        runtime.codec.encode.return_value=[["a"]*140,["b"]*5,["c"]*17,["d"]*2,["e"]*3]
        runtime.codec.decode.side_effect=lambda tokens:"".join(tokens)
        runtime.engine=Mock()
        def inference(inputs,**options):
            limit=options["max_decoding_length"]
            output=[]
            for seq in inputs:
                if len(seq)<=5:
                    self.assertLessEqual(limit,40)
                if len(seq)>100:
                    self.assertGreater(limit,140)
                self.assertEqual(options["max_input_length"],0)
                output.append(SimpleNamespace(hypotheses=[[seq[0]]*(limit if seq[0]=="d" else 1)]))
            return output
        runtime.engine.translate_batch.side_effect=inference
        self.assertEqual(runtime(list("abcde")),["a","b","c","","e"])
        self.assertLessEqual(runtime.engine.translate_batch.call_count,4)

    def test_repeated_decoder_fragments_and_pathological_anchors_do_not_delay_the_other_rows(self):
        from dataguard.translation import consistent,translate_many
        self.assertFalse(consistent("Расходы на закупку","Expenses on "*5,"ru_en"))
        raw="Приказ "+" ".join(str(i) for i in range(100))
        fake=Mock(side_effect=lambda rows:["Order" if row.startswith("Приказ") else "Assets" for row in rows])
        self.assertEqual(translate_many([raw,"Активы"],"ru_en",translator=fake),[None,"Assets"])
        fake.assert_called_once()
