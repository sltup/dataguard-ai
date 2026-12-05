"""Paired synthetic risk incidents and point-in-time evaluation."""

from dataclasses import dataclass

import numpy as np


DATASET_VERSION = "portfolio-incidents-v1"
WINDOW = 30
NODES = ("originations", "balances", "collateral", "scoring", "reference", "positions", "portfolio")
FEATURES = ("flow_change", "join_gap", "pd_shift", "risk_weight_shift", "row_surplus", "freshness_lag", "rwa_change")
FAULTS = {
    "collateral": "join_gap",
    "scoring": "pd_shift",
    "reference": "risk_weight_shift",
    "positions": "row_surplus",
    "balances": "freshness_lag",
}
CANDIDATES = tuple(FAULTS)
ROOTS = [NODES.index(node) for node in CANDIDATES]
PORTFOLIO = NODES.index("portfolio")
RWA = FEATURES.index("rwa_change")
FLOW = FEATURES.index("flow_change")
BASE_EDGES = (
    ("originations", "balances"), ("balances", "positions"), ("collateral", "positions"),
    ("scoring", "positions"), ("reference", "positions"), ("positions", "portfolio"),
)


@dataclass(frozen=True)
class Episode:
    pair_id: int
    day: int
    topology: str
    history: np.ndarray
    graph: np.ndarray
    cause: str | None
    secondary_cause: str | None = None


def graph_for(topology):
    edges = BASE_EDGES
    if topology == "held_out":
        edges = tuple(edge for edge in edges if edge[0] not in {"collateral", "reference"})
        edges += (("collateral", "balances"), ("reference", "scoring"))
    graph = np.zeros((len(NODES), len(NODES)), dtype=np.float32)
    for parent, child in edges:
        graph[NODES.index(parent), NODES.index(child)] = 1
    return graph


def pulse(start, width):
    return np.maximum(0, 1 - np.abs(np.arange(WINDOW) - start) / width)


def simulate_pair(generator, pair_id, day, topology, graph):
    source = CANDIDATES[pair_id % len(CANDIDATES)]
    source_node, feature = NODES.index(source), FEATURES.index(FAULTS[source])
    position_node = NODES.index("positions")
    background = generator.normal(0, 0.024, (len(NODES), WINDOW, len(FEATURES))).astype(np.float32)
    background[:, 1:] += 0.45 * background[:, :-1]
    missing = generator.random(background.shape) < 0.055
    missing[PORTFOLIO, :, RWA] = False

    close_start = int(generator.integers(20, 25))
    rwa_shift = float(generator.uniform(0.06, 0.20))
    relative_days = np.arange(WINDOW) - close_start
    trajectory = rwa_shift * np.clip((relative_days + 1) / 4, 0, 1)
    background[PORTFOLIO, :, RWA] += trajectory
    background[position_node, :, RWA] += 0.9 * trajectory

    # Benign pressure can appear on the same instruments as a fault. Timing and noisy
    # propagation carry information, while the paired portfolio RWA trace is identical.
    for distractor in generator.choice(ROOTS, size=3, replace=False):
        distractor_feature = FEATURES.index(FAULTS[NODES[distractor]])
        day_of_spike = close_start + int(generator.integers(-7, 5))
        background[distractor, :, distractor_feature] += generator.uniform(0.03, 0.14) * pulse(day_of_spike, 2.5)

    healthy, incident = background.copy(), background.copy()
    normal_peak = close_start + int(generator.integers(-3, 5))
    fault_peak = close_start + int(generator.integers(-6, 3))
    release_peak = close_start + int(generator.integers(-5, 2))
    coincident_peak = close_start + int(generator.integers(-4, 5))
    for sample, quality_peak, volume_peak in (
        (healthy, normal_peak, release_peak), (incident, fault_peak, coincident_peak),
    ):
        amplitude = generator.uniform(0.04, 0.17)
        sample[0, :, FLOW] += generator.uniform(0.04, 0.18) * pulse(volume_peak, 3.5)
        sample[source_node, :, feature] += amplitude * pulse(quality_peak, 2.5)
        for downstream in np.flatnonzero(graph[source_node]):
            sample[downstream, :, feature] += amplitude * generator.uniform(0.35, 0.85) * pulse(quality_peak + 2, 3)
        sample[missing] = np.nan
    return (
        Episode(pair_id, day, topology, healthy, graph, None),
        Episode(pair_id, day, topology, incident, graph, source),
    )


