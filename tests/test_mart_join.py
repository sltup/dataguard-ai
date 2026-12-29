"""An analyst joins registers, previews actual multiplication and chooses a grain before saving."""
from datetime import date
from decimal import Decimal
import unittest
from unittest.mock import patch

from dataguard import mart_join as mj


def table(fields,*rows):
    return mj.Table(fields.split(),list(rows))


def step(left="contract_id",right="ref",*,parent=0,child=1,kind="left",aggregate=()):
    return mj.Link(parent=parent,child=child,kind=kind,
        keys=[{"left":l,"right":r} for l,r in zip(left.split(),right.split(),strict=True)],
        aggregate=[dict(field=f,op=op) for f,op in aggregate])


def joined(tables,links,**kwargs):
    selected=kwargs.pop("selected",{})
    renamed=kwargs.pop("renamed",{})
    return mj.combine(tables,links,selected=selected,renamed=renamed,**kwargs)


def contracts():
    return table("contract_id currency amount",("A","RUB",100),("B","RUB",200),("C","RUB",300),
                 (None,"RUB",400))


def transactions():
    return table("ref currency amount",("A","RUB",Decimal("12.34")),("A","RUB",Decimal("5.01")),
                 ("B","RUB",Decimal("8.34")),("D","RUB",9),(None,"RUB",12))


