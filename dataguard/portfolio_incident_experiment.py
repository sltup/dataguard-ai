"""Train and compare root-cause rankers for synthetic portfolio RWA jumps on CPU."""

import argparse
import hashlib
import json
import platform
from pathlib import Path
from time import perf_counter

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

from .etl_risk_experiment import ALERT_BUDGET, calibrate_threshold
from .portfolio_incidents import (
    CANDIDATES, DATASET_VERSION, FAULTS, FEATURES, NODES, PORTFOLIO, ROOTS, RWA, WINDOW,
    apply_normalization, build_panels, evaluate_predictions, fit_normalization, model_inputs, shuffle_history,
)
from .portfolio_replay_history import (
    DATASET_VERSION as REPLAY_DATASET_VERSION, POSITION_NODE, export_replay_dataset, replay_panels,
)


WIDTH = 24
DILATIONS = (1, 2, 4, 8)
BATCH_SIZE = 64
LEARNING_RATE = 0.003
MIN_TOP1_GAIN = 0.05
DEFAULT_EPOCHS = 24
TRAIN_PAIRS, VALIDATION_PAIRS, TEST_PAIRS = 600, 160, 200


class CausalBlock(nn.Module):
    def __init__(self, width, dilation):
        super().__init__()
        self.conv = nn.Conv1d(width, width, kernel_size=3, dilation=dilation)
        self.padding = dilation * 2

    def forward(self, sequence):
        return sequence + F.gelu(self.conv(F.pad(sequence, (self.padding, 0))))


class PortfolioTCN(nn.Module):
    def __init__(self):
        super().__init__()
        self.project = nn.Conv1d(2 * len(FEATURES), WIDTH, kernel_size=1)
        self.temporal = nn.Sequential(*(CausalBlock(WIDTH, dilation) for dilation in DILATIONS))
        self.combine = nn.Sequential(nn.Linear(6 * WIDTH, WIDTH), nn.LayerNorm(WIDTH), nn.GELU())
        self.incident_head = nn.Linear(2 * WIDTH, 1)
        self.cause_head = nn.Linear(WIDTH, 1)

    def encode(self, history):
        episodes, nodes, days, features = history.shape
        sequence = history.reshape(episodes * nodes, days, features).transpose(1, 2)
        encoded = self.temporal(self.project(sequence))
        return encoded.transpose(1, 2).reshape(episodes, nodes, days, WIDTH)

    def forward(self, history, graph):
        encoded = self.encode(history)
        local = torch.cat((encoded[:, :, -1], encoded.mean(dim=2)), dim=-1)
        parents = graph.transpose(1, 2)
        incoming = parents @ local / parents.sum(dim=-1, keepdim=True).clamp(min=1)
        outgoing = graph @ local / graph.sum(dim=-1, keepdim=True).clamp(min=1)
        evidence = self.combine(torch.cat((local, incoming, outgoing), dim=-1))
        pooled = torch.cat((evidence.mean(dim=1), evidence.amax(dim=1)), dim=-1)
        return self.incident_head(pooled).squeeze(-1), self.cause_head(evidence).squeeze(-1)


def rule_scores(history):
    """Compare recent source evidence before and after the portfolio reaches half its move."""
    earlier = WINDOW - 14
    rwa = history[:, PORTFOLIO, :, RWA]
    half_move = (rwa[:, -1] + np.median(rwa[:, :earlier], axis=1)) / 2
    start = earlier + (rwa[:, earlier:] >= half_move[:, None]).argmax(axis=1)
    before = np.arange(WINDOW)[None, :] < start[:, None]
    recent = np.arange(WINDOW)[None, :] >= earlier
    root_signals = np.stack([
        history[:, node, :, FEATURES.index(FAULTS[cause])]
        for node, cause in zip(ROOTS, CANDIDATES, strict=True)
    ], axis=1)
    before_peak = np.where((recent & before)[:, None], root_signals, 0).max(axis=-1)
    after_peak = np.where((recent & ~before)[:, None], root_signals, 0).max(axis=-1)
    score = before_peak - 0.5 * after_peak
    return score.max(axis=1), score


def boosting_features(history, graphs):
    batch = len(history)
    summary = [part for window in (history[:, :, :-10], history[:, :, -10:])
               for part in (window.mean(axis=2), window.max(axis=2))]
    _, rule_ranks = rule_scores(history)
    return np.concatenate((
        history[:, :, -10:].reshape(batch, -1), *(part.reshape(batch, -1) for part in summary),
        graphs.reshape(batch, -1), rule_ranks,
    ), axis=1)


