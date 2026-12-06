"""Replay a synthetic deposit partition against an independently supplied control snapshot."""

from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from .reconciliation import reconcile


FIXTURE = Path(__file__).resolve().parents[1] / "configs" / "deposit_delivery_demo.sql"
SCHEMA = "deposit_delivery_demo"
BUSINESS_DATE = date(2026, 11, 30)
DEADLINE = datetime(2026, 12, 1, 6, tzinfo=timezone.utc)
FIELDS = {"key": "deposit_id", "currency": "currency", "amount": "deposit_balance"}


@dataclass(frozen=True)
class Checkpoint:
    phase: str
    label: str
    offset_minutes: int
    source: str
    table: str
    version: str | None


CHECKPOINTS = (
    Checkpoint("on_time", "Штатная поставка", 0, "timely_feed", "timely_mart", "timely-v1"),
    Checkpoint("late", "Срок пропущен", 0, "deposit_feed", "deposit_mart", None),
    Checkpoint("partial", "Частичная поставка", 8, "deposit_feed", "deposit_mart", "late-v1"),
    Checkpoint("recovered", "Полная поставка", 15, "deposit_feed", "deposit_mart", "late-v2"),
)


def stamp(value):
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def replay_deposit_delivery():
    import duckdb

    with TemporaryDirectory(prefix="dataguard-deposit-") as folder:
        path = str(Path(folder) / "deposit.duckdb")
        with closing(duckdb.connect(path, config={"threads": 1})) as db:
            db.execute(FIXTURE.read_text(encoding="utf-8"))
        profile = {"engine": "duckdb", "auth": "LOCAL", "schema": SCHEMA, "_sandbox_path": path}
        reference = (profile, "", "core_snapshot", FIELDS)
        timeline = []
        incident_open = False
        for checkpoint in CHECKPOINTS:
            at = DEADLINE + timedelta(minutes=checkpoint.offset_minutes)
            report = reconcile(reference, (profile, "", checkpoint.table, FIELDS), target=BUSINESS_DATE, as_of=at)
            expected, positions = report["source_rows"]
            balances = next((row for row in report["totals"] if row["currency"] == "RUB"),
                            {"left": "0", "right": "0"})
            status = "none"
            if checkpoint.phase != "on_time":
                if report["status"] == "match":
                    status = "resolved" if incident_open else "none"
                    incident_open = False
                else:
                    status = "open" if incident_open else "opened"
                    incident_open = True
            timeline.append({
                "phase": checkpoint.phase, "label": checkpoint.label, "at": stamp(at), "positions": positions,
                "expected_positions": expected, "value": balances["right"], "expected_value": balances["left"],
                "reconciliation": report["status"], "differences": report["differences"], "incident_status": status,
                "source": f"{SCHEMA}.{checkpoint.source}", "dataset": f"{SCHEMA}.{checkpoint.table}",
                "version": checkpoint.version,
            })
    return {
        "business_date": BUSINESS_DATE.isoformat(), "deadline_at": stamp(DEADLINE),
        "reference": f"{SCHEMA}.core_snapshot", "expected_contracts": timeline[0]["expected_positions"],
        "timeline": timeline,
    }
