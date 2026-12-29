"""Independent expected numbers for synthetic internal policies. No legal inference."""
from decimal import Decimal
import json
import unittest

from dataguard import internal_calculations as ic, internal_examples as demo


DAY="2025-12-31"
EXPECTED={
    "margin":("M-01","3280.00","3200.00","gross_weight"),
    "treasury":("T-01","23700.00","26200.00","posting_date"),
    "credit":("F-01","2505.00","1500.00","prior_horizon"),
}


def run(case,version="fault",**kwargs):
    return ic.evaluate(case,demo.tables(case,version),DAY,include_rows=True,**kwargs)


def observations(result):
    return {row["object"]:row for row in result["rows"]}


class InternalControls(unittest.TestCase):
    def test_trace_explains_the_gap_and_wrong_inputs_cannot_masquerade_as_a_confirmed_method(self):
        m=observations(run("margin"))["M-01"]
        self.assertEqual(m["drivers"]["pool_net_kg"],"320.0")
        self.assertEqual(m["drivers"]["pool_gross_kg"],"360.0")
        self.assertEqual(m["drivers"]["before_returns"],"800.00")
        b=demo.tables("margin","fault")
        # A compensating error leaves margin and the top-level identity unchanged.
        b["margin_report"][0].update(net_sales="9601",goods_cost="5601")
        row=observations(ic.evaluate("margin",b,DAY,include_rows=True))["M-01"]
        self.assertTrue(row["different"])
        self.assertFalse(row["causes"])
        t=observations(run("treasury"))["T-01"]
        self.assertEqual(t["posting_effect"],[{"start":"2025-12-11","until":"2025-12-16","days":5,
            "principal_delta":"1825000.00","interest_delta":"2500.00"}])
        self.assertEqual(t["alternative_totals"]["posting_date"],"26200.00")
        f=observations(run("credit"))["F-01"]
        self.assertEqual(f["components"]["year_2"],"1005.00")
        self.assertEqual([x["outside_first_year"] for x in f["scenarios"]],["588.00","2256.00"])
        self.assertEqual(f["alternative_totals"]["prior_horizon"],"1500.00")
        self.assertEqual(f["alternative_totals"]["no_survival"],"2550.00")
        self.assertEqual(f["stage_drivers"],["dpd"])
        self.assertEqual(observations(run("credit"))["F-03"]["stage_drivers"],["default"])
        for case in EXPECTED:
            data=ic.evaluate(case,demo.tables(case,"fault"),DAY)
            self.assertNotIn("alternative_totals",str(data))

    def test_rate_and_both_payment_dates_split_the_counterfactual_without_assuming_one_delay(self):
        b=demo.tables("treasury","normal")
        b["treasury_events"][0]["posting_date"]="2025-12-19"
        row=observations(ic.evaluate("treasury",b,DAY,include_rows=True))["T-01"]
        self.assertFalse(row["causes"])
        self.assertEqual([s["days"] for s in row["posting_effect"]],[5,3])
        self.assertEqual([s["interest_delta"] for s in row["posting_effect"]],["2500.00","2100.00"])
        self.assertEqual(row["alternative_totals"]["posting_date"],"28300.00")

    def test_partial_only_blocks_dependent_groups_and_preserves_known_anomaly_during_monitoring(self):
        b=demo.tables("credit","fault")
        expected=ic.evaluate("credit",b,DAY)["baseline"]
        b["risk_curves"][-1]["recoveries"]=""
        result=ic.evaluate("credit",b,DAY,include_rows=True,baseline=expected)
        self.assertTrue(result["incomplete"])
        self.assertEqual(result["differences"],1)
        self.assertEqual(set(observations(result)),{"F-01","F-02"})
        self.assertEqual(result["status"],"breach")
        b=demo.tables("treasury","fault")
        b["tranches"][1]["spread"]=""
        self.assertEqual(set(observations(ic.evaluate("treasury",b,DAY,include_rows=True))),{"T-01"})
        b=demo.tables("credit","fault")
        b["risk_curves"][0]["facility_id"]="orphan"
        result=ic.evaluate("credit",b,DAY,include_rows=True)
        self.assertEqual(result["status"],"unknown")
        self.assertFalse(result["rows"])

    def test_limit_owner_drilldown_only_and_show_deviations_first(self):
        b=demo.tables("margin","normal")
        for n in range(32):
            for sheet,rows in demo.tables("margin","fault" if n==31 else "normal").items():
                b[sheet].extend(dict(r,entity_id=f"org-{n:02d}") for r in rows)
        result=ic.evaluate("margin",b,DAY,include_rows=True)
        self.assertEqual(result["total"],66)
        self.assertEqual(result["differences"],2)
        self.assertEqual(len(result["rows"]),50)
        self.assertTrue(result["truncated"])
        self.assertTrue(all(r["different"] for r in result["rows"][:2]))
        self.assertEqual(ic.evaluate("margin",b,DAY)["total"],66)

    def test_complete_historical_evidence_three_distinct_hidden_faults_and_recovery(self):
        for case,(key,want,seen,hypothesis) in EXPECTED.items():
            with self.subTest(case=case):
                clean=run(case,"normal")
                self.assertEqual(clean["status"],"pass")
                self.assertTrue(clean["checks"])
                self.assertEqual(clean["differences"],0)
                data=run(case,baseline=clean["baseline"])
                self.assertEqual(data["status"],"breach")
                self.assertEqual(data["visible_totals"],"match")
                self.assertEqual(data["incomplete"],False)
                self.assertEqual(data["differences"],2 if case=="margin" else 1)
                row=observations(data)[key]
                self.assertEqual(row["expected"],want)
                self.assertEqual(row["reported"],seen)
                self.assertEqual(row["causes"],[hypothesis])
                self.assertTrue(row["steps"])
                self.assertTrue(row["review"])
                self.assertFalse(row["automatic"])
                self.assertFalse(run(case,"normal",baseline=data["baseline"])["differences"])
                partial=run(case,"partial")
                self.assertTrue(partial["incomplete"])
                self.assertEqual(partial["status"],"unknown")
                self.assertFalse(partial["differences"])
                self.assertTrue(partial["detail"])
                self.assertTrue(all(not r.get("causes") for r in partial["rows"]))
                self.assertNotEqual(data["baseline"],"")
                self.assertEqual(len(data["baseline"]),64)

    def test_aggregate_and_worker_cannot_expose_account_numbers_names_values_or_any_free_input(self):
        for case,(identifier,expected,actual,_) in EXPECTED.items():
            tables=demo.tables(case,"fault")
            for rows in tables.values():
                for row in rows:
                    row["entity_id"]="sensitive-company"
                    row["private_notes"]="free-text-do-not-record"
            data=ic.evaluate(case,tables,DAY)
            self.assertEqual(data["status"],"breach")
            self.assertNotIn("rows",data)
            for s in ("sensitive-company","free-text-do-not-record",identifier,expected,actual):
                self.assertNotIn(s,json.dumps(data,ensure_ascii=False))
            self.assertNotIn("private_notes",json.dumps(data))

    def test_never_treat_missing_fields_and_duplicate_ids_as_zero_or_as_more_money(self):
        for case,table in (("margin","sales_events"),("treasury","treasury_events"),("credit","risk_curves")):
            with self.subTest(case=case):
                book=demo.tables(case,"normal")
                book[table].append(book[table][0].copy())
                bad=ic.evaluate(case,book,DAY)
                self.assertEqual(bad["status"],"unknown")
                self.assertFalse(bad["differences"])
                self.assertTrue(bad["incomplete"])
                book=demo.tables(case,"normal")
                del book[table]
                self.assertEqual(ic.evaluate(case,book,DAY)["status"],"unknown")
                book=demo.tables(case,"normal")
                book[table][0]["currency"]="USD"
                self.assertEqual(ic.evaluate(case,book,DAY)["status"],"unknown")
                self.assertEqual(ic.evaluate(case,demo.tables(case,"normal"),"2025-11-30")["status"],"unknown")
        with self.assertRaises(ValueError):
            ic.evaluate("user_sql",{},DAY)
        with self.assertRaises(ValueError):
            ic.evaluate("credit",{},"2025-12-14")

    def test_order_does_not_change_results_or_baseline_but_replacing_a_business_object_does(self):
        for case in EXPECTED:
            book=demo.tables(case,"fault")
            result=ic.evaluate(case,book,DAY)
            for rows in book.values():rows.reverse()
            again=ic.evaluate(case,book,DAY,baseline=result["baseline"])
            self.assertEqual(result,again)
            for rows in book.values():
                for row in rows:row["entity_id"]="unexpected-new-entity"
            replaced=ic.evaluate(case,book,DAY,baseline=result["baseline"])
            self.assertEqual(replaced["status"],"unknown")
            self.assertTrue(replaced["incomplete"])
            self.assertNotIn("unexpected-new-entity",json.dumps(replaced))

    def test_ambiguity_is_listed_without_choosing_an_action(self):
        # Two competing reconstructions land in the same reported cent.
        item=ic.explain(Decimal("100.01"),Decimal("100.00"),{
            "posting_date":Decimal("100.006"),"closing_rate":Decimal("100.01"),"basis_360":Decimal("99.50")})
        self.assertEqual(item["causes"],["closing_rate","posting_date"])
        self.assertTrue(item["ambiguous"])
        self.assertFalse(item["automatic"])
        unexplained=ic.explain(Decimal("102.00"),Decimal("100.00"),{"posting_date":Decimal("101.99")})
        self.assertFalse(unexplained["causes"])
        self.assertFalse(unexplained["automatic"])


