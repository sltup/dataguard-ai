import json
import unittest
from datetime import date, datetime

from dataguard.analytics import build_report


class MartRecognitionTest(unittest.TestCase):
    def test_russian_deposit_fields_work_with_an_arbitrary_table_name(self):
        fields = [
            ("Номер договора вклада", "text"), ("Остаток по вкладу", "numeric"),
            ("Начало договора", "text"), ("Дата погашения договора", "text"),
        ]
        report = build_report(fields, [
            ("opaque-account", -120, "15.02.2026", "14.02.2026"),
        ], 100, "x__421")
        self.assertEqual(report["product"]["id"], "deposits")
        self.assertIn("Остаток по вкладу", report["product"]["evidence"])
        checks = {item["id"]: item for item in report["checks"]}
        self.assertEqual(checks["negative_deposit"]["violations"], 1)
        self.assertEqual(checks["contract_dates"]["violations"], 1)
        self.assertNotIn("opaque-account", json.dumps(report))

    def test_controlled_specific_product_values_can_identify_an_opaque_schema(self):
        report = build_report([("K", "text"), ("M", "numeric")], [
            ("Срочный вклад", 1), ("term deposit", 2), ("Срочный вклад", 3)
        ], 100, "Z")
        self.assertEqual(report["product"]["product_id"], "term_deposit")
        self.assertEqual(report["product"]["evidence"], ["K"])

    def test_arbitrary_text_and_names_alone_do_not_enable_product_checks(self):
        for field in ("Пояснение", "a"):
            result = build_report([(field, "text"), ("loan_id", "text")], [
                ("кредит", "opaque-one"), ("вклад", "opaque-two"),
            ], 100, "loan")
            self.assertEqual(result["product"]["id"], "unknown")
            self.assertEqual(result["checks"], [])

    def test_payments_win_over_contextual_bank_account_columns(self):
        fields = [("Номер платежа", "text"), ("Плательщик", "text"), ("Сумма платежа", "numeric"),
                  ("account_id", "text"), ("opening_balance", "numeric")]
        report = build_report(fields, [("P1", "U1", 0, "A1", 100)], 100, "X")
        self.assertEqual(report["product"]["id"], "payments")
        self.assertEqual(report["checks"][0]["columns"], ["Сумма платежа"])

    def test_product_structure_covers_several_banking_families_independent_of_table_name(self):
        examples = (
            ("cards", [("cardToken", "text"), ("authAmount", "numeric")], ("t-1", 100)),
            ("accounts", [("acctNo", "text"), ("Входящий остаток", "numeric")], ("a-1", 100)),
            ("acquiring", [("Реестр эквайринга", "text"), ("Комиссия эквайринга", "numeric")], ("r-1", 10)),
            ("fx", [("Курс обмена", "numeric"), ("baseCcy", "text"), ("quoteCcy", "text")], (90, "USD", "RUB")),
            ("guarantees", [("guarantee_id", "text"), ("expiry_date", "date")], ("x-1", date(2026, 12, 31))),
        )
        for expected, columns, row in examples:
            with self.subTest(family=expected):
                result = build_report(columns, [row], 100, "daily_v001")
                self.assertEqual(result["product"]["id"], expected)

    def test_stock_identifier_shape_distinguishes_a_securities_mart(self):
        report = build_report([("X10", "text"), ("Количество бумаг", "integer")], [
            ("US0378331005", 3), ("RU0009029540", 8),
        ], 100, "S_03")
        self.assertEqual(report["product"]["id"], "investments")
        self.assertEqual(report["product"]["basis"], "values")
        self.assertNotIn("US0378331005", json.dumps(report))
        invalid = build_report([("X10", "text"), ("Количество бумаг", "integer")], [
            ("US0378331006", 3), ("RU0009029541", 8),
        ], 100, "S_03")
        self.assertEqual(invalid["product"]["id"], "unknown")

    def test_conflicting_product_discriminators_require_review(self):
        report = build_report([("product_family", "text"), ("product_type", "text"),
                               ("deposit_balance", "numeric")], [("loans", "term deposit", -10)], 100, "X")
        self.assertEqual(report["product"]["id"], "unknown")
        self.assertEqual(report["product"]["reason"], "conflicting_values")
        self.assertEqual(report["checks"], [])

    def test_separates_reporting_cutoffs_events_load_time_and_validity(self):
        fields = [("ОтчетнаяДата", "text"), ("loadedAt", "timestamp"),
                  ("дата платежа", "date"), ("valid_from", "date"), ("opaque", "text")]
        data = [
            (stamp, datetime(2026, 4, 1, 21), date(2026, 3, 5), date(2026, 1, 1), "01/02/2026")
            for stamp in ("31.01.2026", "28.02.2026", "31.03.2026")
        ]
        temporal = build_report(fields, data, 100, "T")["temporal"]
        roles = {field["column"]: field for field in temporal["columns"]}
        self.assertEqual(roles["ОтчетнаяДата"]["role"], "reporting")
        self.assertEqual(roles["ОтчетнаяДата"]["cadence"], "month_end")
        self.assertEqual(roles["loadedAt"]["role"], "ingestion")
        self.assertEqual(roles["дата платежа"]["role"], "event")
        self.assertEqual(roles["valid_from"]["role"], "valid_from")
        self.assertNotIn("opaque", roles)
        self.assertIsNone(temporal["suggested_history_column"])

    def test_never_selects_one_of_two_reporting_dates_or_uses_load_time(self):
        report = build_report([("business_date", "date"), ("reportDate", "text"), ("loaded_at", "date")],
                              [(date(2026, 8, 2), "2026-07-31", date(2026, 8, 3))], 100, "T")
        self.assertEqual(report["temporal"]["status"], "multiple_cutoffs")
        self.assertIsNone(report["temporal"]["suggested_history_column"])
        report = build_report([("business_date", "date"), ("loaded_at", "date"), ("other", "integer")],
                              [(date(2026, 8, 2), date(2026, 8, 3), 20260101)], 100, "T")
        self.assertEqual(report["temporal"]["suggested_history_column"], "business_date")
        self.assertNotIn("other", {column["column"] for column in report["temporal"]["columns"]})
