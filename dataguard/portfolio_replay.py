"""Replay portfolio incidents by rebuilding a synthetic standardized risk mart."""

import argparse
import json
import random
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_EVEN
from pathlib import Path

from .portfolio_risk import PORTFOLIO_FIELDS, summarize_portfolio_risk


CENT = Decimal("0.01")
BASIS_POINTS = Decimal(10_000)
SCENARIOS = ("collateral", "positions", "reference", "balances", "scoring")
EXPORTED_FIELDS = (*PORTFOLIO_FIELDS, "applied_risk_weight", "applied_risk_weight_rule_id")


@dataclass(frozen=True)
class Exposure:
    key: str
    ead_cents: int
    pd_bp: int
    lgd_bp: int
    secured: bool


@dataclass(frozen=True)
class WeightPolicy:
    version: str
    secured_bp: int
    unsecured_bp: int

    def weight(self, secured):
        return Decimal(self.secured_bp if secured else self.unsecured_bp) / BASIS_POINTS


APPROVED_POLICY = WeightPolicy("demo-v2", 5000, 10000)
STALE_POLICY = WeightPolicy("demo-v1", 7500, 10000)


@dataclass(frozen=True)
class Snapshot:
    rows: tuple
    issued_ead: Decimal
    missing_collateral: int
    applied_policy: str
    balance_source_age_days: int

    @property
    def rwa(self):
        return sum(row["rwa"] for row in self.rows)

    @property
    def expected_loss(self):
        return sum(row["expected_loss_12m"] for row in self.rows)


@dataclass(frozen=True)
class Replay:
    prior: Snapshot
    healthy: Snapshot
    incident: Snapshot
    corrected: Snapshot


def money(cents):
    return Decimal(cents).scaleb(-2)


def rounded(amount):
    return amount.quantize(CENT, rounding=ROUND_HALF_EVEN)


def publish_positions(
    exposures, *, issuances=(), missing_collateral=frozenset(), pd_overrides=None, balance_overrides=None,
    duplicate_exposure=None, policy=APPROVED_POLICY, balance_source_age_days=0,
):
    """Assemble delivered positions and preserve the independent weight for the control."""
    pd_overrides = pd_overrides or {}
    balance_overrides = balance_overrides or {}
    delivered = []
    lost_links = 0
    for exposure in (*exposures, *issuances):
        has_match = exposure.secured and exposure.key not in missing_collateral
        lost_links += exposure.secured and not has_match
        ead = money(balance_overrides.get(exposure.key, exposure.ead_cents))
        pd = Decimal(pd_overrides.get(exposure.key, exposure.pd_bp)) / BASIS_POINTS
        lgd = Decimal(exposure.lgd_bp) / BASIS_POINTS
        applied_weight = policy.weight(has_match)
        delivered.append({
            "exposure_id": exposure.key, "currency": "RUB", "risk_approach": "sa", "is_defaulted": False,
            "pd_12m": pd, "lgd": lgd, "ead": ead, "sa_exposure_value": ead,
            "reference_risk_weight": APPROVED_POLICY.weight(exposure.secured), "risk_weight_rule_id": APPROVED_POLICY.version,
            "applied_risk_weight": applied_weight, "applied_risk_weight_rule_id": policy.version,
            "rwa": rounded(ead * applied_weight), "expected_loss_12m": rounded(pd * lgd * ead),
        })
    if duplicate_exposure is not None:
        delivered.append(next(row.copy() for row in delivered if row["exposure_id"] == duplicate_exposure))
    return Snapshot(
        tuple(delivered), sum((money(exposure.ead_cents) for exposure in issuances), Decimal("0.00")),
        lost_links, policy.version, balance_source_age_days,
    )


def synthetic_book(seed):
    generator = random.Random(seed)
    sample_amount = generator.randrange(100, 301) * 100_000
    return tuple(
        Exposure(f"M-{index:03d}", sample_amount, 200, 4000, True) if index < 4 else
        Exposure(f"M-{index:03d}", generator.randrange(70, 441) * 100_000,
                 generator.randrange(50, 350), generator.randrange(250, 600) * 10, index % 4 != 0)
        for index in range(32)
    )


