"""Local Kafka experiment with synthetic partitions and a durable result ledger."""

import argparse
import hashlib
import json
import re
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from .investigations import DEMO_CASES, canonical, demo_incident


TOPIC = "dataguard.pilot.analysis.v1"
MAX_EVENT_BYTES = 8192
FIXTURE_VERSION = "synthetic-portfolio-v1"
BUSINESS_DATE = "2026-11-30"
AS_OF = "2026-12-01T06:00:00Z"
ROWS_PER_PARTITION = 50_000


def build_request(scenario):
    if not isinstance(scenario, str) or scenario not in DEMO_CASES:
        raise ValueError("Выбери один из синтетических сценариев.")
    content = {
        "version": 1, "analysis": "incident-replay-v1", "scenario": scenario,
        "dataset": FIXTURE_VERSION, "business_date": BUSINESS_DATE, "as_of": AS_OF,
    }
    return {**content, "job_id": hashlib.sha256(canonical(content).encode()).hexdigest()}


def encode_request(request):
    return canonical(request).encode()


def decode_request(key, raw):
    if not isinstance(raw, bytes) or not 1 <= len(raw) <= MAX_EVENT_BYTES:
        raise ValueError("message_size")
    try:
        request = json.loads(raw)
        if not isinstance(request, dict):
            raise ValueError
        expected = build_request(request.get("scenario"))
        if encode_request(request) != encode_request(expected) or key != expected["job_id"].encode():
            raise ValueError
    except (ValueError, RecursionError) as error:
        raise ValueError("invalid_request") from error
    return expected


class PilotStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.touch(mode=0o600, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS pilot_results (
                    job_id TEXT PRIMARY KEY, request TEXT NOT NULL, result TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pilot_rejected (
                    topic TEXT NOT NULL, partition_id INTEGER NOT NULL, offset_value INTEGER NOT NULL,
                    reason TEXT NOT NULL, PRIMARY KEY (topic, partition_id, offset_value)
                );
            """)

    def write_once(self, request, evaluate):
        job_id = request["job_id"]
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM pilot_results WHERE job_id = ?", (job_id,)).fetchone():
                return "duplicate"
            result = evaluate(request["scenario"])
            db.execute("INSERT INTO pilot_results VALUES (?, ?, ?)",
                       (job_id, canonical(request), canonical(result)))
        return "written"

    def reject(self, topic, partition, offset, reason):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT OR IGNORE INTO pilot_rejected VALUES (?, ?, ?, ?)", (topic, partition, offset, reason))

    def result(self, job_id):
        with closing(sqlite3.connect(self.path)) as db:
            result = db.execute("SELECT request, result FROM pilot_results WHERE job_id=?", (job_id,)).fetchone()
        return {"request": json.loads(result[0]), "result": json.loads(result[1])} if result else None

    def counts(self):
        with closing(sqlite3.connect(self.path)) as db:
            return {"written": db.execute("SELECT COUNT(*) FROM pilot_results").fetchone()[0],
                    "rejected": db.execute("SELECT COUNT(*) FROM pilot_rejected").fetchone()[0]}


def accept(consumer, store, message, evaluate):
    try:
        request = decode_request(message.key(), message.value())
    except ValueError as error:
        store.reject(message.topic(), message.partition(), message.offset(), str(error))
        receipt = {"status": "rejected", "reason": str(error)}
    else:
        receipt = {"status": store.write_once(request, evaluate), "job_id": request["job_id"]}
    partitions = consumer.commit(message=message, asynchronous=False)
    if any(partition.error for partition in partitions):
        raise RuntimeError("Kafka не подтвердила позицию чтения.")
    return receipt


def partition_file(root, scenario):
    build_request(scenario)
    return root / FIXTURE_VERSION / scenario / ("date=" + BUSINESS_DATE) / "positions.parquet"


def build_fixture(root):
    import duckdb

    partitions = []
    with closing(duckdb.connect()) as db:
        for scenario in DEMO_CASES:
            path = partition_file(root, scenario)
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(uuid4().hex + ".tmp")
            if not path.exists():
                try:
                    literal = "'" + str(temporary).replace("'", "''") + "'"
                    # The last synthetic mortgage row repeats key zero in the defective partition.
                    repeat = ROWS_PER_PARTITION - 1 if scenario == "credit-duplicate" else -1
                    db.execute(f"""
                        COPY (SELECT CASE WHEN i = {repeat} THEN 0 ELSE i END AS contract_key,
                            CAST(100 + (i % 200) AS DECIMAL(12, 2)) AS amount
                            FROM range({ROWS_PER_PARTITION}) AS fixture(i))
                        TO {literal} (FORMAT PARQUET)
                    """)
                    temporary.replace(path)
                finally:
                    temporary.unlink(missing_ok=True)
            partitions.append({"scenario": scenario, "path": str(path), "bytes": path.stat().st_size})
    return {"dataset": FIXTURE_VERSION, "rows_per_partition": ROWS_PER_PARTITION, "partitions": partitions}


def evaluate_fixture(root, scenario):
    import duckdb

    path = partition_file(root, scenario)
    if not path.is_file():
        raise FileNotFoundError("Подготовь синтетические партиции командой fixture.")
    with closing(duckdb.connect()) as db:
        rows, keys, total = db.execute("""
            SELECT COUNT(*), COUNT(DISTINCT contract_key), SUM(amount) FROM read_parquet(?)
        """, [str(path)]).fetchone()
    expected_duplicates = 1 if scenario == "credit-duplicate" else 0
    if rows != ROWS_PER_PARTITION or rows - keys != expected_duplicates:
        raise ValueError("Партиция изменилась и расходится с версией синтетического набора.")
    report = demo_incident(scenario)
    return {
        "finding": report["finding"], "accepted": report["accepted"],
        "partition": {"date": BUSINESS_DATE, "rows": rows, "distinct_contracts": keys,
                      "duplicates": rows - keys, "sum": str(total), "file_bytes": path.stat().st_size},
        "timeline": report["timeline"],
    }


class Broker:
    def __init__(self, address):
        matched = re.fullmatch(r"127\.0\.0\.1:([0-9]{1,5})", address)
        if not matched or not 1 <= int(matched[1]) <= 65535:
            raise ValueError("Пилот подключается к локальному брокеру 127.0.0.1:порт.")
        self.address = address

    def create_topic(self):
        from confluent_kafka import KafkaError, KafkaException
        from confluent_kafka.admin import AdminClient, NewTopic

        admin = AdminClient({"bootstrap.servers": self.address})
        future = admin.create_topics([NewTopic(TOPIC, num_partitions=1, replication_factor=1, config={
            "max.message.bytes": "16384", "retention.ms": "86400000", "segment.bytes": "16777216",
        })], request_timeout=8)[TOPIC]
        try:
            future.result(timeout=10)
        except KafkaException as error:
            if not error.args or error.args[0].code() != KafkaError.TOPIC_ALREADY_EXISTS:
                raise
        return {"topic": TOPIC}

    def submit(self, request):
        from confluent_kafka import Producer

        value = encode_request(request)
        producer = Producer({
            "bootstrap.servers": self.address, "enable.idempotence": True, "acks": "all",
            "message.timeout.ms": 6000, "queue.buffering.max.messages": 10,
        })
        acknowledgements = []
        producer.produce(TOPIC, value, key=request["job_id"].encode(),
                         on_delivery=lambda error, message: acknowledgements.append((error, message)))
        if producer.flush(8) or not acknowledgements or acknowledgements[0][0] is not None:
            raise RuntimeError("Kafka не подтвердила запись задания.")
        message = acknowledgements[0][1]
        return {"status": "submitted", "job_id": request["job_id"], "message_bytes": len(value),
                "partition": message.partition(), "offset": message.offset()}

    def worker(self, store, root, limit, idle_timeout):
        from confluent_kafka import Consumer, KafkaException

        consumer = Consumer({
            "bootstrap.servers": self.address, "group.id": "dataguard.pilot.worker.v1",
            "auto.offset.reset": "earliest", "enable.auto.commit": False, "enable.auto.offset.store": False,
            "allow.auto.create.topics": False, "max.partition.fetch.bytes": 65536,
        })
        try:
            consumer.subscribe([TOPIC])
            deadline = time.monotonic() + idle_timeout
            handled = 0
            while not limit or handled < limit:
                if idle_timeout and time.monotonic() >= deadline:
                    if limit:
                        raise RuntimeError(f"За время ожидания обработано {handled} из {limit} сообщений.")
                    return
                message = consumer.poll(0.5)
                if message is None:
                    continue
                if message.error():
                    raise KafkaException(message.error())
                receipt = accept(consumer, store, message, lambda scenario: evaluate_fixture(root, scenario))
                print(canonical({**receipt, "partition": message.partition(), "offset": message.offset()}), flush=True)
                handled += 1
                deadline = time.monotonic() + idle_timeout
        finally:
            consumer.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bootstrap", default="127.0.0.1:19092")
    parser.add_argument("--state", default=Path("var/kafka-pilot.sqlite3"), type=Path)
    parser.add_argument("--input", default=Path("var/kafka-pilot-input"), type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("fixture")
    commands.add_parser("init")
    commands.add_parser("status")
    submit = commands.add_parser("submit")
    submit.add_argument("scenario", choices=DEMO_CASES)
    work = commands.add_parser("work")
    work.add_argument("--max-messages", type=int, default=0, help="0 processes until interrupted")
    work.add_argument("--idle-timeout", type=int, default=0, help="0 waits until interrupted")
    result = commands.add_parser("result")
    result.add_argument("job_id")
    args = parser.parse_args(argv)
    if args.command == "work" and (args.max_messages < 0 or args.idle_timeout < 0):
        parser.error("Лимиты воркера должны быть неотрицательными.")
    try:
        if args.command == "fixture":
            output = build_fixture(args.input)
        elif args.command == "status":
            output = PilotStore(args.state).counts()
        elif args.command == "result":
            output = PilotStore(args.state).result(args.job_id)
            if output is None:
                print(canonical({"status": "missing", "job_id": args.job_id}))
                return 1
        else:
            broker = Broker(args.bootstrap)
            if args.command == "init":
                output = broker.create_topic()
            elif args.command == "submit":
                output = broker.submit(build_request(args.scenario))
            else:
                broker.worker(PilotStore(args.state), args.input, args.max_messages, args.idle_timeout)
                return 0
        print(json.dumps(output, ensure_ascii=False))
        return 0
    except KeyboardInterrupt:
        return 130
    except ImportError:
        print("Установи зависимости из deploy/requirements.txt и deploy/requirements-kafka.txt.", file=sys.stderr)
    except (ValueError, FileNotFoundError, RuntimeError) as error:
        print(f"Kafka pilot · {error}", file=sys.stderr)
    except Exception as error:
        print(f"Kafka pilot · {type(error).__name__}. Проверь локальный брокер, топик и права на var/.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
