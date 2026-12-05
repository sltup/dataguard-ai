import json
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from dataguard.psk import check_mart_psk, read_reference


FIELDS = [("psk_percent", "numeric"), ("psk_category_code", "text"), ("lender_type", "text"),
          ("contract_date", "date"), ("psk_applicable", "boolean")]
PRODUCT = {"id": "loans"}
REFERENCE = """
version = "qa-v1"
kind = "synthetic"

[[rules]]
category = "qa-personal"
lender = "bank"
valid_from = 2026-10-01
valid_until = 2027-01-01
mode = "active"
limit_percent = "30.125"

[[rules]]
category = "qa-personal"
lender = "bank"
valid_from = 2027-01-01
valid_until = 2027-04-01
mode = "suspended"

[[rules]]
category = "qa-personal"
lender = "mfo"
valid_from = 2026-10-01
valid_until = 2027-01-01
mode = "active"
limit_percent = "75.00"
"""


class PskRiskTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.file = Path(temporary.name) / "rules.toml"
        self.file.write_text(REFERENCE)
        settings = patch.dict("os.environ", {"DATAGUARD_PSK_REFERENCE": str(self.file)})
        settings.start()
        self.addCleanup(settings.stop)

    def test_report_uses_effective_date_lender_and_precise_percent_boundary(self):
        rows = [
            (Decimal("30.125"), "qa-personal", "bank", date(2026, 12, 31), True),
            (Decimal("30.1251"), "qa-personal", "bank", date(2026, 12, 31), True),
            (Decimal("99"), "qa-personal", "bank", date(2027, 1, 1), True),
            (Decimal("50"), "qa-personal", "mfo", date(2026, 12, 31), True),
            (Decimal("50"), "unknown", "bank", date(2026, 12, 31), True),
            (Decimal("50"), "qa-personal", "bank", date(2026, 9, 30), True),
            (None, "qa-personal", "bank", date(2026, 12, 31), True),
            (Decimal("50"), "qa-personal", "bank", date(2026, 12, 31), False),
        ]
        report = check_mart_psk(PRODUCT, FIELDS, rows)
        self.assertEqual(report["reference_version"], "qa-v1")
        self.assertEqual(report["reference_kind"], "synthetic")
        self.assertEqual(report["counts"], {
            "within_limit": 2, "above_limit": 1, "suspended": 1, "uncovered": 2,
            "invalid": 1, "not_applicable": 1,
        })
        self.assertNotIn("30.1251", json.dumps(report))
        self.assertIn("30.125", {rule["limit_percent"] for rule in report["rules"]})

    def test_missing_reference_does_not_conclude_compliance(self):
        with patch.dict("os.environ", {"DATAGUARD_PSK_REFERENCE": ""}):
            report = check_mart_psk(PRODUCT, FIELDS, [(20, "qa-personal", "bank", date(2026, 10, 1), True)])
        self.assertEqual(report["status"], "reference_required")
        self.assertNotIn("counts", report)

    def test_scoped_check_requires_all_fields_and_ignores_unrelated_marts(self):
        self.assertIsNone(check_mart_psk({"id": "deposits"}, FIELDS, []))
        report = check_mart_psk(PRODUCT, FIELDS[:-1], [])
        self.assertEqual(report["status"], "missing_columns")
        self.assertEqual(report["missing_columns"], ["psk_applicable"])

    def test_overlapping_versions_rejected(self):
        self.file.write_text(REFERENCE.replace("valid_from = 2027-01-01", "valid_from = 2026-12-01"))
        with self.assertRaises(ValueError):
            read_reference(self.file)
        report = check_mart_psk(PRODUCT, FIELDS, [])
        self.assertEqual(report["status"], "reference_invalid")
