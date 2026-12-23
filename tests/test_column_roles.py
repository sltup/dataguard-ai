import json
import unittest
from datetime import date
from unittest.mock import Mock, patch

from dataguard.schema_assistant import ask_column_roles
from dataguard.table_source import profile_table


class ColumnRolesTest(unittest.TestCase):
    def profile(self, columns, rows, advisor=None, *, engine="greenplum", limit=20):
        source = Mock()
        source.__enter__ = Mock(return_value=source)
        source.__exit__ = Mock(return_value=False)
        source.schema = "reporting"
        source.columns.return_value = columns
        source.sample.side_effect = lambda table, fields, size, unprofiled: rows[:size]
        source.unprofiled.return_value = set()
        with patch("dataguard.table_source.source_reader", return_value=source):
            kwargs = {"role_advisor": advisor} if advisor is not None else {}
            return profile_table({"engine": engine}, "", "mart41", limit, **kwargs)

    def test_accounting_resolves_units_from_qualified_column_names(self):
        result = self.profile([("Дата операции", "date"), ("Поступления, USD", "numeric"),
                               ("Выплаты (USD)", "numeric")], [(date(2026, 9, 1), 100, 25)], engine="duckdb")
        self.assertEqual(result["product"]["id"], "accounting_cashflow")
        self.assertEqual(result["accounting"]["periods"][0]["currency"], "USD")
        self.assertFalse(result["accounting"]["currency_defaulted"])
        conflicting = self.profile([("Дата операции", "date"), ("Поступления, USD", "numeric"),
                                    ("Выплаты (EUR)", "numeric")], [(date(2026, 9, 1), 100, 25)], engine="duckdb")
        self.assertEqual(conflicting["accounting"]["periods"], [])
        self.assertEqual(conflicting["accounting"]["currency_basis"], "conflicting_headers")

    def test_resolved_bank_profile_does_not_call_advisor(self):
        advisor = Mock(side_effect=AssertionError("Unnecessary agent call"))
        result = self.profile([("deposit_id", "text"), ("Остаток по вкладу, руб.", "numeric"),
                               ("business_date", "date")], [("D1", 10, date(2026, 9, 1))], advisor)
        self.assertEqual(result["product"]["id"], "deposits")
        self.assertEqual(result["role_resolution"]["status"], "not_needed")
        advisor.assert_not_called()

    def test_agent_fills_only_missing_compatible_roles_without_receiving_values(self):
        advisor = Mock(return_value={"c1": "bank:deposit_balance", "c2": "time:reporting"})
        result = self.profile([("deposit_id", "text"), ("balance_x", "numeric"), ("d_x", "date"), ("note", "text")],
                              [("PRIVATE-ID", -2, date(2026, 9, 1), "PRIVATE-NOTE")], advisor)
        self.assertEqual(result["product"]["id"], "deposits")
        self.assertEqual(result["checks"][0]["columns"], ["balance_x"])
        self.assertEqual(result["temporal"]["columns"][0]["role"], "reporting")
        self.assertIsNone(result["temporal"]["suggested_history_column"])
        self.assertNotIn("PRIVATE", json.dumps(advisor.call_args.args))
        self.assertEqual(result["role_resolution"]["status"], "applied")
        advisor.assert_called_once()

    def test_invalid_agent_vote_does_not_change_base_profile(self):
        cols = [("deposit_id", "text"), ("x", "numeric")]
        rows = [("private", 4)]
        for reply in ({"c1": "time:reporting"}, {"c0": "bank:deposit_balance"}, {"c1": ["bank:deposit_balance"]}):
            with self.subTest(reply=reply):
                result = self.profile(cols, rows, Mock(return_value=reply))
                self.assertEqual(result["role_resolution"]["status"], "rejected")
                self.assertEqual(result["product"]["id"], "unknown")
        unavailable = self.profile(cols, rows, Mock(side_effect=TimeoutError()))
        self.assertEqual(unavailable["role_resolution"]["status"], "unavailable")
        self.assertEqual(unavailable["product"]["id"], "unknown")

    def test_ollama_alias_must_resolve_to_local_weights_before_sending_data(self):
        from dataguard.local_model import local_embeddings, local_json
        for info in ({"remote_model":"other"}, {"remote_host":"https://example.org", "model_info":{"x":1}}, {}):
            with patch("dataguard.local_model.HTTPConnection") as connect:
                conn = connect.return_value
                conn.getresponse.return_value.status = 200
                conn.getresponse.return_value.read.return_value = json.dumps(info).encode()
                with self.assertRaises(ValueError):
                    local_json("alias", "private", ["private"], {})
                with self.assertRaises(ValueError):
                    local_embeddings("alias", ["private"])
                self.assertEqual([x.args[1] for x in conn.request.call_args_list], ["/api/show", "/api/show"])
                self.assertNotIn("private", str(conn.request.call_args_list))

    def test_transport_uses_loopback_and_sends_a_closed_json_schema(self):
        context = {"columns": [{"id": "c1", "name": "private amount 2025 запас", "type": "numeric"}]}
        options = {"c1": ["bank:deposit_balance", "unknown"]}
        with patch("dataguard.local_model.HTTPConnection") as connect:
            response = connect.return_value.getresponse.return_value
            response.status = 200
            response.read.side_effect = [b'{"model_info":{"general.architecture":"qwen"}}',
                json.dumps({"message": {"content": '{"c1":"unknown"}'}}).encode()]
            self.assertEqual(ask_column_roles("test-model", context, options), {"c1": "unknown"})
            connect.assert_called_once_with("127.0.0.1", 11434, timeout=6)
            method, path, body, _ = connect.return_value.request.call_args.args
            self.assertEqual((method, path), ("POST", "/api/chat"))
            request = json.loads(json.loads(body)["messages"][1]["content"])
            self.assertEqual(request["columns"][0]["hints"],["amount"])
            self.assertNotIn("private", str(request))
            schema = json.loads(body)["format"]
            self.assertFalse(schema["additionalProperties"])
            self.assertEqual(schema["properties"]["c1"]["enum"], options["c1"])

    def test_agent_requires_accounting_context_and_can_complete_layout(self):
        advisor = Mock(return_value={"c2": "accounting:outflow"})
        result = self.profile([("Дата операции", "date"), ("Поступления", "numeric"), ("x_out", "numeric")],
                              [(date(2026, 9, 1), 100, 10), (date(2026, 9, 2), 20, 1)],
                              advisor, engine="duckdb", limit=1)
        self.assertEqual(result["accounting"]["rows"], 2)
        self.assertEqual(result["accounting"]["periods"][0]["net"], "109")
        self.assertEqual(result["accounting"]["periods"][0]["currency"], "RUB")
        advisor.assert_called_once()

    def test_scaled_money_is_not_offered_as_an_ordinary_ruble_amount(self):
        advisor = Mock(side_effect=AssertionError("Unsupported unit cannot be suggested as money"))
        result = self.profile([("Дата операции", "date"), ("Поступления", "numeric"), ("Выплаты, тыс. руб.", "numeric")],
                              [(date(2026, 9, 1), 100, 10)], advisor, engine="duckdb")
        self.assertNotIn("accounting", result)
        advisor.assert_not_called()