class CostAttribution(unittest.TestCase):
    def test_returns_rebate_threshold_and_largest_remainder_do_not_change_the_pool(self):
        result=run("margin")
        a,b=(observations(result)[i] for i in ("M-01","M-02"))
        self.assertEqual(a["components"],dict(net_sales="9600.00",goods_cost="5600.00",rebate="0.00",logistics="720.00"))
        self.assertEqual(b["components"]["rebate"],"500.00")
        self.assertEqual(b["expected"],"3780.00")
        self.assertEqual(b["reported"],"3860.00")
        self.assertEqual(sum(Decimal(x["gap"]) for x in (a,b)),0)
        self.assertEqual(b["causes"],["gross_weight"])
        money=Decimal("100.01")
        weights={"c":Decimal(1),"b":Decimal(1),"a":Decimal(1)}
        expected={"a":Decimal("33.34"),"b":Decimal("33.34"),"c":Decimal("33.33")}
        self.assertEqual(ic.allocate(money,weights),expected)
        self.assertEqual(ic.allocate(money,dict(reversed(list(weights.items())))),expected)
        self.assertEqual(sum(expected.values()),money)
        for w in ({"a":Decimal(0)},{"a":Decimal(-1),"b":Decimal(2)}):
            with self.assertRaises(ValueError):ic.allocate(money,w)

    def test_duplicate_reference_wrong_contract_and_return_beyond_delivery_are_reviewed(self):
        for patch in (dict(quantity="101"),dict(sale_ref="absent"),dict(contract_id="M-02"),dict(quantity="-1")):
            b=demo.tables("margin","normal")
            event=next(e for e in b["sales_events"] if e["kind"]=="return")
            event.update(**patch)
            self.assertEqual(ic.evaluate("margin",b,DAY)["status"],"unknown")
        book=demo.tables("margin","normal")
        book["contracts"][0]["rebate_threshold"]="9600"
        data=ic.evaluate("margin",book,DAY,include_rows=True)
        self.assertEqual(observations(data)["M-01"]["components"]["rebate"],"960.00")


