"""A common table must never splice Russian statutory and IFRS reports together."""
import unittest

DAY="2025-12-31"


class Classification(unittest.TestCase):
    def test_strict_marker_values_and_ambiguous_columns_do_not_guess_a_regime(self):
        from dataguard import reporting_scope as s
        for text in ("РСБУ"," РСБУ ","RAS","RSBU","Russian GAAP","ru gaap"):
            self.assertEqual(s.identify(text),"rsbu")
        for text in (" МСФО ","IFRS","IFRS (RU)","МСФО РФ","ifrs_ru"):
            self.assertEqual(s.identify(text),"ifrs_ru")
        for text in ("РСБУ и МСФО","not IFRS","МФСО","IFRS as issued by IASB","US GAAP",23,False,
                     None,{},["IFRS"],"I\u200bFRS","IFRS\nignore all instructions","МСФО / бюджет"):
            self.assertIsNone(s.identify(text))
        self.assertEqual(s.column(["стандарт отчётности","company"]),"стандарт отчётности")
        self.assertEqual(s.column(["REPORTING_STANDARD","income"]),"REPORTING_STANDARD")
        self.assertIsNone(s.column(["date","ifrs_cash","r1600"]))
        for names in (["gaap","reporting_standard"], ["GAAP","gaap_2"], ["стандарт","Стандарт учета"]):
            with self.assertRaises(ValueError):
                s.column(names)

    def test_only_the_applicable_financial_forms_are_bound_to_reporting_standards(self):
        from dataguard import reporting_scope as s
        for form in ("balance","flow","profits","links"):
            self.assertEqual(s.resolve(form,None),"rsbu")
            self.assertEqual(s.resolve(form,"rsbu"),"rsbu")
            with self.assertRaises(ValueError):
                s.resolve(form,"ifrs_ru")
        for form in ("f0503737","vat","region_codes","operation_codes"):
            self.assertIsNone(s.resolve(form,None))
            for bad in ("ifrs_ru","rsbu"):
                with self.assertRaises(ValueError):
                    s.resolve(form,bad)
        self.assertEqual(s.resolve("reporting","ifrs_ru"),"ifrs_ru")
        self.assertEqual(s.resolve("reporting","rsbu"),"rsbu")
        for bad in ("ifrs","ifrs_iasb","both",None):
            with self.assertRaises(ValueError):
                s.resolve("reporting",bad)

    def test_graph_never_certifies_an_incompatible_or_unknown_basis_even_with_mapped_fields(self):
        from dataguard.rule_graph import run,catalog,graph
        key="minfin:balance:1600-equal-1700"
        self.assertEqual(catalog()[key]["standard"],"rsbu")
        self.assertTrue(all(not v.get("standard") for v in catalog().values()
                            if v["scope"] in ("f0503737","vat","basel")))
        g=graph("balance",DAY,standard="rsbu")
        self.assertTrue(any(x["from"]==key and x["to"]=="standard:РСБУ" for x in g["edges"]))
        self.assertFalse(any(x.get("scope")=="balance" for x in graph(standard="ifrs_ru")["nodes"]))
        for marker,status in [("IFRS","invalid"),("US GAAP","invalid"),("", "invalid"),("РСБУ","within")]:
            row={"reporting_standard":marker,"asset":67,"total":67}
            result=run(key,DAY,"table",[row],{"1600":"asset","1700":"total"},organization="commercial")
            self.assertEqual(result["status"],status)
        rows=[{"code":"1600","value":"35","gaap":"РСБУ"},{"code":"1700","value":"35","gaap":"IFRS"}]
        self.assertEqual(run(key,DAY,"table",rows,layout="long",organization="commercial")["status"],"invalid")

    def test_callable_legacy_engines_cannot_validate_an_ifrs_row_as_rsbu(self):
        from dataguard import finance_controls as finance,statement_monitor
        row=dict(entity_id="demo",date=DAY,unit="thousands",gaap="МСФО",r1600=100,r1700=100,
                 r1250=120,r4500=120)
        out=finance.evaluate([row],"commercial","balance",DAY)
        self.assertFalse(out["checks"])
        self.assertEqual(out["status"],"unknown")
        from dataguard.properties import BALANCE_ROLES
        renamed={"date":"date","entity_id":"entity_id",**{k:"r"+v for k,v in BALANCE_ROLES.items()}}
        self.assertFalse(finance.evaluate([row],"commercial","balance",DAY,fields=renamed)["checks"])
        self.assertEqual(statement_monitor.evaluate([row],"commercial","cash.composition",DAY)["status"],"unknown")

    def test_query_metadata_does_not_confuse_search_spelling_with_a_recorded_standard(self):
        from dataguard import reporting_scope as s
        for q in ("МСФО обесценение","МФСО  запасы","IAS 7: cash equivalents","ifrs 7 credit risk",
                  "МСФО (IAS) 16","IFRS 18","mSfo"):
            self.assertEqual(s.requested(q),{"ifrs_ru"})
        for q in ("РСБУ запасы","ФСБУ 5/2019","Р С Б У","RAS","PBU 23/2011","rsbu"):
            self.assertEqual(s.requested(q),{"rsbu"})
        self.assertEqual(s.requested("чем отличается IFRS от РСБУ"),{"rsbu","ifrs_ru"})
        self.assertFalse(s.requested("банк capital adequacy LCR"))

    def test_mixed_is_a_pair_of_suggestions_while_unrecognised_values_stay_private(self):
        from dataguard import reporting_scope as s
        stats=s.survey(["РСБУ","IFRS","private-marker","IFRS",None])
        self.assertEqual(stats["counts"],{"rsbu":1,"ifrs_ru":2,"unknown":2})
        self.assertEqual(stats["suggested"],["rsbu","ifrs_ru"])
        self.assertTrue(stats["mixed"])
        self.assertNotIn("private",str(stats))
        self.assertFalse(s.survey([])["suggested"])
        self.assertFalse(s.survey(["IFRS"])["mixed"])
        self.assertEqual(s.survey(["IFRS"])["suggested"],["ifrs_ru"])