def build_panels(train_pairs, validation_pairs, test_pairs, seed, *, pair_builder=simulate_pair):
    sizes = {"training": train_pairs, "validation": validation_pairs, "future": test_pairs, "unseen_topology": test_pairs}
    if min(sizes.values()) < len(CANDIDATES):
        raise ValueError(f"Every block requires at least {len(CANDIDATES)} pairs.")
    panels = {}
    pair_start = 0
    # Distinct episode windows preserve the chronological boundary even with nonzero history length.
    for (name, count), child in zip(sizes.items(), np.random.SeedSequence(seed).spawn(len(sizes)), strict=True):
        generator = np.random.default_rng(child)
        topology = "held_out" if name == "unseen_topology" else "known"
        graph = graph_for(topology)
        panels[name] = [
            episode
            for pair_id in range(pair_start, pair_start + count)
            for episode in pair_builder(generator, pair_id, (pair_id + 1) * WINDOW - 1, topology, graph)
        ]
        pair_start += count
    return panels


def model_inputs(episodes):
    values = np.stack([episode.history for episode in episodes])
    observed = np.isfinite(values)
    return np.concatenate((np.where(observed, values, 0), observed), axis=-1), np.stack(
        [episode.graph for episode in episodes],
    )


def fit_normalization(history):
    values, observed = np.split(history, 2, axis=-1)
    axes = (0, 1, 2)
    count = observed.sum(axis=axes).clip(min=1)
    location = (values.sum(axis=axes) / count).astype(np.float32)
    variance = (np.square(values - location) * observed).sum(axis=axes) / count
    scale = np.where(variance > 1e-12, np.sqrt(variance), 1).astype(np.float32)
    return location, scale


def apply_normalization(history, location, scale):
    values, observed = np.split(history, 2, axis=-1)
    return np.concatenate(((values - location) / scale * observed, observed), axis=-1)


def shuffle_history(history, seed, *, pair_ids=None):
    """Keep the current snapshot and shuffle earlier snapshots jointly across nodes and fields."""
    generator = np.random.default_rng(seed)
    shuffled = history.copy()
    orders = {}
    if pair_ids is None:
        pair_ids = range(len(history))
    for index, (episode, pair_id) in enumerate(zip(history, pair_ids, strict=True)):
        if pair_id not in orders:
            orders[pair_id] = generator.permutation(WINDOW - 1)
        shuffled[index, :, :-1] = episode[:, orders[pair_id]]
    return shuffled


def evaluate_predictions(episodes, scores, rankings, threshold):
    incidents = healthy = detected = false_alarms = first = third = 0
    mixed = {"incidents": 0, "detected": 0, "primary_top1_hits": 0, "both_top3_hits": 0}
    for episode, score, ranked in zip(episodes, scores, rankings, strict=True):
        alert = threshold is not None and bool(score >= threshold)
        if episode.cause is None:
            healthy += 1
            false_alarms += alert
        else:
            incidents += 1
            detected += alert
            first += alert and episode.cause in ranked[:1]
            third += alert and episode.cause in ranked[:3]
            if episode.secondary_cause is not None:
                mixed["incidents"] += 1
                mixed["detected"] += alert
                mixed["primary_top1_hits"] += alert and episode.cause in ranked[:1]
                mixed["both_top3_hits"] += alert and all(
                    cause in ranked[:3] for cause in (episode.cause, episode.secondary_cause)
                )
    return {
        "predictions": healthy + incidents, "healthy": healthy, "incidents": incidents,
        "detected": detected, "false_alarms": false_alarms, "top1_hits": first, "top3_hits": third,
        "recall": detected / incidents, "false_alarm_rate": false_alarms / healthy,
        "top1": first / incidents, "top3": third / incidents,
        "mixed": mixed,
    }
