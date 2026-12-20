import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from dataguard.excel_source import import_csv
from dataguard.file_preview import compare_files


class SalesPreviewTest(unittest.TestCase):
    def compare(self, before, after):
        header = "month;product_group;revenue;cogs;gross_profit;currency\n"
        with TemporaryDirectory() as folder:
            old, new = (Path(folder) / name for name in ("old.duckdb", "new.duckdb"))
            previous = {"_sandbox_path": str(old), "sheets": import_csv((header + before).encode(), old, "sales")}
            sheets = import_csv((header + after).encode(), new, "sales")
            return compare_files(previous, new, sheets)["sheets"][0]["sales"]

    def test_comparable_margin_excludes_missing_products_and_separates_currencies(self):
        old = ("2026-11;A;100;90;10;RUB\n2026-11;B;300;150;150;RUB\n"
               "2026-11;C;500;0;500;RUB\n2026-11;A;1;1;0;USD\n")
        new = ("2026-11;B;300;180;120;RUB\n2026-11;A;200;170;30;RUB\n"
               "2026-11;D;10;0;10;RUB\n2026-11;A;0;1;-1;USD\n")
        result = self.compare(old, new)
        self.assertEqual((result["matched"], result["added"], result["removed"]), (3, 1, 1))
        periods = {g["currency"]: g for g in result["groups"]}
        rub = periods["RUB"]
        self.assertEqual((rub["revenue_delta"], rub["profit_delta"]), ("100", "-10"))
        self.assertEqual((rub["margin_before"], rub["margin_after"]), ("40", "30"))
        self.assertEqual(rub["drivers"][0], {"name": "B", "change": "-30"})
        self.assertEqual((rub["removed"], rub["added"]), (["C"], ["D"]))
        self.assertIsNone(periods["USD"]["margin_after"])

    def test_bad_profit_suppresses_comparison_but_reports_recovery(self):
        result = self.compare("2026-11;A;100;90;99;RUB\n", "2026-11;A;100;90;10;RUB\n")
        self.assertEqual((result["errors_before"], result["errors_after"]), (1, 0))
        self.assertFalse(result.get("groups"))

    def test_disappearing_month_is_not_a_zero_sales_month(self):
        result = self.compare("2026-11;A;100;90;10;RUB\n", "2026-12;A;100;90;10;RUB\n")
        self.assertEqual(result["matched"], 0)
        self.assertTrue(all(g["profit_delta"] is None for g in result["groups"]))
