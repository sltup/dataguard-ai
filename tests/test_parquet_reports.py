import importlib.util
import unittest
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from dataguard.monthly_cohort import summarize_cohort
from dataguard.parquet_reports import artifact_path, write_cohort_parquet


@unittest.skipUnless(importlib.util.find_spec("duckdb"), "install the optional DuckDB dependency")
class CohortParquetTest(unittest.TestCase):
    def test_artifact_agrees_with_aggregate_and_hides_values_of_ambiguous_versions(self):
        import duckdb

        rows = [
            (1, 1, Decimal("9.50"), Decimal("950.00"), "c-1"),
            (1, 0, Decimal("10.13"), None, "c-2"),
            (1, 2, 20, 200, "c-3"),
            (1, 1, 10, None, "c-4"),
            (0, 1, None, 100, "c-5"),
        ]
        with TemporaryDirectory() as place:
            owner_folder = Path(place)
            report = summarize_cohort(rows, detail_writer=lambda details: write_cohort_parquet(owner_folder, details))
            self.assertEqual(report["coverage"]["comparable_pairs"], 1)
            self.assertEqual(report["coverage"]["missing_reports"], 1)
            self.assertEqual(report["signals"][0]["matches"], 1)
            self.assertEqual(report["parquet"]["rows"], 5)
            path = artifact_path(owner_folder, report["parquet"]["digest"])
            self.assertEqual(path.stat().st_size, report["parquet"]["size_bytes"])
            with closing(duckdb.connect(":memory:")) as db:
                details = db.execute("""
                    SELECT client_id, previous_value, current_value, pair_status, scale_factor
                    FROM read_parquet(?) ORDER BY client_id
                """, [str(path)]).fetchall()
            self.assertEqual(details, [
                ("c-1", "9.50", "950.00", "comparable_pairs", Decimal("100.000")),
                ("c-2", "10.13", None, "missing_reports", None),
                ("c-3", "20", None, "ambiguous_pairs", None),
                ("c-4", "10", None, "invalid_metric_pairs", None),
                ("c-5", None, "100", "new_reports", None),
            ])
            duplicate = summarize_cohort(rows, detail_writer=lambda details: write_cohort_parquet(owner_folder, details))
            self.assertEqual(report["parquet"], duplicate["parquet"])
            self.assertEqual(list(owner_folder.glob("*.parquet")), [path])

    def test_empty_export_retains_schema(self):
        import duckdb

        with TemporaryDirectory() as place:
            folder = Path(place)
            metadata = write_cohort_parquet(folder, [])
            self.assertEqual(metadata["rows"], 0)
            with closing(duckdb.connect(":memory:")) as db:
                cursor = db.execute("SELECT * FROM read_parquet(?)", [str(artifact_path(folder, metadata["digest"]))])
                self.assertEqual(cursor.fetchall(), [])
                self.assertEqual(cursor.description[0][0], "client_id")

    def test_artifact_name_must_be_a_digest(self):
        with self.assertRaises(ValueError):
            artifact_path(Path("."), "../private.parquet")

    def test_bulk_write_preserves_client_keys_with_quotes_and_line_breaks(self):
        import duckdb

        with TemporaryDirectory() as place:
            owner_folder = Path(place)
            client = 'ledger,"\r\n '
            rows = [
                (client, 1, 0, "0.00", None, "missing_reports", None),
                ("", 1, 1, "10.00", "1000.00", "comparable_pairs", Decimal("100")),
            ]
            metadata = write_cohort_parquet(owner_folder, rows)
            with closing(duckdb.connect(":memory:")) as db:
                self.assertEqual(db.execute("""
                    SELECT client_id, previous_value, current_value
                    FROM read_parquet(?) ORDER BY client_id
                """, [str(artifact_path(owner_folder, metadata["digest"]))]).fetchall(), [
                    ("", "10.00", "1000.00"), (client, "0.00", None),
                ])
