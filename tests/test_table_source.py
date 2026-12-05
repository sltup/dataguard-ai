import unittest
from unittest.mock import Mock, patch

from dataguard.table_source import list_tables, profile_table, validate_connection


class ImpalaSourceTest(unittest.TestCase):
    def setUp(self):
        self.profile = validate_connection({
            "label": "Warehouse", "engine": "impala", "host": "impala.example",
            "schema": "bank", "username": "reader",
        })
        self.connection = Mock()
        self.cursor = self.connection.cursor.return_value

    def test_metadata_and_sample_are_bounded_read_queries(self):
        self.cursor.fetchmany.side_effect = [
            [("product_type", "string", ""), ("deposit_balance", "decimal(18,2)", ""),
             ("payload", "array<string>", ""), ("# Partition Information", "", "")],
            [("term deposit", None, None)],
        ]
        with patch("dataguard.table_source.open_source", return_value=self.connection):
            result = profile_table(self.profile, "", "positions", 300)

        queries = [call.args[0] for call in self.cursor.execute.call_args_list]
        self.assertEqual(queries[0], "DESCRIBE `bank`.`positions`")
        self.assertIn("SUBSTR(CAST(`product_type` AS STRING), 1, 513)", queries[1])
        self.assertIn("CAST(NULL AS INT)", queries[1])
        self.assertNotIn("`payload`", queries[1])
        self.assertIsNone(result["columns"][2]["null_count"])
        self.assertTrue(queries[1].endswith("LIMIT 301"))
        self.assertEqual(result["mart"], {
            "name": "bank.positions", "product_id": "term_deposit", "status": "identified",
        })
        self.assertEqual(result["product"]["id"], "deposits")
        self.cursor.close.assert_called_once()
        self.connection.close.assert_called_once()

    def test_list_reads_one_schema_and_impala_handles_its_default_database(self):
        self.cursor.fetchmany.return_value = [("loan_movements",), ("deposit_movements",)]
        with patch("dataguard.table_source.open_source", return_value=self.connection):
            result = list_tables(self.profile, "")
        self.assertEqual(result["tables"], ["loan_movements", "deposit_movements"])
        self.assertEqual(self.profile["database"], "bank")
        self.cursor.execute.assert_called_once_with(
            "SHOW TABLES IN `bank`", configuration={"EXEC_TIME_LIMIT_S": "15", "SCAN_BYTES_LIMIT": str(256 * 1024 ** 2)},
        )
