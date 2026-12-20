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


class DebtPreviewTest(unittest.TestCase):
    def compare(self, before, after):
        header = "snapshot_date;counterparty;invoice_id;debt_type;due_date;open_balance;currency\n"
        with TemporaryDirectory() as folder:
            old, new = (Path(folder) / name for name in ("old.duckdb", "new.duckdb"))
            previous = {"_sandbox_path": str(old), "sheets": import_csv((header + before).encode(), old, "debt")}
            sheets = import_csv((header + after).encode(), new, "debt")
            return compare_files(previous, new, sheets)["sheets"][0]["debt"]

    def test_only_shared_dates_and_obligations_affect_amounts(self):
        row = "2026-11-30;A;01;receivable;2026-11-01;160000.01;RUB\n"
        old = row + row.replace("11-30", "10-31") + row.replace(";A;", ";B;")
        new = (row.replace("160000.01", "120000").replace("11-01", "11-30")
               + row.replace("11-30", "12-31") + row.replace(";A;", ";C;"))
        diff = self.compare(old, new)
        self.assertEqual(diff["added_dates"], ["2026-12-31"])
        self.assertEqual(diff["removed_dates"], ["2026-10-31"])
        self.assertEqual((diff["matched"], diff["added"], diff["removed"]), (1, 1, 1))
        group, = diff["groups"]
        self.assertEqual((group["balance_delta"], group["overdue_delta"]), ("-40000.01", "-160000.01"))
        self.assertEqual(group["due_changes"], 1)
        self.assertEqual(group["examples"][0]["obligation"], "01")
        self.assertEqual(group["examples"][0]["due_after"], "2026-11-30")

    def test_dates_do_not_match_even_if_identifiers_do(self):
        row = "2026-11-30;A;01;receivable;2026-11-01;10;RUB\n"
        diff = self.compare(row, row.replace("11-30", "12-31"))
        self.assertEqual(diff["groups"], [])
        self.assertEqual((diff["matched"], diff["added"], diff["removed"]), (0, 0, 0))

    def test_currency_and_direction_never_offset(self):
        row = "2026-11-30;A;01;receivable;2026-11-30;10;RUB\n"
        old = row + row.replace("RUB", "USD") + row.replace("receivable", "payable")
        new = row.replace("11-30;10", "11-29;10") + row.replace("RUB", "USD").replace(";10;", ";9;")
        groups = {(g["kind"], g["currency"]): g for g in self.compare(old, new)["groups"]}
        self.assertEqual(groups["receivable", "RUB"]["overdue_delta"], "10")
        self.assertEqual(groups["receivable", "USD"]["balance_delta"], "-1")
        self.assertIsNone(groups["payable", "RUB"]["balance_delta"])

    def test_duplicates_and_invalid_rows_withhold_all_amounts(self):
        row = "2026-11-30;A;01;receivable;2026-11-01;10;RUB\n"
        diff = self.compare(row + row, row.replace(";10;", ";-1;"))
        self.assertEqual((diff["excluded_before"], diff["excluded_after"]), (2, 1))
        self.assertFalse(diff.get("groups"))