def reconciliation_scores(history):
    """Rank the fields measured on recent position publications, with upstream support."""
    measurements = history[:, POSITION_NODE, -6:, :len(FEATURES)]
    recent = np.maximum(measurements, 0)
    peak = recent.max(axis=1)
    evidence = {cause: peak[:, FEATURES.index(field)] for cause, field in FAULTS.items()}
    # A missing secured link explains a corresponding fraction of the portfolio weight gap.
    explained = 0.5 * recent[:, :, FEATURES.index("join_gap")]
    evidence["reference"] = np.maximum(recent[:, :, FEATURES.index("risk_weight_shift")] - explained, 0).max(axis=1)
    per_unit = {"collateral": 32, "scoring": 16, "reference": 8, "positions": 32, "balances": 4}
    measured = np.stack([evidence[cause] * per_unit[cause] for cause in CANDIDATES], axis=1)
    _, upstream = rule_scores(history)
    ranks = measured + 0.3 * np.maximum(upstream, 0)
    return ranks.max(axis=1), ranks


def train_tcn(history, graphs, labels, seed, epochs):
    generator = torch.Generator().manual_seed(seed)
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(seed)
        model = PortfolioTCN()
    optimizer = torch.optim.AdamW(model.parameters(), lr=LEARNING_RATE)
    histories, adjacency = torch.from_numpy(history), torch.from_numpy(graphs)
    targets = torch.from_numpy(labels)
    for _ in range(epochs):
        for batch in torch.randperm(len(history), generator=generator).split(BATCH_SIZE):
            incident, causes = model(histories[batch], adjacency[batch])
            target = targets[batch]
            faulty = target > 0
            loss = F.binary_cross_entropy_with_logits(incident, faulty.float())
            if faulty.any():
                loss = loss + F.cross_entropy(causes[faulty][:, ROOTS], target[faulty] - 1)
            optimizer.zero_grad(set_to_none=True)
            loss.backward()
            optimizer.step()
    return model.eval()


@torch.inference_mode()
def predict_tcn(model, history, graphs):
    batches = [
        model(torch.from_numpy(history[start:start + BATCH_SIZE]), torch.from_numpy(graphs[start:start + BATCH_SIZE]))
        for start in range(0, len(history), BATCH_SIZE)
    ]
    return torch.cat([risk.sigmoid() for risk, _ in batches]).numpy(), torch.cat(
        [causes[:, ROOTS] for _, causes in batches],
    ).numpy()


def summarize_model(predict, panels, inputs):
    validation_scores, _ = predict(*inputs["validation"])
    threshold = calibrate_threshold(
        validation_scores, [episode.cause is not None for episode in panels["validation"]], ALERT_BUDGET,
    )
    report = {"threshold": threshold}
    for name in ("validation", "future", "unseen_topology"):
        start = perf_counter()
        scores, node_scores = predict(*inputs[name])
        elapsed = perf_counter() - start
        ranking = np.asarray(CANDIDATES)[np.argsort(-node_scores, kind="stable", axis=1)]
        episodes = panels[name]
        report[name] = evaluate_predictions(episodes, scores, ranking, threshold)
        report[name]["batch_inference_ms_per_episode"] = 1000 * elapsed / len(episodes)
    return report


def release_gate(models):
    gate = {}
    for panel in ("future", "unseen_topology"):
        tcn = models["tcn"][panel]
        baselines = {
            name: result[panel]["top1"] for name, result in models.items()
            if not name.startswith("tcn") and result[panel]["false_alarm_rate"] <= ALERT_BUDGET
        }
        best = max(baselines, key=baselines.get) if baselines else None
        gain = tcn["top1"] - baselines[best] if best else None
        gate[panel] = {
            "passes": tcn["false_alarm_rate"] <= ALERT_BUDGET and gain is not None and gain + 1e-12 >= MIN_TOP1_GAIN,
            "baseline": best, "top1_gain": gain,
        }
    return {"passes": all(result["passes"] for result in gate.values()), "minimum_top1_gain": MIN_TOP1_GAIN, **gate}


