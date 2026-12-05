import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from dataguard.kafka_pilot import (
    Broker, PilotStore, TOPIC, accept, build_fixture, build_request, encode_request,
    evaluate_fixture, partition_file,
)


class KafkaPilotTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "pilot.sqlite3"
        self.store = PilotStore(self.path)
        self.request = build_request("credit-duplicate")
        self.key = self.request["job_id"].encode()
        self.worker = Mock(return_value={"accepted": True, "finding": "duplicate_positions"})

    def record(self, value=None, key=None, offset=0):
        message = Mock()
        message.key.return_value = self.key if key is None else key
        message.value.return_value = encode_request(self.request) if value is None else value
        message.topic.return_value = TOPIC
        message.partition.return_value = 0
        message.offset.return_value = offset
        return message

    def test_delivery_is_acknowledged_only_after_the_result_is_durable(self):
        consumer = Mock()
        consumer.commit.side_effect = [
            RuntimeError("simulated failure after local commit"),
            [Mock(error=None)],
        ]
        message = self.record()
        with self.assertRaises(RuntimeError):
            accept(consumer, self.store, message, self.worker)
        reopened = PilotStore(self.path)
        original = reopened.result(self.request["job_id"])
        self.assertEqual(original["result"]["finding"], "duplicate_positions")
        receipt = accept(consumer, reopened, message, self.worker)
        self.assertEqual(receipt["status"], "duplicate")
        self.assertEqual(reopened.result(self.request["job_id"]), original)
        self.worker.assert_called_once_with("credit-duplicate")
        consumer.commit.assert_called_with(message=message, asynchronous=False)

    def test_rejects_rows_secrets_and_oversize_payloads_without_replay(self):
        consumer = Mock()
        consumer.commit.return_value = [Mock(error=None)]
        for offset, value in enumerate((
            json.dumps({**self.request, "rows": [1], "password": "discard-this-marker"}).encode(),
            b"x" * 8193,
            json.dumps({**self.request, "as_of": "2027-01-02T03:04:05Z"}).encode(),
        )):
            result = accept(consumer, self.store, self.record(value=value, offset=offset), self.worker)
            self.assertEqual(result["status"], "rejected")
        self.worker.assert_not_called()
        self.assertEqual(self.store.counts(), {"written": 0, "rejected": 3})
        self.assertNotIn(b"discard-this-marker", self.path.read_bytes())

    def test_worker_failure_does_not_checkpoint_or_publish_a_partial_result(self):
        consumer = Mock()
        self.worker.side_effect = RuntimeError("injected crash")
        with self.assertRaises(RuntimeError):
            accept(consumer, self.store, self.record(), self.worker)
        consumer.commit.assert_not_called()
        self.assertIsNone(self.store.result(self.request["job_id"]))

    def test_bootstrap_is_limited_to_loopback(self):
        for endpoint in ("broker.example:9092", "127.0.0.1:9092,broker.example:9092", "127.0.0.1:70000"):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                Broker(endpoint)
        self.assertEqual(Broker("127.0.0.1:19092").address, "127.0.0.1:19092")

    def test_worker_reads_only_the_requested_parquet_partition(self):
        root = self.path.parent / "input"
        build_fixture(root)
        paths = list(root.rglob("*.parquet"))
        self.assertEqual(len(paths), 3)
        selected = partition_file(root, "credit-duplicate")
        for path in paths:
            if path != selected:
                path.write_bytes(b"unreadable partition")
        result = evaluate_fixture(root, "credit-duplicate")["partition"]
        self.assertEqual((result["rows"], result["distinct_contracts"], result["duplicates"]), (50000, 49999, 1))

    def test_worker_reports_a_timeout_if_a_requested_batch_is_incomplete(self):
        client = Mock()
        client.Consumer.return_value.poll.return_value = None
        with patch.dict("sys.modules", {"confluent_kafka": client}):
            with patch("dataguard.kafka_pilot.time.monotonic", side_effect=[0, 0, 2]):
                with self.assertRaisesRegex(RuntimeError, "0 из 2"):
                    Broker("127.0.0.1:19092").worker(self.store, self.path.parent, limit=2, idle_timeout=1)
        client.Consumer.return_value.close.assert_called_once()