class InterestAccrual(unittest.TestCase):
    def test_rate_resets_and_value_dates_split_cashflows_with_period_end_exclusive(self):
        result=run("treasury")
        first=observations(result)["T-01"]
        self.assertEqual(first["components"]["principal_close"],"1825000.00")
        self.assertEqual(first["components"]["interest_close"],"22700.00")
        self.assertEqual(first["components"]["paid"],"5000.00")
        self.assertEqual([x["days"] for x in first["segments"]],[10,5,16])
        self.assertEqual([x["interest"] for x in first["segments"]],["10000.00","2500.00","11200.00"])
        self.assertEqual(sum(d["days"] for d in first["segments"]),31)
        self.assertEqual(observations(result)["T-02"]["expected"],"7480.00")

    def test_one_missing_or_overlapping_quote_or_an_unknown_payment_cannot_be_ignored(self):
        for start in ("2025-12-15","2025-12-17"):
            b=demo.tables("treasury","normal")
            b["rates"][1]["valid_from"]=start
            self.assertEqual(ic.evaluate("treasury",b,DAY)["status"],"unknown")
        for patch in (dict(tranche_id="missing"),dict(value_date="2026-01-01"),dict(kind="other"),
                      dict(amount="99000000"),dict(value_date="2025-11-30")):
            b=demo.tables("treasury","normal")
            b["treasury_events"][0].update(patch)
            self.assertEqual(ic.evaluate("treasury",b,DAY)["status"],"unknown")

    def test_correct_accrual_does_not_hide_unreconciled_ledger(self):
        b=demo.tables("treasury","normal")
        b["interest_report"][0]["interest_close"]="22701.00"
        data=ic.evaluate("treasury",b,DAY,include_rows=True)
        self.assertEqual(data["status"],"breach")
        self.assertEqual(data["visible_totals"],"different")
        self.assertFalse(observations(data)["T-01"]["causes"])


