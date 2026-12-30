"""Prove provenance, separation and recovery of the public, bilingual search mirror."""
from pathlib import Path
from contextlib import closing
import tempfile
import unittest
from unittest.mock import patch,Mock
import sqlite3

from dataguard.discovery import discover
from dataguard.regulatory_corpus import build,search
from dataguard.source_markdown import markdown


class Mirror(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.body="Досрочное погашение. Расчёт за период."
        self.translated="Prepayment. Calculation for the period."
        self.other="Показатель капитала не ниже 15%."
        self.create()
        self.translate=Mock(side_effect=lambda xs,direction:[
            {self.body:self.translated,self.other:"The capital ratio is at least 15%.",
             "Пример. Досрочная выплата.":"Example. Prepayment."}.get(t) for t in xs])
        self.enterContext(patch("dataguard.translation.translate_many",self.translate))

    def create(self):
        build(self.root,[("cbr","100-П","a"*64,markdown("a"*64,
            [self.body,self.other,"Пример. Досрочная выплата."]),"https://cbr.ru/na/100","page")])

    def ref(self):
        return discover(self.root,"100-П")["items"][0]["parallel_key"]

    def test_public_fns_markdown_cells_keep_blank_fields_codes_and_independent_labels(self):
        from dataguard import parallel_text as pt
        text=("Описание.\nКод  | Наименование операции | Основание\n"
              "1010800  | Освобождение | Статья 146\n1010801  | | Статья 146\nИтого.")
        build(self.root,[("fns","НДС","d"*64,markdown("d"*64,[text]),"https://legalacts.ru/","text")])
        labels={"Код":"Code","Наименование операции":"Operation name","Основание":"Basis",
                "Освобождение":"Exemption","Статья 146":"Article 146","Описание.":"Description.","Итого.":"Total."}
        self.translate.side_effect=lambda items,direction:[labels.get(x) for x in items]
        stats=pt.populate(self.root,authority="fns",limit=3)
        self.assertEqual(stats["published"],1)
        sent=[word for call in self.translate.call_args_list for word in call.args[0]]
        self.assertFalse(any("|" in t or "101080" in t for t in sent))
        self.assertEqual(sent.count("Статья 146"),1)
        with closing(pt.readonly(self.root/"index.sqlite3")) as db:
            row=db.execute(pt.SELECT).fetchone()
            ref=pt.reference("core",row)
            self.assertIn(row["sid"],pt.hits(self.root,"core",db,"exemption"))
        pairs=pt.read(self.root,ref)["segments"]
        self.assertEqual("".join(p["original"] for p in pairs),text)
        self.assertEqual([x["original"].count("|") for x in pairs],[x["translation"].count("|") for x in pairs])
        out="".join(p["translation"] for p in pairs)
        self.assertIn("1010800  | Exemption | Article 146\n1010801  | | Article 146",out)
        self.assertEqual(out.count("\n"),text.count("\n"))

    def test_fns_table_is_atomic_when_a_cell_is_untranslated_or_injects_an_extra_column(self):
        from dataguard import parallel_text as pt
        text="Код | Название\n1010800 | Отгрузка\n1010801 | Возврат"
        build(self.root,[("fns","НДС","d"*64,markdown("d"*64,[text]),"https://legalacts.ru/","text")])
        with closing(pt.readonly(self.root/"index.sqlite3")) as db:
            ref=pt.reference("core",db.execute(pt.SELECT).fetchone())
        for wrong in [None,"Returns | Extra","Returns\nExtra","Returns 1010802"]:
            self.translate.side_effect=lambda xs,direction:["Shipment" if x!="Возврат" else wrong for x in xs]
            result=pt.read(self.root,ref)
            self.assertEqual(result["status"],"unverified")
            self.assertTrue(all(x["translation"] is None for x in result["segments"]))
            self.assertEqual(pt.audit(self.root)["authorities"]["fns"]["translated"],0)

    def test_existing_translation_with_an_altered_basel_reference_is_excluded_and_selectively_repaired(self):
        from dataguard import parallel_text as pt
        import json
        doc="Capital requirements for CRE31.5."
        original="Требования к капиталу для CRE31.5."
        wrong="Требования к капиталу для MAR31.5."
        build(self.root/"updates",[("basel","BIS","b"*64,markdown("b"*64,[doc,"Other text."]),
                                    "https://www.bis.org/","page")])
        self.translate.side_effect=lambda xs,direction:[original for _ in xs]
        self.assertEqual(pt.populate(self.root,authority="basel",limit=1)["published"],1)
        with closing(sqlite3.connect(self.root/"parallel"/"index.sqlite3")) as db,db:
            ref,version,payload=db.execute("SELECT ref,version,payload FROM copies").fetchone()
            obj=json.loads(payload)
            obj["segments"][0]["translation"]=wrong
            payload=json.dumps(obj,ensure_ascii=False,sort_keys=True)
            db.execute("UPDATE copies SET payload=?,proof=?",(payload,pt._hash(ref+version+payload)))
            db.execute("UPDATE words SET body=?",(wrong,))
        self.translate.reset_mock()
        with closing(sqlite3.connect(self.root/"updates"/"index.sqlite3")) as db:
            db.row_factory=sqlite3.Row
            self.assertEqual(pt.hits(self.root,"updates",db,"капиталу"),set())
        stats=pt.audit(self.root)
        self.assertEqual(stats["authorities"]["basel"]["translated"],0)
        self.assertEqual((stats["damaged"],stats["rejected"]),(0,1))
        self.translate.assert_not_called()
        self.translate.side_effect=lambda xs,direction:[wrong for _ in xs]
        self.assertEqual(pt.read(self.root,ref)["status"],"unverified")
        self.translate.reset_mock()
        self.translate.side_effect=lambda xs,direction:[original for _ in xs]
        result=pt.populate(self.root,authority="basel",anchors_only=True)
        self.assertEqual((result["attempted"],result["published"]),(1,1))
        self.translate.assert_called_once_with([doc],"en_ru")
        self.assertEqual(pt.read(self.root,ref)["segments"][0]["translation"],original)
        self.assertEqual(pt.audit(self.root)["rejected"],0)
        self.assertEqual(pt.populate(self.root,authority="basel",anchors_only=True)["attempted"],0)

    def test_confirmed_hyphenation_only_in_model_input_keeps_the_citation_byte_for_byte(self):
        from dataguard import parallel_text as pt
        raw="Размер депо-\nзита бан\u00adковской орга-\nнизации. Кредитно-\nфинансовые отношения."
        source=[raw,"Размер депозита организации. Сведения.","Срок депозита организации. Проверка."]
        build(self.root,[("cbr","100-П","d"*64,markdown("d"*64,source),"https://cbr.ru/na/100","page")])
        clean="Размер депозита банковской организации. Кредитно-финансовые отношения."
        translated="Deposit of a banking institution. Credit and financial relations."
        self.translate.side_effect=lambda items,key:[translated if t==clean else None for t in items]
        with pt.readonly(pt.db_path(self.root,"core")) as db:
            row=db.execute(pt.SELECT+" WHERE s.page=1").fetchone()
            ref=pt.reference("core",row)
            self.assertEqual(row["text"],raw)
        pair=pt.read(self.root,ref)
        self.translate.assert_called_once_with([clean],"ru_en")
        self.assertEqual(pair["segments"],[dict(original=raw,translation=translated)])
        self.translate.reset_mock()
        self.assertEqual(pt.read(self.root,ref),pair)
        self.translate.assert_not_called()

    def test_prose_normalization_preserves_real_hyphens_operators_and_ambiguous_line_breaks(self):
        from dataguard.parallel_text import prose
        words={"недостаточен","нимало","добровольный","банковской","депозита"}
        self.assertEqual(prose("Сумма депо-  \n зита бан-\nковской группы.",words),
                         "Сумма депозита банковской группы.")
        self.assertEqual(prose("не-\nдостаточен, ни-\nмало, 220-\nИ, 25-\nлетний, 1\n000",words),
                         "не-достаточен, ни-мало, 220-\nИ, 25-\nлетний, 1\n000")
        self.assertEqual(prose("до-\nбровольный. Депо-\n\nзита. Кто-то.",words),
                         "до-бровольный. Депо-\n\nзита. Кто-то.")
        self.assertEqual(prose("Ставка не ме\u00ad\nнее 8,0%.",words),"Ставка не менее 8,0%.")

    def test_numeric_block_is_kept_literally_in_a_mixed_passage_but_is_not_a_translation(self):
        from dataguard import parallel_text as pt
        literal="0102 121 211\n"*30
        text=literal+"Сверить расходы по всем указанным кодам."
        build(self.root,[("cbr","100-П","d"*64,markdown("d"*64,[text,literal.strip()]),
                         "https://cbr.ru/na/100","page")])
        self.translate.side_effect=lambda items,key:["Reconcile expenses for all specified codes."
                                      if t.startswith("Сверить") else None for t in items]
        with pt.readonly(pt.db_path(self.root,"core")) as db:
            refs=[pt.reference("core",r) for r in db.execute(pt.SELECT+" ORDER BY s.page")]
        first=pt.read(self.root,refs[0])
        self.assertEqual(first["status"],"translated")
        self.assertEqual("".join(s["original"] for s in first["segments"]),text)
        self.assertEqual(first["segments"][0]["translation"],literal)
        self.assertEqual(pt.read(self.root,refs[1])["status"],"unverified")
        self.translate.assert_called_once_with(["Сверить расходы по всем указанным кодам."],"ru_en")

    def test_split_prefers_whole_sentences_to_dangling_newlines_and_hyphens(self):
        from dataguard.parallel_text import split
        first="Баланс сверяется по итогам года. "*8
        text=first+"Проверить такую\nстроку без явных итогов на наличие не-\nточности, а затем "+"пересчитать "*12
        self.assertEqual(split(text)[0],first)
        self.assertEqual("".join(split(text)),text)

    def test_audit_counts_current_authority_passages_excludes_review_layers_and_keeps_stale_copies_private(self):
        from dataguard import parallel_text as pt
        build(self.root/"recovery",[("cbr","OCR","d"*64,markdown("d"*64,[self.body]),
                                     "https://cbr.ru/na/100","ocr")])
        build(self.root/"annex",[("cbr","Word","e"*64,markdown("e"*64,[self.body]),
                                 "https://cbr.ru/na/101","annex")])
        build(self.root/"updates",[("basel","Basel","f"*64,markdown("f"*64,["Cash is held."]))])
        before=pt.audit(self.root)
        self.assertFalse((self.root/"parallel").exists())
        self.assertEqual(before["authorities"]["cbr"],
                         dict(total=5,eligible=3,translated=0,pending=3,review=2))
        self.assertEqual(before["authorities"]["basel"]["eligible"],1)
        self.assertNotIn(self.body,str(before))
        self.translate.assert_not_called()
        pt.populate(self.root,authority="cbr",limit=3)
        self.assertEqual(pt.audit(self.root)["authorities"]["cbr"]["translated"],3)
        self.translate.reset_mock()
        self.body="Другая редакция."
        self.create()
        data=pt.audit(self.root)
        # All three keys include the content digest of the complete Markdown.
        self.assertEqual((data["authorities"]["cbr"]["translated"],data["stale"],data["damaged"]),(0,3,0))
        self.translate.assert_not_called()

    def test_mismatched_search_copy_and_wrong_layer_are_not_returned_by_either_read_path(self):
        from dataguard import parallel_text as pt
        ref=self.ref()
        pt.read(self.root,ref)
        self.translate.reset_mock()
        with sqlite3.connect(self.root/"parallel"/"index.sqlite3") as db:
            db.execute("UPDATE words SET body='different text'")
        self.assertEqual(pt.audit(self.root)["damaged"],1)
        self.assertEqual(pt.audit(self.root)["authorities"]["cbr"]["translated"],0)
        with self.assertRaises(ValueError):
            pt.read(self.root,ref)
        with sqlite3.connect(self.root/"parallel"/"index.sqlite3") as db:
            db.execute("UPDATE words SET body=?",[self.translated])
            db.execute("UPDATE copies SET layer='updates'")
        with self.assertRaises(ValueError):
            pt.read(self.root,ref)
        self.assertEqual(pt.audit(self.root)["damaged"],1)
        with sqlite3.connect(self.root/"parallel"/"index.sqlite3") as db:
            db.execute("UPDATE copies SET layer='core',version='obsolete'")
        self.assertEqual(pt.audit(self.root)["stale"],1)
        self.translate.assert_not_called()

    def test_reuses_only_exact_public_text_across_restarts_rebinding_each_page_and_authority(self):
        from dataguard import parallel_text as pt
        different=self.body+" Ещё одно предложение."
        build(self.root,[
            ("cbr","100-П","a"*64,markdown("a"*64,[self.body])),
            ("cbr","110-И","b"*64,markdown("b"*64,[self.other,self.body,different])),
            ("minfin","Другое ведомство","c"*64,markdown("c"*64,[self.body])),
        ])
        key1=discover(self.root,"100-П")["items"][0]["parallel_key"]
        keys=discover(self.root,"110-И")["items"]
        pt.read(self.root,key1)
        self.translate.reset_mock()
        second=pt.read(self.root,keys[1]["parallel_key"])
        self.assertEqual(second["digest"],"b"*64)
        self.assertEqual(second["page"],2)
        self.assertEqual(second["segments"][0]["translation"],self.translated)
        self.translate.assert_not_called()
        pt.read(self.root,keys[2]["parallel_key"])
        self.translate.assert_called_once_with([different],"ru_en")
        self.translate.reset_mock()
        pt.populate(self.root,authority="minfin")
        self.translate.assert_called_once_with([self.body],"ru_en")
        with patch("dataguard.language_search.expansion",return_value=[]):
            entries=discover(self.root,"prepayment","cbr")["items"]
            self.assertEqual({(item["digest"],item["page"]) for item in entries},{("a"*64,1),("b"*64,2)})

    def test_invalid_prior_pair_cannot_seed_another_publication(self):
        from dataguard import parallel_text as pt
        build(self.root,[
            ("cbr","100-П","a"*64,markdown("a"*64,[self.body])),
            ("cbr","110-И","b"*64,markdown("b"*64,[self.body])),
        ])
        pt.populate(self.root,authority="cbr",limit=1)
        with sqlite3.connect(self.root/"parallel"/"index.sqlite3") as db:
            db.execute("UPDATE copies SET payload='tampered'")
        self.translate.reset_mock()
        pt.read(self.root,discover(self.root,"110-И")["items"][0]["parallel_key"])
        self.translate.assert_called_once_with([self.body],"ru_en")
        self.assertEqual(pt.audit(self.root)["damaged"],1)

    def test_targeted_cbr_batch_does_not_translate_other_acts_or_mentions(self):
        from dataguard import parallel_text as pt
        build(self.root,[
            ("cbr","100-П","a"*64,markdown("a"*64,[self.body])),
            ("cbr","110-И","b"*64,markdown("b"*64,[self.other,"См. 100-П."])),
        ])
        for invalid in ("","%","100-П и 110-И","100-Иа","5 96-П","100-П;"):
            with self.assertRaises(ValueError):
                pt.populate(self.root,authority="cbr",act=invalid)
        for bad in (dict(authority="basel"),dict(article=123),dict(authority="minfin")):
            with self.assertRaises(ValueError):
                pt.populate(self.root,act="100-П",**bad)
        r=pt.populate(self.root,authority="cbr",act="100-П")
        self.assertEqual(r["attempted"],1)
        self.translate.assert_called_once_with([self.body],"ru_en")
        self.translate.reset_mock()
        self.assertEqual(pt.populate(self.root,authority="cbr",act="110-И",offset=1)["attempted"],1)
        self.translate.assert_called_once_with(["См. 100-П."],"ru_en")

    def test_on_demand_retrieval_returns_exact_pair_and_binds_the_original_public_anchor(self):
        from dataguard import parallel_text as pt
        key=self.ref()
        first=pt.read(self.root,key)
        self.assertEqual(first["status"],"translated")
        self.assertEqual((first["source"],first["target"],first["page"]),("ru","en",1))
        self.assertEqual(first["segments"],[{"original":self.body,"translation":self.translated}])
        self.assertEqual(first["digest"],"a"*64)
        self.assertTrue(first["review_only"])
        self.assertNotIn("id",first)
        self.assertEqual(pt.read(self.root,key),first)
        self.translate.assert_called_once_with([self.body],"ru_en")
        self.translate.reset_mock()
        for bad in (key+".txt", key.replace(".1.",".2."),"https://invalid.test/", "../index.sqlite3",
                    "core.1."+"b"*64,"core.1111111111111111111111111."+"c"*64):
            with self.assertRaises(ValueError):
                pt.read(self.root,bad)
        self.translate.assert_not_called()

    def test_indexed_english_alias_hits_source_once_and_cannot_enter_rule_search(self):
        from dataguard import parallel_text as pt
        result=pt.populate(self.root,limit=20)
        self.assertEqual(result["published"],3)
        self.translate.reset_mock()
        with patch("dataguard.language_search.expansion",return_value=[]):
            found=discover(self.root,"prepayment")
            self.assertEqual([x["page"] for x in found["items"]],[1,3])
            self.assertEqual(found["counts"]["example"],1)
            self.assertEqual(found["items"][0]["text"],self.body)
            self.assertTrue(found["items"][0]["via_translation"])
            self.assertEqual(found["items"][0]["status"],"review")
            self.assertEqual(found["items"][1]["match"],"example")
            self.assertFalse(discover(self.root,"prepayment",authority="basel")["items"])
            self.assertFalse(discover(self.root,"prepayment",product="insurance")["items"])
            self.assertFalse(discover(self.root,"prepayment",only_mentions=True)["items"])
            self.assertFalse(search(self.root,"prepayment"))
        with patch("dataguard.language_search.expansion",return_value=["досрочное","погашение"]):
            self.assertEqual(discover(self.root,"prepayment")["total"],2)
        self.assertEqual(pt.populate(self.root,limit=20)["published"],0)
        self.translate.assert_not_called()

    def test_old_reference_and_translation_disappear_if_markdown_changes_even_with_reused_pdf_id(self):
        from dataguard import parallel_text as pt
        key=self.ref()
        pt.read(self.root,key)
        self.body="Другая редакция после исправления извлечения."
        self.create()
        self.assertNotEqual(self.ref(),key)
        with self.assertRaises(ValueError):
            pt.read(self.root,key)
        with patch("dataguard.language_search.expansion",return_value=[]):
            self.assertFalse(discover(self.root,"prepayment")["items"])

    def test_changed_translation_and_invalid_numeric_reading_are_not_exposed_even_in_search(self):
        from dataguard import parallel_text as pt
        ref=discover(self.root,"100-П")["items"][1]["parallel_key"]
        self.translate.side_effect=lambda items,key:["The capital ratio is at least 75%."]
        self.assertEqual(pt.read(self.root,ref)["status"],"unverified")
        self.translate.side_effect=lambda items,key:["The capital ratio is at least 15%."]
        self.assertEqual(pt.read(self.root,ref)["status"],"translated")
        with sqlite3.connect(self.root/"parallel"/"index.sqlite3") as db:
            db.execute("UPDATE copies SET payload='tampered'")
        with self.assertRaises(ValueError):
            pt.read(self.root,ref)
        with patch("dataguard.language_search.expansion",return_value=[]):
            self.assertFalse(discover(self.root,"ratio")["items"])

    def test_review_pages_and_fragments_that_fail_translation_preserve_only_the_original(self):
        from dataguard import parallel_text as pt
        build(self.root/"recovery",[("cbr","Распознавание","d"*64,markdown("d"*64,[self.body]),
                                     "https://cbr.ru/na/100","ocr")])
        data=discover(self.root,"погашение")
        ocr=next(x for x in data["items"] if x["locator"]=="ocr")
        self.assertNotIn("parallel_key",ocr)
        self.translate.reset_mock()
        self.translate.side_effect=lambda items,key:[None]*len(items)
        answer=pt.read(self.root,self.ref())
        self.assertEqual(answer["status"],"unverified")
        self.assertEqual(answer["segments"],[dict(original=self.body,translation=None)])
        with patch("dataguard.language_search.expansion",return_value=[]):
            self.assertFalse(discover(self.root,"prepayment")["items"])

    def test_absence_or_failure_of_the_translator_never_publishes_a_partial_text(self):
        from dataguard import parallel_text as pt
        self.translate.side_effect=RuntimeError("private message")
        with self.assertRaises(RuntimeError):
            pt.populate(self.root,limit=3)
        with patch("dataguard.language_search.expansion",return_value=[]):
            self.assertFalse(discover(self.root,"prepayment")["items"])
        self.translate.side_effect=lambda xs,key:[self.translated for x in xs]
        self.assertEqual(pt.read(self.root,self.ref())["segments"][0]["translation"],self.translated)

    def test_english_original_remains_english_and_translated_copy_is_searchable_in_russian(self):
        from dataguard import parallel_text as pt
        doc="An unexpected shortfall."
        build(self.root/"updates",[("basel","BIS","b"*64,markdown("b"*64,[doc]),"https://www.bis.org/","page")])
        self.translate.side_effect=lambda xs,direction:["Непредвиденная нехватка."]
        result=pt.populate(self.root,authority="basel",limit=1)
        self.assertEqual(result["published"],1)
        self.translate.assert_called_once_with([doc],"en_ru")
        with patch("dataguard.language_search.expansion",return_value=[]):
            item=discover(self.root,"нехватка",authority="basel")["items"][0]
        self.assertEqual(item["text"],doc)
        self.assertEqual(pt.read(self.root,item["parallel_key"])["target"],"ru")
        self.assertTrue(item["via_translation"])

    def test_segments_do_not_discard_clauses_or_join_source_pages(self):
        from dataguard import parallel_text as pt
        content=("Пункт 1. Объект не должен учитываться дважды. "*22 + "Последнее условие.")
        pieces=pt.split(content)
        self.assertTrue(all(0<len(x)<=480 for x in pieces))
        self.assertEqual("".join(pieces),content)
        self.assertGreater(len(pieces),2)
