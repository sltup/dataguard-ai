"""Rebuild paired 30-day portfolio trajectories with delivery and publication delays."""

from dataclasses import dataclass, replace

import numpy as np

from .portfolio_incidents import (
    CANDIDATES, FAULTS, FEATURES, NODES, PORTFOLIO, RWA, WINDOW, Episode, build_panels, graph_for, pulse,
)
from .portfolio_replay import (
    APPROVED_POLICY, CENT, STALE_POLICY, Exposure, Snapshot, money, publish_positions, synthetic_book,
)


DATASET_VERSION = "portfolio-position-replay-v1"
POSITION_NODE = NODES.index("positions")
BOOK_DAY = 12
PORTFOLIO_DELAY = 1
FAULT_KEYS = {"collateral": "M-006", "positions": "M-005", "balances": "M-004", "scoring": "M-000"}
SOURCE_FIELDS = {cause: (NODES.index(cause), FEATURES.index(feature)) for cause, feature in FAULTS.items()}


@dataclass(frozen=True)
class Fault:
    cause: str
    source_day: int
    positions_day: int


@dataclass(frozen=True)
class BusinessMovement:
    positions_day: int
    issuance: Exposure | None = None
    pd_migration: dict | None = None


@dataclass(frozen=True)
class Trace:
    positions: tuple[Snapshot, ...]
    published: tuple[Snapshot, ...]
    history: np.ndarray


@dataclass(frozen=True)
class HistoryPair:
    healthy: Trace
    incident: Trace
    faults: tuple[Fault, ...]
    matching_metric: str


def delivery_delay(graph, cause):
    source = NODES.index(cause)
    if source == POSITION_NODE:
        return 0
    # Allow one handoff between a source and the positions mart in this fixture.
    return 1 if graph[source, POSITION_NODE] else 2