class CreditLosses(unittest.TestCase):
    def test_default_and_lifetime_are_two_distinct_algorithms_and_weights_apply_once(self):
        rows=observations(run("credit"))
        a=rows["F-01"]
        self.assertEqual(a["stage"],2)
        self.assertEqual(a["components"]["year_1"],"1500.00")
        self.assertEqual(a["components"]["year_2"],"1005.00")
        self.assertEqual(a["components"]["without_survival"],"2550.00")
        self.assertEqual(rows["F-02"]["stage"],1)
        self.assertEqual(rows["F-02"]["expected"],"1500.00")
        self.assertEqual(rows["F-03"]["stage"],3)
        self.assertEqual(rows["F-03"]["components"]["present_recoveries"],"60000.00")
        self.assertEqual(rows["F-03"]["expected"],"50000.00")

    def test_missing_correlated_scenario_or_invalid_probability_does_not_change_weights(self):
        for patch in (dict(pd="1.1"),dict(lgd="-0.4"),dict(year="0"),dict(ead="-1"),dict(scenario="X")):
            b=demo.tables("credit","normal")
            b["risk_curves"][0].update(patch)
            data=ic.evaluate("credit",b,DAY)
            self.assertEqual(data["status"],"unknown")
            self.assertFalse(data["differences"])
        b=demo.tables("credit","normal")
        b["scenario_weights"][0]["weight"]="0.80"
        self.assertEqual(ic.evaluate("credit",b,DAY)["status"],"unknown")
        b=demo.tables("credit","normal")
        b["risk_curves"].pop(0)
        self.assertEqual(ic.evaluate("credit",b,DAY)["status"],"unknown")

    def test_stage_on_the_boundary_and_zero_survival_after_certain_default(self):
        b=demo.tables("credit","normal")
        b["facilities"][0]["days_past_due"]="30"
        for row in b["risk_curves"]:
            if row["facility_id"]=="F-01" and row["year"]=="1":
                row["pd"]="1"
        a=observations(ic.evaluate("credit",b,DAY,include_rows=True))["F-01"]
        self.assertEqual(a["stage"],2)
        self.assertEqual(a["components"]["year_2"],"0.00")
        self.assertEqual(a["expected"],"45000.00")