def build_replay(scenario, seed=29):
    if scenario not in SCENARIOS:
        raise ValueError(f"Unknown portfolio scenario: {scenario}.")
    exposures = synthetic_book(seed)
    anchor = exposures[0]
    prior = publish_positions(exposures)
    if scenario == "scoring":
        faulty_pd = anchor.pd_bp * 100
        incident = publish_positions(exposures, pd_overrides={anchor.key: faulty_pd})
        # Three genuine PD migrations reproduce the loss signal with valid PDs.
        genuine_increase = (faulty_pd - anchor.pd_bp) // 3
        healthy = publish_positions(exposures, pd_overrides={
            row.key: row.pd_bp + genuine_increase for row in exposures[1:4]
        })
    else:
        failure = {
            "collateral": {"missing_collateral": {anchor.key}},
            "positions": {"duplicate_exposure": anchor.key},
            "reference": {"policy": STALE_POLICY},
            "balances": {
                "balance_overrides": {anchor.key: anchor.ead_cents * 3 // 2},
                "balance_source_age_days": 7,
            },
        }
        incident = publish_positions(exposures, **failure[scenario])
        incremental_ead = int((incident.rwa - prior.rwa) / (CENT * APPROVED_POLICY.weight(secured=True)))
        healthy = publish_positions(exposures, issuances=(Exposure("M-new", incremental_ead, 200, 4000, True),))
    return Replay(prior, healthy, incident, publish_positions(exposures))


def by_position(snapshot):
    positions = defaultdict(list)
    for row in snapshot.rows:
        positions[row["exposure_id"]].append(row)
    return positions


def rwa_bridge(before, after):
    """Reconcile the published RWA delta in the replay's single currency."""
    earlier, later = by_position(before), by_position(after)
    amounts = dict.fromkeys((
        "new_positions", "removed_positions", "duplicate_keys", "exposure_balance", "risk_weights", "rounding",
    ), Decimal("0.00"))
    for key in earlier.keys() | later.keys():
        old, new = earlier.get(key, ()), later.get(key, ())
        if len(old) > 1 or len(new) > 1:
            amounts["duplicate_keys"] += sum(row["rwa"] for row in new) - sum(row["rwa"] for row in old)
        elif not old:
            amounts["new_positions"] += new[0]["rwa"]
        elif not new:
            amounts["removed_positions"] -= old[0]["rwa"]
        else:
            past, current = old[0], new[0]
            old_weight = past["applied_risk_weight"]
            old_base, new_base = past["sa_exposure_value"], current["sa_exposure_value"]
            exposure_delta = rounded((new_base - old_base) * old_weight)
            weight_delta = rounded(new_base * (current["applied_risk_weight"] - old_weight))
            amounts["exposure_balance"] += exposure_delta
            amounts["risk_weights"] += weight_delta
            amounts["rounding"] += current["rwa"] - past["rwa"] - exposure_delta - weight_delta
    return amounts


def available_at(business_date, delay):
    return datetime.combine(business_date + timedelta(days=delay), time(6), tzinfo=timezone.utc)


def dated_snapshots(replay, target):
    previous_day = target - timedelta(days=1)
    first_release = available_at(target, 1)
    correction = available_at(target, 2)
    return (
        ("prior", replay.prior, previous_day, available_at(previous_day, 1), None),
        ("healthy", replay.healthy, target, first_release, None),
        ("incident", replay.incident, target, first_release, correction),
        ("corrected", replay.corrected, target, correction, None),
    )


def replay_report(seed, target):
    cases = []
    for scenario in SCENARIOS:
        replay = build_replay(scenario, seed)
        snapshots = {}
        for label, snapshot, day, recorded, superseded in dated_snapshots(replay, target):
            audit = summarize_portfolio_risk(snapshot.rows)
            snapshots[label] = {
                "date": day.isoformat(), "recorded_at": recorded.isoformat(),
                "superseded_at": superseded.isoformat() if superseded else None,
                "rwa": str(snapshot.rwa), "rwa_change": str(snapshot.rwa - replay.prior.rwa),
                "rwa_bridge": {key: str(value) for key, value in rwa_bridge(replay.prior, snapshot).items()},
                "expected_loss_12m": str(snapshot.expected_loss), "issued_ead": str(snapshot.issued_ead),
                "missing_collateral": snapshot.missing_collateral, "applied_policy": snapshot.applied_policy,
                "balance_source_age_days": snapshot.balance_source_age_days, "audit": audit,
            }
        cases.append({
            "cause": scenario, "matching_metric": "expected_loss_12m" if scenario == "scoring" else "rwa",
            **snapshots,
        })
    return {"dataset": "synthetic-portfolio-replay-v1", "seed": seed, "date": target.isoformat(), "scenarios": cases}


def sql_literal(value):
    if value is None:
        return "NULL::timestamptz"
    if isinstance(value, datetime):
        return f"TIMESTAMPTZ '{value.isoformat()}'"
    if isinstance(value, date):
        return f"DATE '{value.isoformat()}'"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, Decimal):
        return f"{value:f}::numeric"
    return "'" + value.replace("'", "''") + "'::text"


def replay_postgres_sql(seed, target):
    schema = "dataguard_replay_demo"
    columns = ('product_type', '"date"', "valid_from", "valid_to", "recorded_at", "superseded_at", *EXPORTED_FIELDS)
    statements = ["BEGIN;", f"CREATE SCHEMA IF NOT EXISTS {schema};"]
    for scenario in SCENARIOS:
        observed, healthy = [], []
        for label, snapshot, day, recorded, superseded in dated_snapshots(build_replay(scenario, seed), target):
            output = healthy if label == "healthy" else observed
            for row in snapshot.rows:
                values = "mortgage", day, day, day + timedelta(days=1), recorded, superseded
                values += tuple(row[field] for field in EXPORTED_FIELDS)
                output.append("(" + ", ".join(map(sql_literal, values)) + ")")
        for relation, output in ((scenario, observed), (f"{scenario}_healthy", healthy)):
            body = ",\n    ".join(output)
            statements.append(
                f"CREATE OR REPLACE VIEW {schema}.{relation} AS\n"
                f"SELECT * FROM (VALUES\n    {body}\n) AS position_rows ({', '.join(columns)});"
            )
    return "\n\n".join((*statements, "COMMIT;")) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=29)
    parser.add_argument("--date", type=date.fromisoformat, default=date(2026, 11, 30))
    parser.add_argument("--postgres-file", type=Path)
    args = parser.parse_args()
    report = replay_report(args.seed, args.date)
    if args.postgres_file:
        args.postgres_file.write_text(replay_postgres_sql(args.seed, args.date), encoding="utf-8")
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