def evolve_books(generator):
    exposures = synthetic_book(int(generator.integers(1_000_000_000)))
    routine_day = int(generator.integers(11, 20))
    routine = Exposure("M-routine", int(generator.integers(20, 90)) * 100_000, 210, 4000, True)
    books = []
    for day in range(WINDOW):
        exposures = tuple(
            replace(row, ead_cents=row.ead_cents * 2 // 3) if day == 17 and row.key == FAULT_KEYS["balances"]
            else replace(row, ead_cents=max(1_000_000, row.ead_cents + int(generator.integers(-12, 9)) * 10_000))
            if index > 6 and index % 3 == day % 3 else row
            for index, row in enumerate(exposures)
        )
        books.append((*exposures, routine) if day >= routine_day else exposures)
    return books, routine_day, routine


def fault_options(faults, day, books, *, upstream=False):
    options = {}
    for fault in faults:
        if day < (fault.source_day if upstream else fault.positions_day):
            continue
        key = FAULT_KEYS.get(fault.cause)
        if fault.cause == "collateral":
            options["missing_collateral"] = {key}
        elif fault.cause == "positions":
            options["duplicate_exposure"] = key
        elif fault.cause == "reference":
            options["policy"] = STALE_POLICY
        elif fault.cause == "balances":
            stale = next(row for row in books[BOOK_DAY] if row.key == key)
            options["balance_overrides"] = {key: stale.ead_cents}
            options["balance_source_age_days"] = day - BOOK_DAY
        elif fault.cause == "scoring":
            options["pd_overrides"] = {key: books[0][0].pd_bp * 100}
    return options


def matched_business(books, faults, incident, generator):
    close = WINDOW - 1 - PORTFOLIO_DELAY
    primary = faults[0]
    start = min(close, primary.positions_day + int(generator.integers(-1, 3)))
    if primary.cause == "scoring":
        anchor, *counterfactual = books[0][:4]
        increase = anchor.pd_bp * 99 // len(counterfactual)
        migration = {row.key: row.pd_bp + increase for row in counterfactual}
        return [
            publish_positions(book, pd_overrides=migration if day >= start else None)
            for day, book in enumerate(books)
        ], BusinessMovement(start, pd_migration=migration), "expected_loss_12m"
    clean_close = publish_positions(books[close])
    delta = incident[close].rwa - clean_close.rwa
    cents = int(delta / (CENT * APPROVED_POLICY.weight(secured=True)))
    if cents <= 0:
        raise ValueError("The matched issuance requires a positive RWA difference.")
    if generator.random() < 0.5:
        issuance = Exposure("M-close", cents, 200, 4000, True)
        return [
            publish_positions(book, issuances=(issuance,) if day >= start else ())
            for day, book in enumerate(books)
        ], BusinessMovement(start, issuance=issuance), "rwa"
    # An additional draw on an existing contract has the same effect on RWA.
    return [
        publish_positions(book, balance_overrides={book[0].key: book[0].ead_cents + cents} if day >= start else None)
        for day, book in enumerate(books)
    ], BusinessMovement(start), "rwa"


def source_observations(generator, faults, books, business, baseline, routine_day, routine):
    observed = np.full((len(NODES), WINDOW, len(FEATURES)), np.nan, dtype=np.float32)
    amounts = {"collateral": 1 / 32, "scoring": 1.98 / 32, "reference": 0.25, "positions": 1 / 32, "balances": 7 / WINDOW}
    for cause, (node, field) in SOURCE_FIELDS.items():
        # Upstream retries and incomplete batches may clear before reaching the positions mart.
        center = int(generator.integers(17, 29))
        observed[node, :, field] = generator.uniform(0, 0.015, WINDOW)
        observed[node, :, field] += amounts[cause] * generator.uniform(0.65, 1.4) * pulse(center, 2.5)
    field = FEATURES.index("flow_change")
    origin = NODES.index("originations")
    observed[origin, :, field] = 0
    observed[origin, routine_day, field] = float(money(routine.ead_cents) / baseline)
    incident = observed.copy()
    if business.issuance is not None:
        observed[origin, business.positions_day, field] += float(money(business.issuance.ead_cents) / baseline)
    for day, book in enumerate(books):
        opts = fault_options(faults, day, books, upstream=True)
        pd_drift = sum(opts.get("pd_overrides", {}).get(pos.key, pos.pd_bp) - pos.pd_bp for pos in book)
        policy = opts.get("policy", APPROVED_POLICY)
        evidence = {
            "collateral": len(opts.get("missing_collateral", ())) / len(book),
            "scoring": pd_drift / (10_000 * len(book)),
            "reference": float(policy.weight(secured=True) - APPROVED_POLICY.weight(secured=True)),
            "positions": ("duplicate_exposure" in opts) / len(book),
            "balances": opts.get("balance_source_age_days", 0) / WINDOW,
        }
        for cause, (node, field) in SOURCE_FIELDS.items():
            incident[node, day, field] += evidence[cause]
        # A normal score migration is visible at source one day before assembly.
        if business.pd_migration and day >= business.positions_day - 1:
            drift = sum(business.pd_migration.get(pos.key, pos.pd_bp) - pos.pd_bp for pos in book)
            score_node, score_field = SOURCE_FIELDS["scoring"]
            observed[score_node, day, score_field] += drift / (10_000 * len(book))
    return observed, incident


def trace_positions(snapshots, history):
    published = (snapshots[0], *snapshots[:-PORTFOLIO_DELAY])
    initial = snapshots[0]
    base_pd = sum(row["pd_12m"] for row in initial.rows) / len(initial.rows)
    base_ead = sum(row["ead"] for row in initial.rows)
    for day, (positions, portfolio) in enumerate(zip(snapshots, published, strict=True)):
        rows = positions.rows
        row_count = len(rows)
        values = {
            "flow_change": float((sum(row["ead"] for row in rows) - base_ead) / base_ead),
            "join_gap": positions.missing_collateral / row_count,
            "pd_shift": float(sum(row["pd_12m"] for row in rows) / row_count - base_pd),
            "risk_weight_shift": float(
                sum(abs(row["applied_risk_weight"] - row["reference_risk_weight"]) for row in rows) / row_count
            ),
            "row_surplus": (row_count - len({row["exposure_id"] for row in rows})) / row_count,
            "freshness_lag": positions.balance_source_age_days / WINDOW,
            "rwa_change": float((positions.rwa - initial.rwa) / initial.rwa),
        }
        history[POSITION_NODE, day] = [values[feature] for feature in FEATURES]
        history[PORTFOLIO, day, RWA] = float((portfolio.rwa - initial.rwa) / initial.rwa)
    return Trace(tuple(snapshots), published, history)


def build_replay_history(generator, cause, topology, *, secondary=None):
    if cause not in CANDIDATES or secondary is not None and (
        secondary not in CANDIDATES or secondary == cause or cause == "scoring"
    ):
        raise ValueError("Use one supported cause or a distinct second cause after an RWA incident.")
    graph = graph_for(topology)
    start = int(generator.integers(19, 24))
    faults = [Fault(cause, start, start + delivery_delay(graph, cause))]
    if secondary:
        later = start + int(generator.integers(2, 4))
        faults.append(Fault(secondary, later, later + delivery_delay(graph, secondary)))
    books, routine_day, routine = evolve_books(generator)
    incident = [publish_positions(book, **fault_options(faults, day, books)) for day, book in enumerate(books)]
    healthy, movement, matching_metric = matched_business(books, faults, incident, generator)
    observed, faulty = source_observations(generator, faults, books, movement, healthy[0].rwa, routine_day, routine)
    healthy_trace = trace_positions(healthy, observed)
    incident_trace = trace_positions(incident, faulty)
    missing = generator.random(observed.shape) < 0.14
    if generator.random() < 0.35:
        # The published total is still known when audit details arrive late.
        missing[POSITION_NODE, -int(generator.integers(4, 9)):] = True
    missing[PORTFOLIO, :, RWA] = False
    for trace in (healthy_trace, incident_trace):
        trace.history[missing] = np.nan
    return HistoryPair(
        healthy_trace, incident_trace, tuple(faults), matching_metric,
    )


def simulate_replayed_pair(generator, pair_id, day, topology, graph):
    cause = CANDIDATES[pair_id % len(CANDIDATES)]
    secondary = None
    if cause != "scoring" and generator.random() < 0.3:
        secondary = str(generator.choice([item for item in CANDIDATES if item != cause]))
    replay = build_replay_history(generator, cause, topology, secondary=secondary)
    return (
        Episode(pair_id, day, topology, replay.healthy.history, graph, None),
        Episode(pair_id, day, topology, replay.incident.history, graph, cause, secondary),
    )


def replay_panels(train_pairs, validation_pairs, test_pairs, seed):
    return build_panels(train_pairs, validation_pairs, test_pairs, seed, pair_builder=simulate_replayed_pair)


def export_replay_dataset(path, panels):
    arrays = {}
    for block, episodes in panels.items():
        arrays.update({
            f"{block}_history": np.stack([episode.history for episode in episodes]),
            f"{block}_graph": np.stack([episode.graph for episode in episodes]),
            f"{block}_pair_id": np.asarray([episode.pair_id for episode in episodes]),
            f"{block}_day": np.asarray([episode.day for episode in episodes]),
            f"{block}_primary": np.asarray([episode.cause or "" for episode in episodes]),
            f"{block}_secondary": np.asarray([episode.secondary_cause or "" for episode in episodes]),
        })
    np.savez_compressed(path, **arrays)
