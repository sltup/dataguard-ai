"""Independent branch, boundary and ambiguity checks for public evidence contracts."""
import json
import unittest

from dataguard import basel_edition, basel_examples as samples, basel_quality as dq
from dataguard import basel_restrictions as controls, regulatory_monitor as monitor


class ControlTests(unittest.TestCase):
    def result(self, name, **updates):
        source = controls if name in controls.REGISTRY else dq
        card = source.catalogue()[source.PREFIX + name]
        row = dict(samples.sample(card), **updates)
        return source.evaluate(card, [row], row["date"])

    def test_examples_are_complete_dated_and_reject_missing_scope(self):
        for key, card in controls.catalogue().items():
            with self.subTest(key=key):
                row = samples.sample(card)
                self.assertEqual(list(row), card["fields"])
                spec = monitor.plan(key, row["date"])
                self.assertTrue(monitor.current(spec))
                if row["date"].startswith("2027"):
                    self.assertEqual(spec["method"]["source"]["url"], basel_edition.locator(card["clause"]))
                normal = self.result(card["code"])
                self.assertEqual(normal["status"], "pass")
                changed = controls.evaluate(card, [samples.changed(card, row)], row["date"])
                self.assertEqual(changed["status"], "breach")
                self.assertEqual(changed["signals"], ["basel_advisory"])
                self.assertEqual(changed["baseline"], normal["baseline"])
                self.assertEqual(controls.evaluate(card, [row, row], row["date"])["status"], "unknown")
                self.assertEqual(self.result(card["code"], applicable=0)["status"], "unknown")
                self.assertEqual(self.result(card["code"], complete=0)["status"], "unknown")
                self.assertEqual(self.result(card["code"], policy_id=None)["status"], "unknown")

    def test_output_floor_method_by_risk_and_indirect_paths(self):
        for risk, nominated, applied, status in (
            ("credit","A-IRB","SA","pass"), ("credit","F-IRB","IRB","breach"),
            ("securitisation","SEC-IRBA","SEC-ERBA","breach"),
            ("securitisation","SEC-IAA","SEC-SA","pass"),
            ("ccr","IMM","SA-CCR","pass"), ("ccr","VAR","COMPREHENSIVE","pass"),
            ("ccr","IMM","VAR","breach"), ("ccr","IMM","CEM","unknown"),
            ("market","IMA","SA","pass"), ("market","IMA","SSA","breach"),
            ("funds","MBA","LTA","breach"), ("cva","BA-CVA","BA-CVA","pass"),
            ("operational","SMA","SMA","pass"), ("invalid","SA","SA","unknown")):
            with self.subTest(risk=risk, applied=applied):
                self.assertEqual(self.result("floor_method",risk_type=risk,nominated=nominated,
                                             applied=applied)["status"], status)
        for tag in ("credit.IRB","credit.A-IRB","credit.F-IRB","securitisation.SEC-IRBA",
                    "securitisation.SEC-IAA","market.IMA","ccr.IMM","ccr.VAR"):
            self.assertEqual(self.result("floor_paths",method_path=json.dumps(["market.SA",tag]))["status"],"breach")
        self.assertEqual(self.result("floor_paths",method_path='["funds.MBA"]')["status"], "breach")
        for bad in ("[]","untrusted",'["new.engine"]','["market.UNKNOWN"]'):
            self.assertEqual(self.result("floor_paths",method_path=bad)["status"], "unknown")

    def test_event_eligibility_annual_netting_discretion_and_recovery(self):
        for total, threshold, bi, expected in (
                (19999,0,1,"breach"), (20000,0,1,"pass"), (20001,0,1,"pass"),
                (99999,1,1_000_000_001,"breach"), (100000,1,1_000_000_001,"pass"),
                (100000,1,1_000_000_000,"unknown")):
            self.assertEqual(self.result("lc_threshold",losses_eur=json.dumps([total,3000]+[0]*8),
                                         threshold_100k=threshold,bi_eur=bi)["status"],expected)
        self.assertEqual(self.result("lc_threshold",window_first_year=2015)["status"],"unknown")
        self.assertEqual(self.result("lc_threshold",losses_eur="[20000]")["status"],"unknown")
        self.assertEqual(self.result("lc_threshold",date="2026-03-31")["status"],"unknown")
        self.assertEqual(self.result("lc_threshold",losses_eur=json.dumps([0]*10),
                                     eligible_before_exclusions=0)["status"],"pass")
        self.assertEqual(self.result("received_recovery",receivables=2000,tax_effect=50)["status"],"pass")
        self.assertEqual(self.result("received_recovery",insurance_paid=-5)["status"],"unknown")
        self.assertEqual(self.result("loss_class",event_type="market",in_credit_rwa=0)["status"],"breach")
        self.assertEqual(self.result("loss_class",event_type="other",in_credit_rwa=1)["status"],"unknown")
        self.assertEqual(self.result("loss_class",event_type="credit",in_credit_rwa=0,
                                     operational_event=1)["status"],"pass")

    def test_supervisor_decision_calendar_and_retention_exemption(self):
        self.assertEqual(self.result("loss_exclusion",retention_until="2027-01-02")["status"],"breach")
        self.assertEqual(self.result("loss_exclusion",retention_until="2027-01-02",divested=1)["status"],"pass")
        self.assertEqual(self.result("loss_exclusion",divested=1,authorised=0)["status"],"breach")
        self.assertEqual(self.result("loss_exclusion",benchmark_reform=1)["status"],"breach")
        self.assertEqual(self.result("loss_exclusion",materiality_met=None)["status"],"unknown")
        self.assertEqual(self.result("loss_exclusion",authorised_on="2027-01-02")["status"],"breach")
        self.assertEqual(self.result("loss_record",occurrence_known=0,occurred_on=None)["status"],"pass")
        self.assertEqual(self.result("year_allocation",accounting_years="[2025,2025]")["status"],"unknown")
        self.assertEqual(self.result("year_allocation",accounting_years="[2024,2026]")["status"],"pass")
        self.assertEqual(self.result("recognition_date",provision_on="2025-12-10")["status"],"breach")
        self.assertEqual(self.result("recognition_date",legal_case=0,provision_on=None)["status"],"pass")

    def test_reporting_scope_threshold_ranking_and_haircuts(self):
        for before, after, exempt, rank, status in (
                (100,70,0,21,"breach"), (99,70,0,21,"pass"), (95,100,0,21,"breach"),
                (20,15,0,20,"breach"), (100,70,1,0,"breach"), (99,70,1,0,"pass"),
                (120,100,0,0,"unknown")):
            self.assertEqual(self.result("lex_report",before_crm=before,after_crm=after,exempt=exempt,
                                         rank_in_scope=rank,after_reported=0)["status"],status)
        for a,b,expected in [(25,15,"pass"),(26,15,"breach"),(12,14,"breach"),(40,0,"pass"),(41,0,"breach")]:
            self.assertEqual(self.result("hqla_caps",admitted_l2a=a,admitted_l2b=b)["status"],expected)
        self.assertEqual(self.result("hqla_caps",after_unwind_30d=0)["status"],"unknown")
        self.assertEqual(self.result("hqla_caps",national_l2b=0)["status"],"breach")

    def test_loss_provisions_settlement_and_asset_repair_paths(self):
        test = self.result
        self.assertEqual(test("provision_delta",settled_amount=1000000,increment_at_settlement=0)["status"],"pass")
        self.assertEqual(test("provision_delta",settled_amount=950000,increment_at_settlement=-50000)["status"],"unknown")
        self.assertEqual(test("provision_delta",single_settlement=0)["status"],"unknown")
        self.assertEqual(test("provision_delta",settled_on="2027-01-02")["status"],"unknown")
        self.assertEqual(test("provision_delta",loss_at_provision=0,increment_at_settlement=1200000)["status"],"breach")
        for mode,after,cost,total,status in (("none",80,0,25,"pass"),("full",80,40,45,"pass"),
                    ("partial",80,40,65,"pass"),("partial",80,40,45,"breach"),("partial",100,40,45,"unknown"),
                    ("none",80,30,55,"unknown"),("unknown",80,40,45,"unknown")):
            result=test("asset_damage",treatment=mode,book_after=after,repair_or_replace=cost,asset_loss=total)
            self.assertEqual(result["status"],status,mode)
        self.assertEqual(test("gross_breakdown",impacts_disjoint=0)["status"],"unknown")
        self.assertEqual(test("gross_breakdown",inclusion_reviewed=0)["status"],"unknown")
        self.assertEqual(test("refund_timing",timing_loss=0)["status"],"breach")
        self.assertEqual(test("refund_timing",refund_period_end="2025-09-30",accounts_distorted=0,
                              timing_loss=0)["status"],"pass")
        self.assertEqual(test("refund_timing",refund_period_end="2025-09-30")["status"],"unknown")

    def test_loss_windows_and_distinct_applicability(self):
        test=self.result
        full=json.dumps([str(y) for y in range(2017,2027)])
        self.assertEqual(test("loss_history",exception_confirmed=0)["status"],"unknown")
        self.assertEqual(test("loss_history",available_years=full,used_years=full,
                              initial_transition=0,exception_confirmed=0)["status"],"pass")
        self.assertEqual(test("loss_history",available_years=full)["status"],"breach")
        self.assertEqual(test("loss_history",available_years='["2023","2024","2025","2026"]')["status"],"unknown")
        self.assertEqual(test("loss_history",used_years='["2027"]')["status"],"unknown")
        self.assertEqual(test("loss_disclosure_window",bi_eur=1000000000)["status"],"unknown")
        self.assertEqual(test("loss_disclosure_window",bi_eur=1000000000,internal_losses_used=1)["status"],"pass")
        self.assertEqual(test("loss_disclosure_window",complete_bi_years='["2024","2024","2026"]')["status"],"breach")
        self.assertEqual(test("loss_disclosure_window",net_recoveries=0)["status"],"breach")
        self.assertEqual(test("exclusion_update",permission_verified=0)["status"],"unknown")
        self.assertEqual(test("exclusion_update",reported_on="2026-03-31")["status"],"breach")

    def test_loss_record_checks_and_matching_dates(self):
        test=self.result
        self.assertEqual(test("absolute_first",annual_absolute="[15,25,5]")["status"],"breach")
        self.assertEqual(test("absolute_first",annual_absolute="[25,15]")["status"],"unknown")
        self.assertEqual(test("event_mapping",approved_type="unconfirmed")["status"],"unknown")
        self.assertEqual(test("event_mapping",requested=0)["status"],"unknown")
        self.assertEqual(test("event_mapping",documented=0)["status"],"breach")
        self.assertEqual(test("prior_validation",validated_on="2025-01-02")["status"],"unknown")
        self.assertEqual(test("prior_validation",first_use="2029-01-01")["status"],"unknown")
        self.assertEqual(test("independent_loss_review",review_unit="OPS")["status"],"breach")
        self.assertEqual(test("foreign_loss_rate",applied_rate="0.9100000001")["status"],"breach")
        self.assertEqual(test("foreign_loss_rate",report_ccy="USD")["status"],"unknown")
        self.assertEqual(test("common_trigger",impact_ids='["A","A","B"]')["status"],"unknown")
        self.assertEqual(test("common_trigger",impact_ids='["A","B"]')["status"],"unknown")

    def test_data_quality_cannot_be_proved_by_an_unchanged_control_total(self):
        self.assertEqual(self.result("line_reconciliation",reported_values="[99,201]")["status"],"breach")
        self.assertEqual(self.result("line_reconciliation",reported_values="[99.99,200.01]")["status"],"pass")
        self.assertEqual(self.result("line_reconciliation",matched_ids='["x","x"]')["status"],"unknown")
        self.assertEqual(self.result("line_reconciliation",reported_values="[300]")["status"],"unknown")
        self.assertEqual(self.result("exceptions",explained_ids="[]")["status"],"breach")
        self.assertEqual(self.result("exceptions",omitted_ids='["material"]',
                                     explained_ids='["material"]')["status"],"breach")
        self.assertEqual(self.result("judgment",material_impact=1)["status"],"breach")