class Reconciliation(unittest.TestCase):
    def test_hash_join_matches_independent_quadratic_reference_for_random_missing_and_duplicate_keys(self):
        from random import Random
        rng=Random(8135)
        for _ in range(65):
            left=[(rng.choice(["A","B","C",None,""]),i) for i in range(rng.randint(1,9))]
            right=[(rng.choice(["B","C","D",None,""]),10+i) for i in range(rng.randint(1,10))]
            for kind in ("inner","left","full"):
                expected=[]
                used=set()
                for a in left:
                    hits=[b for b in right if a[0] and a[0]==b[0]]
                    used.update(hits)
                    if not hits and kind!="inner":
                        expected.append(a+(None,None))
                    expected.extend(a+b for b in hits)
                if kind=="full":
                    expected.extend((None,None)+b for b in right if b not in used)
                result=joined([table("contract_id amount",*left),table("ref paid",*right)],[step(kind=kind)])
                self.assertEqual(result.rows,expected)
                self.assertEqual(result.public()["row_count"],len(expected))

    def test_strip_blank_and_duplicate_output_aliases_and_refuse_out_of_range_sum(self):
        for name in ("bad\nname","  ","/root","..","_id/field","amount."):
            with self.subTest(name=name),self.assertRaises(ValueError):
                joined([contracts(),transactions()],[step()],renamed={1:{"amount":name}})
        big=table("ref amt",("A",Decimal("9e37")),("A",Decimal("9e37")))
        with self.assertRaises(ValueError):
            joined([contracts(),big],[step(aggregate=[("amt","sum")])])

    def test_details_show_exact_loss_and_inflation_without_leaking_into_default_summary(self):
        out=joined([contracts(),transactions()],[step()])
        self.assertEqual(out.columns,["contract_id","currency","amount","ref","s2_currency","s2_amount"])
        self.assertEqual([r[0] for r in out.rows],["A","A","B","C",None])
        self.assertEqual([r[-1] for r in out.rows],[Decimal("12.34"),Decimal("5.01"),Decimal("8.34"),None,None])
        info=out.public()
        self.assertEqual(info["rows"],[])
        self.assertFalse(info["effects"])
        self.assertNotIn("12.34",str(info))
        self.assertTrue(info["repeats"])
        edge=info["links"][0]
        self.assertEqual([edge[k] for k in ("left","right","matched_left","matched_right","only_left","only_right")],
                         [4,5,2,3,2,2])
        self.assertEqual([edge[k] for k in ("pairs","output","left_null","right_null","extra_left","extra_right")],
                         [3,5,1,1,1,0])
        self.assertEqual(edge["cardinality"],"1:N")
        self.assertIn("amount",edge["numeric"])
        exposed=out.public(details=True,offset=1,limit=2)
        self.assertEqual(exposed["rows"][0],["A","RUB","100","A","RUB","5.01"])
        self.assertEqual(exposed["next"],3)
        effect=next(x for x in exposed["effects"] if x["column"]=="amount")
        self.assertEqual([effect[k] for k in ("before","after","repeated","omitted")],["1000","1100","100","0"])
        self.assertEqual([x["omitted"] for x in exposed["effects"] if x["column"]=="s2_amount"],["21"])
        self.assertFalse(any(x.get("automatic") for x in info["links"]))

    def test_aggregate_only_measures_explicitly_chosen_does_not_infer_zero_or_rewrite_source(self):
        raw=transactions()
        spec=step(aggregate=[("amount","sum"),("amount","count"),("amount","max")])
        out=joined([contracts(),raw],[spec])
        self.assertEqual(len(raw.rows),5)
        self.assertEqual(out.columns,["contract_id","currency","amount","ref","amount_sum","amount_count","amount_max"])
        self.assertEqual(out.rows[0][-3:],(Decimal("17.35"),2,Decimal("12.34")))
        self.assertEqual(out.rows[2][-3:],(None,None,None))
        self.assertEqual(len(out.rows),4)
        self.assertFalse(out.public()["repeats"])
        edge=out.public()["links"][0]
        self.assertEqual((edge["right"],edge["grouped"],edge["cardinality"],edge["raw_cardinality"]),(5,4,"1:1","1:N"))
        self.assertEqual((edge["matched_right"],edge["only_right"]),(3,2))

    def test_composite_keys_protect_currency_and_keep_identifiers_exact(self):
        a=table("contract_id currency",("A","RUB"),("A","EUR"),("009","RUB"),("B",None),(" ","RUB"),("b","EUR"))
        b=table("ref currency paid",("A","EUR",55),("A","RUB",41),(9,"RUB",4),("B",None,7),(" ","RUB",6),("B","EUR",9))
        unsafe=joined([a,b],[step()])
        self.assertEqual(unsafe.public()["links"][0]["cardinality"],"N:N")
        self.assertIn("currency",unsafe.public()["links"][0]["shared"])
        with self.assertRaises(ValueError):
            joined([a,b],[step(aggregate=[("paid","sum")])])
        out=joined([a,b],[step("contract_id currency","ref currency")])
        self.assertEqual([r[-1] for r in out.rows],[41,55,None,None,None,None])
        self.assertEqual(out.public()["links"][0]["cardinality"],"1:1")

    def test_two_independent_many_sides_need_two_aggregates_and_expose_second_effect(self):
        refunds=table("ref amount",("A",1),("A",2),("A",5))
        sources=[contracts(),transactions(),refunds]
        expanded=joined(sources,[step(),step(child=2)])
        self.assertEqual(len(expanded.rows),9)
        self.assertEqual(expanded.public()["links"][1]["cardinality"],"N:N")
        self.assertEqual(expanded.public()["links"][1]["extra_right"],3)
        effect={x["column"]:x for x in expanded.public(details=True)["effects"]}
        self.assertEqual(Decimal(effect["amount"]["repeated"]),500)
        self.assertEqual(Decimal(effect["s2_amount"]["repeated"]),Decimal("34.70"))
        self.assertEqual(Decimal(effect["s3_amount"]["repeated"]),8)
        out=joined(sources,[step(aggregate=[("amount","sum")]),step(child=2,aggregate=[("amount","sum")])])
        self.assertFalse(out.public()["repeats"])
        self.assertEqual(out.rows[0],("A","RUB",100,"A",Decimal("17.35"),"A",8))

    def test_chain_uses_actual_parent_and_inner_left_full_handle_unmatched_nulls(self):
        codes=table("id label",("A","TA"),("D","TD"),(None,"Missing"))
        out=joined([contracts(),transactions(),codes],
                   [step(kind="full"),step("ref","id",parent=1,child=2,kind="left")])
        self.assertEqual([r[-1] for r in out.rows],["TA","TA",None,None,None,"TD",None])
        self.assertEqual(len(joined([contracts(),transactions()],[step(kind="inner")]).rows),3)
        empty=joined([contracts(),table("ref",("Z",))],[step(kind="inner")])
        self.assertEqual(empty.public()["blocked"],"empty")
        self.assertFalse(empty.public()["repeats"])

    def test_distinguish_dates_typed_numbers_boolean_null_and_case_without_guessing(self):
        a=table("contract_id",(False,),(1,),(Decimal("2.00"),),("Z",),(date(2025,2,1),),("",))
        b=table("ref note",(0,"bool"),("1","str"),(2,"decimal"),("z","case"),("2025-02-01","date"),("","empty"))
        self.assertEqual([r[-1] for r in joined([a,b],[step()]).rows],[None,None,"decimal",None,None,None])

    def test_missing_amount_suppresses_partial_sums_unrelated_groups_still_available(self):
        b=table("ref paid",("A",None),("A",9),("B",0),(None,5),(None,4))
        out=joined([contracts(),b],[step(kind="full",aggregate=[("paid","sum"),("paid","count")])])
        self.assertEqual([r[-2:] for r in out.rows],[(None,1),(0,1),(None,None),(None,None),(5,1),(4,1)])
        self.assertEqual(out.public()["links"][0]["incomplete"],1)
        for group in [table("ref paid",("A","bad")),table("ref paid",("A",True))]:
            with self.assertRaises(ValueError):
                joined([contracts(),group],[step(aggregate=[("paid","sum")])])

    def test_projection_renames_non_key_and_conflicting_headers_cannot_change_link(self):
        result=joined([contracts(),transactions()],[step()],
                      selected={0:["contract_id","amount"],1:["amount"]},renamed={1:{"amount":"Платёж"}})
        self.assertEqual(result.columns,["contract_id","amount","Платёж"])
        self.assertEqual(result.rows[0],("A",100,Decimal("12.34")))
        self.assertEqual(result.public()["fields"][-1],{"source":1,"field":"amount","name":"Платёж","op":None})
        for opt in [dict(selected={1:["ignored"]}),dict(renamed={1:{"amount":"contract_id"}}),
                    dict(selected={0:[],1:[]}),dict(renamed={0:{"amount":"x\0"}})]:
            with self.assertRaises(ValueError):
                joined([contracts(),transactions()],[step()],**opt)

    def test_disconnect_cycle_ambiguous_names_nonexistent_keys_and_reused_aggregated_fields_rejected(self):
        c=table("id",("A",))
        for links in [[step()],[step(),step(child=1)],[step(),step("id","ref",parent=2,child=1)],
                      [step(),step("missing","id",parent=1,child=2)],
                      [step(aggregate=[("amount","sum")]),step("amount","id",parent=1,child=2)],
                      [step("contract_id contract_id","ref currency"),step("contract_id","id",child=2)]]:
            with self.subTest(links=links),self.assertRaises(ValueError):
                joined([contracts(),transactions(),c],links)
        with self.assertRaises(ValueError):
            joined([table("a A",("A","A")),c],[step("a","id")])

    def test_refuse_cross_product_before_materializing_and_bound_pages(self):
        rows=[("A",)]*1000
        out=joined([mj.Table(["contract_id"],rows),mj.Table(["ref"],rows)],[step()])
        info=out.public(details=True)
        self.assertEqual(info["links"][0]["output"],1_000_000)
        self.assertEqual(info["blocked"],"rows")
        self.assertEqual(out.rows,[])
        self.assertEqual(info["rows"],[])
        with patch.object(mj,"MAX_CELLS",5):
            out=joined([contracts(),transactions()],[step()])
            self.assertEqual(out.public()["blocked"],"cells")
            self.assertFalse(out.public(details=True)["rows"])
        with patch.object(mj,"MAX_OUTPUT_BYTES",8):
            out=joined([contracts(),transactions()],[step()])
            self.assertEqual(out.public()["blocked"],"bytes")

    def test_does_not_show_single_total_across_currencies_or_count_ids_as_money(self):
        a=table("contract_id currency amount",("A","RUB",25),("B","EUR",23))
        out=joined([a,transactions()],[step()])
        details=out.public(details=True)
        self.assertNotIn("amount",[x["column"] for x in details["effects"]])
        self.assertIn(0,details["incomparable"])
        self.assertTrue(details["repeats"])
        single=table("contract_id currency amount",("A","RUB",25),("B","RUB",23))
        counts=joined([single,transactions()],[step()],selected={0:["contract_id"],1:["ref"]})
        self.assertFalse(counts.public(details=True)["effects"])

    def test_mixed_direction_duplicates_are_distinguished_from_true_many_to_many(self):
        a=table("contract_id",("A",),("A",),("B",))
        b=table("ref",("A",),("B",),("B",))
        info=joined([a,b],[step()]).public()["links"][0]
        self.assertEqual(info["cardinality"],"mixed")
        self.assertEqual(info["many_many"],0)
        self.assertEqual((info["extra_left"],info["extra_right"]),(1,1))