def run_experiment(
    *, train_pairs=TRAIN_PAIRS, validation_pairs=VALIDATION_PAIRS, test_pairs=TEST_PAIRS, epochs=DEFAULT_EPOCHS,
    seed=427, weights_folder=None, dataset="traces",
):
    import sklearn
    from sklearn.ensemble import HistGradientBoostingClassifier
    from threadpoolctl import threadpool_limits

    if epochs < 1:
        raise ValueError("At least one training epoch is required.")
    if dataset not in {"traces", "replay"}:
        raise ValueError("Use the traces or replay dataset.")
    builder = replay_panels if dataset == "replay" else build_panels
    panels = builder(train_pairs, validation_pairs, test_pairs, seed)
    dataset_artifact = None
    if dataset == "replay" and weights_folder is not None:
        file = weights_folder / "replay-dataset.npz"
        export_replay_dataset(file, panels)
        dataset_artifact = {"filename": file.name, "sha256": hashlib.sha256(file.read_bytes()).hexdigest()}
    inputs = {name: model_inputs(episodes) for name, episodes in panels.items()}
    location, scale = fit_normalization(inputs["training"][0])
    normalized = {name: (apply_normalization(x, location, scale), g) for name, (x, g) in inputs.items()}
    labels = np.asarray([CANDIDATES.index(ep.cause) + 1 if ep.cause else 0 for ep in panels["training"]])
    models, artifacts = {}, {}
    with threadpool_limits(limits=1):
        models["rules"] = summarize_model(lambda history, graph: rule_scores(history), panels, inputs)
        if dataset == "replay":
            models["reconciliation_rules"] = summarize_model(
                lambda history, graph: reconciliation_scores(history), panels, inputs,
            )
        boosting = HistGradientBoostingClassifier(
            max_iter=65, max_leaf_nodes=15, min_samples_leaf=15, l2_regularization=1, random_state=seed,
        ).fit(boosting_features(*inputs["training"]), labels)

        def predict_boosting(history, graph):
            probabilities = boosting.predict_proba(boosting_features(history, graph))
            return 1 - probabilities[:, 0], probabilities[:, 1:]

        models["boosting"] = summarize_model(predict_boosting, panels, inputs)

        variants = {
            "tcn": normalized,
            "tcn_without_graph": {name: (x, np.zeros_like(g)) for name, (x, g) in normalized.items()},
            "tcn_shuffled": {
                name: (shuffle_history(x, seed + index + 1, pair_ids=[ep.pair_id for ep in panels[name]]), g)
                for index, (name, (x, g)) in enumerate(normalized.items())
            },
        }
        for name, variant in variants.items():
            network = train_tcn(*variant["training"], labels, seed, epochs)
            models[name] = summarize_model(lambda x, g: predict_tcn(network, x, g), panels, variant)
            if weights_folder is not None:
                weights = weights_folder / f"{name}.npz"
                np.savez_compressed(weights, **{key: tensor.numpy() for key, tensor in network.state_dict().items()})
                artifacts[name] = {"filename": weights.name, "sha256": hashlib.sha256(weights.read_bytes()).hexdigest()}
    return {
        "data": "synthetic", "dataset_version": REPLAY_DATASET_VERSION if dataset == "replay" else DATASET_VERSION,
        "seed": seed, "window": WINDOW, "nodes": NODES, "features": FEATURES, "causes": FAULTS,
        "false_alarm_budget": ALERT_BUDGET, "epochs": epochs, "width": WIDTH, "dilations": DILATIONS,
        "tcn_normalization": {"location": location.tolist(), "scale": scale.tolist()},
        "platform": platform.machine(), "numpy": np.__version__, "sklearn": sklearn.__version__, "torch": torch.__version__,
        "blocks": {
            name: {"pairs": len(episodes) // 2, "first_day": episodes[0].day - WINDOW + 1, "last_day": episodes[-1].day,
                   "topology": episodes[0].topology}
            for name, episodes in panels.items()
        },
        "models": models, "release_gate": release_gate(models), "weights": artifacts,
        "dataset_artifact": dataset_artifact,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=427)
    parser.add_argument("--epochs", type=int, default=DEFAULT_EPOCHS)
    parser.add_argument("--train-pairs", type=int, default=TRAIN_PAIRS)
    parser.add_argument("--validation-pairs", type=int, default=VALIDATION_PAIRS)
    parser.add_argument("--test-pairs", type=int, default=TEST_PAIRS)
    parser.add_argument("--dataset", choices=("traces", "replay"), default="traces")
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    if args.output_dir is not None:
        args.output_dir.mkdir(parents=True, exist_ok=True)
    report = run_experiment(
        train_pairs=args.train_pairs, validation_pairs=args.validation_pairs, test_pairs=args.test_pairs,
        seed=args.seed, epochs=args.epochs, weights_folder=args.output_dir, dataset=args.dataset,
    )
    contents = json.dumps(report, indent=2, allow_nan=False)
    if args.output_dir is not None:
        (args.output_dir / "report.json").write_text(contents + "\n", encoding="utf-8")
    print(contents)


if __name__ == "__main__":
    main()
