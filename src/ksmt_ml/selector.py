"""Supervised per-contract selection over a fixed portfolio of cvc5 configurations.

This module answers a single deployment-shaped question: given one contract
analysis, which *one* already-validated configuration should be applied to its
single fresh solver? The measured ``workload x candidate`` matrix comes from an
``cvc5-oracle-analysis-v0`` report produced by :mod:`ksmt_ml.oracle`; the cheap
per-workload signal comes from the recorded KSMT profiles via
:mod:`ksmt_ml.selector_features`.

Three baselines are always reported next to any model:

``default``      the empty patch (speedup 1.0 by construction);
``bestFixed``    the single best configuration chosen *only* on development
                 workloads — the strongest baseline without a feature budget;
``oracle``       the per-workload best configuration — an upper bound for any
                 selector.

A model is only useful if it beats ``bestFixed`` on unseen contracts with a
positive paired lower bound. The default evaluation is leave-one-contract-out,
which yields one out-of-sample prediction per contract.
"""

from __future__ import annotations

import argparse
import hashlib
import math
import random
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

from ksmt_ml.evaluator import load_json
from ksmt_ml.selector_features import (
    SELECTOR_FEATURE_SCHEMA_VERSION,
    extract_workload_features,
    feature_keys,
    feature_vector,
)


SELECTOR_ANALYSIS_SCHEMA_VERSION = "cvc5-selector-analysis-v0"
DEFAULT_BACKEND_ROLE = "regular-bv"
DEFAULT_MODELS = (
    "dummy",
    "decision_tree",
    "random_forest",
    "logistic_regression",
    "nearest_neighbor",
)
BOOTSTRAP_RESAMPLES = 2000
DEFAULT_MINIMUM_GAIN = 0.0


class SelectorError(ValueError):
    """The oracle report, feature extraction, or model request is invalid."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def load_matrix(
    oracle_report: Mapping[str, Any],
) -> tuple[list[str], list[str], dict[tuple[str, str], bool], dict[tuple[str, str], float]]:
    """Return workload ids, candidate ids, eligibility and reward matrices."""

    workload_ids = [str(entry["workloadId"]) for entry in oracle_report["workloads"]]
    candidate_ids = [str(entry["candidateId"]) for entry in oracle_report["candidates"]]
    eligibility: dict[tuple[str, str], bool] = {}
    reward: dict[tuple[str, str], float] = {}
    for observation in oracle_report["observations"]:
        key = (str(observation["workloadId"]), str(observation["candidateId"]))
        eligibility[key] = bool(observation["eligible"])
        reward[key] = float(observation["reward"]) if observation["reward"] is not None else math.nan
    missing = [
        (w, c)
        for w in workload_ids
        for c in candidate_ids
        if (w, c) not in eligibility
    ]
    if missing:
        raise SelectorError(f"oracle report matrix is incomplete: {missing[:5]}")
    return workload_ids, candidate_ids, eligibility, reward


def default_candidate_id(oracle_report: Mapping[str, Any]) -> str:
    """Identify the empty-patch default candidate."""

    for entry in oracle_report["candidates"]:
        if not entry["options"]:
            return str(entry["candidateId"])
    raise SelectorError("oracle report does not contain an empty default candidate")


def feasible_candidates(
    workloads: Sequence[str], candidate_ids: Sequence[str],
    eligibility: Mapping[tuple[str, str], bool],
) -> list[str]:
    """Candidates eligible on *every* workload of the given set."""

    return [
        candidate
        for candidate in candidate_ids
        if all(eligibility[(workload, candidate)] for workload in workloads)
    ]


def _best_among(
    workload: str, candidates: Sequence[str],
    eligibility: Mapping[tuple[str, str], bool],
    reward: Mapping[tuple[str, str], float],
) -> str | None:
    eligible = [c for c in candidates if eligibility[(workload, c)]]
    if not eligible:
        return None
    return min(eligible, key=lambda c: (-reward[(workload, c)], c))


def best_fixed(
    workloads: Sequence[str], candidates: Sequence[str],
    eligibility: Mapping[tuple[str, str], bool],
    reward: Mapping[tuple[str, str], float],
) -> str | None:
    """The single candidate with the highest mean reward over ``workloads``."""

    subset = feasible_candidates(workloads, candidates, eligibility)
    if not subset:
        return None
    def mean_reward(candidate: str) -> float:
        return sum(reward[(w, candidate)] for w in workloads) / len(workloads)
    return min(subset, key=lambda c: (-mean_reward(c), c))


def _oracle_reward(
    workload: str, candidates: Sequence[str],
    eligibility: Mapping[tuple[str, str], bool],
    reward: Mapping[tuple[str, str], float],
) -> float:
    winner = _best_among(workload, candidates, eligibility, reward)
    return reward[(workload, winner)] if winner is not None else 0.0


def fit_predict(
    model_name: str, x_train: list[list[float]], y_train: list[str],
    x_test: list[list[float]], *, seed: int = 0,
) -> list[str]:
    """Train one classifier on the development workloads and predict labels."""

    if not x_train:
        raise SelectorError("model training set is empty")
    classes = sorted(set(y_train))
    if model_name == "dummy" or len(classes) == 1:
        majority = max(classes, key=lambda label: (y_train.count(label), label))
        return [majority for _ in x_test]

    from sklearn.neighbors import KNeighborsClassifier
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    from sklearn.tree import DecisionTreeClassifier
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.linear_model import LogisticRegression

    if model_name == "decision_tree":
        model: Any = DecisionTreeClassifier(random_state=seed)
    elif model_name == "random_forest":
        model = RandomForestClassifier(n_estimators=200, random_state=seed)
    elif model_name == "nearest_neighbor":
        model = make_pipeline(StandardScaler(), KNeighborsClassifier(n_neighbors=1))
    elif model_name == "logistic_regression":
        model = make_pipeline(
            StandardScaler(),
            LogisticRegression(max_iter=2000),
        )
    else:
        raise SelectorError(f"unknown selector model: {model_name}")

    model.fit(x_train, y_train)
    return [str(label) for label in model.predict(x_test)]


def _bootstrap_interval(
    differences: Sequence[float], *, seed: int, resamples: int = BOOTSTRAP_RESAMPLES
) -> dict[str, float]:
    if not differences:
        return {"low": 0.0, "high": 0.0, "mean": 0.0}
    rng = random.Random(seed)
    count = len(differences)
    means: list[float] = []
    for _ in range(resamples):
        sample = [differences[rng.randrange(count)] for _ in range(count)]
        means.append(sum(sample) / count)
    means.sort()
    low = means[int(0.025 * len(means))]
    high = means[min(len(means) - 1, int(0.975 * len(means)))]
    return {"low": low, "high": high, "mean": sum(differences) / count}


def _summarize(
    rows: Sequence[Mapping[str, Any]],
    oracle_winner_by_workload: Mapping[str, str | None],
    minimum_gain: float,
    seed: int,
) -> dict[str, Any]:
    """Summarize per-workload predictions that already carry their baseline rewards."""

    def mean(values: Sequence[float]) -> float:
        return sum(values) / len(values) if values else 0.0

    if not rows:
        raise SelectorError("no evaluation rows to summarize")
    selected = [float(r["selectedReward"]) for r in rows]
    best_fixed = [float(r["bestFixedReward"]) for r in rows]
    oracle = [float(r["oracleReward"]) for r in rows]
    default = [float(r["defaultReward"]) for r in rows]
    differences = [s - b for s, b in zip(selected, best_fixed)]
    top1 = sum(
        1
        for r in rows
        if oracle_winner_by_workload.get(r["workloadId"]) == r["predictedCandidateId"]
    )
    positive = sum(1 for d in differences if d > 0.0)
    log_gain = mean(differences)
    return {
        "workloadCount": len(rows),
        "selectedGeometricSpeedup": math.exp(mean(selected)),
        "bestFixedGeometricSpeedup": math.exp(mean(best_fixed)),
        "defaultGeometricSpeedup": math.exp(mean(default)),
        "oracleGeometricSpeedup": math.exp(mean(oracle)),
        "logGainVsBestFixed": log_gain,
        "relativeGainVsBestFixed": math.exp(log_gain),
        "top1Recall": top1 / len(rows),
        "fallbackCount": sum(1 for r in rows if r["usedFallback"]),
        "positiveWorkloadFraction": positive / len(rows),
        "bootstrap95LogGain": _bootstrap_interval(differences, seed=seed),
        "beatsBestFixed": log_gain > minimum_gain,
        "beatsDefault": mean(selected) > 0.0,
        "useful": (log_gain > minimum_gain) and (mean(selected) > 0.0),
    }


def evaluate(
    model_name: str,
    train_ids: Sequence[str],
    eval_ids: Sequence[str],
    candidate_ids: Sequence[str],
    eligibility: Mapping[tuple[str, str], bool],
    reward: Mapping[tuple[str, str], float],
    x_by_workload: Mapping[str, list[float]],
    default_id: str,
    *,
    minimum_gain: float,
    seed: int,
) -> dict[str, Any]:
    """Train on ``train_ids`` and predict one configuration for each ``eval_ids``."""

    subset = feasible_candidates(train_ids, candidate_ids, eligibility)
    if not subset:
        subset = [default_id]
    labels = [_best_among(w, subset, eligibility, reward) for w in train_ids]
    predictions = fit_predict(
        model_name,
        [x_by_workload[w] for w in train_ids],
        [str(label) for label in labels],
        [x_by_workload[w] for w in eval_ids],
        seed=seed,
    )
    best_fixed_id = best_fixed(train_ids, candidate_ids, eligibility, reward) or default_id
    rows = _prediction_rows(
        eval_ids, predictions, best_fixed_id, default_id,
        candidate_ids, eligibility, reward,
    )
    return {"bestFixedCandidateId": best_fixed_id, "predictions": rows}


def _prediction_rows(
    eval_ids: Sequence[str], predictions: Sequence[str], best_fixed_id: str,
    default_id: str, candidate_ids: Sequence[str],
    eligibility: Mapping[tuple[str, str], bool],
    reward: Mapping[tuple[str, str], float],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for workload, predicted in zip(eval_ids, predictions):
        used_fallback = not eligibility[(workload, predicted)]
        chosen = default_id if used_fallback else predicted
        rows.append(
            {
                "workloadId": workload,
                "predictedCandidateId": predicted,
                "effectiveCandidateId": chosen,
                "usedFallback": used_fallback,
                "selectedReward": reward[(workload, chosen)] if not used_fallback else 0.0,
                "defaultReward": reward[(workload, default_id)],
                "bestFixedReward": (
                    reward[(workload, best_fixed_id)]
                    if eligibility[(workload, best_fixed_id)]
                    else 0.0
                ),
                "oracleReward": _oracle_reward(workload, candidate_ids, eligibility, reward),
            }
        )
    return rows


def _oracle_winners(
    workload_ids: Sequence[str], candidate_ids: Sequence[str],
    eligibility: Mapping[tuple[str, str], bool],
    reward: Mapping[tuple[str, str], float],
) -> dict[str, str | None]:
    return {
        workload: _best_among(workload, candidate_ids, eligibility, reward)
        for workload in workload_ids
    }


def evaluate_leave_one_out(
    model_name: str, workload_ids: Sequence[str], candidate_ids: Sequence[str],
    eligibility: Mapping[tuple[str, str], bool],
    reward: Mapping[tuple[str, str], float],
    x_by_workload: Mapping[str, list[float]], default_id: str,
    *, minimum_gain: float, seed: int,
) -> dict[str, Any]:
    """One out-of-sample prediction per contract; a new bestFixed per fold."""

    if len(workload_ids) < 2:
        raise SelectorError("leave-one-out needs at least two workloads")
    all_rows: list[dict[str, Any]] = []
    per_fold: list[dict[str, Any]] = []
    for index, test_workload in enumerate(workload_ids):
        train = [w for w in workload_ids if w != test_workload]
        fold = evaluate(
            model_name, train, [test_workload], candidate_ids, eligibility, reward,
            x_by_workload, default_id, minimum_gain=minimum_gain, seed=seed + index,
        )
        all_rows.extend(fold["predictions"])
        per_fold.append(
            {"testWorkloadId": test_workload, "bestFixedCandidateId": fold["bestFixedCandidateId"]}
        )
    winners = _oracle_winners(workload_ids, candidate_ids, eligibility, reward)
    metrics = _summarize(all_rows, winners, minimum_gain, seed)
    return {
        "evaluation": "leave-one-contract-out",
        "perFold": per_fold,
        "predictions": all_rows,
        "metrics": metrics,
    }


def evaluate_fixed_holdout(
    model_name: str, dev_ids: Sequence[str], holdout_ids: Sequence[str],
    candidate_ids: Sequence[str], eligibility: Mapping[tuple[str, str], bool],
    reward: Mapping[tuple[str, str], float],
    x_by_workload: Mapping[str, list[float]], default_id: str,
    *, minimum_gain: float, seed: int,
) -> dict[str, Any]:
    """Train once on ``dev_ids`` and evaluate once on the sealed ``holdout_ids``."""

    fold = evaluate(
        model_name, dev_ids, holdout_ids, candidate_ids, eligibility, reward,
        x_by_workload, default_id, minimum_gain=minimum_gain, seed=seed,
    )
    winners = _oracle_winners(holdout_ids, candidate_ids, eligibility, reward)
    metrics = _summarize(fold["predictions"], winners, minimum_gain, seed)
    return {
        "evaluation": "fixed-holdout",
        "bestFixedCandidateId": fold["bestFixedCandidateId"],
        "devWorkloadIds": list(dev_ids),
        "holdoutWorkloadIds": list(holdout_ids),
        "predictions": fold["predictions"],
        "metrics": metrics,
    }


def _workload_feature_records(
    captures_dir: Path, backend_role: str, workload_ids: Sequence[str]
) -> dict[str, dict[str, Any]]:
    from ksmt_ml.oracle import discover_workloads

    discovered = {
        record["workloadId"]: record
        for record in discover_workloads(captures_dir, backend_role)
    }
    records: dict[str, dict[str, Any]] = {}
    for workload_id in workload_ids:
        if workload_id not in discovered:
            raise SelectorError(
                f"workload {workload_id} has no discoverable closed profiles"
            )
        paths = [Path(path) for path in discovered[workload_id]["profiles"]]
        records[workload_id] = extract_workload_features(paths)
    return records


def run_selector_analysis(
    *,
    oracle_report_path: Path,
    captures_dir: Path,
    output_path: Path,
    backend_role: str = DEFAULT_BACKEND_ROLE,
    models: Sequence[str] = DEFAULT_MODELS,
    holdout_ids: Sequence[str] | None = None,
    minimum_gain: float = DEFAULT_MINIMUM_GAIN,
    seed: int = 0,
) -> dict[str, Any]:
    """Train every requested selector and evaluate it on unseen contracts."""

    from ksmt_ml.evaluator import write_json

    oracle_report = load_json(oracle_report_path)
    workload_ids, candidate_ids, eligibility, reward = load_matrix(oracle_report)
    default_id = default_candidate_id(oracle_report)

    started = time.perf_counter()
    feature_records = _workload_feature_records(captures_dir, backend_role, workload_ids)
    feature_extraction_nanos = int((time.perf_counter() - started) * 1e9)
    x_by_workload = {
        workload_id: feature_vector(feature_records[workload_id])
        for workload_id in workload_ids
    }

    models_report: dict[str, Any] = {}
    for model_name in models:
        if holdout_ids:
            dev = [w for w in workload_ids if w not in set(holdout_ids)]
            models_report[model_name] = evaluate_fixed_holdout(
                model_name, dev, list(holdout_ids), candidate_ids, eligibility, reward,
                x_by_workload, default_id, minimum_gain=minimum_gain, seed=seed,
            )
        else:
            models_report[model_name] = evaluate_leave_one_out(
                model_name, workload_ids, candidate_ids, eligibility, reward,
                x_by_workload, default_id, minimum_gain=minimum_gain, seed=seed,
            )

    beating = [
        name for name, entry in models_report.items() if entry["metrics"]["useful"]
    ]
    report = {
        "schemaVersion": SELECTOR_ANALYSIS_SCHEMA_VERSION,
        "createdAtEpochMillis": int(time.time() * 1000),
        "oracleReportSha256": _sha256_file(oracle_report_path),
        "parameterSpaceId": oracle_report.get("parameterSpaceId"),
        "backendRole": backend_role,
        "objective": oracle_report.get("objective"),
        "featureSchemaVersion": SELECTOR_FEATURE_SCHEMA_VERSION,
        "featureKeys": feature_keys(),
        "featureExtractionNanos": feature_extraction_nanos,
        "minimumGain": minimum_gain,
        "workloadCount": len(workload_ids),
        "candidateCount": len(candidate_ids),
        "workloads": [
            {"workloadId": workload_id, "features": feature_records[workload_id]}
            for workload_id in workload_ids
        ],
        "models": models_report,
        "gate": {
            "minimumGain": minimum_gain,
            "modelsBeatingBestFixed": beating,
            "anyModelBeatsBestFixed": bool(beating),
            "reason": (
                "at least one selector beats both bestFixed and default on unseen "
                "contracts"
                if beating
                else "no selector beats both bestFixed and default on unseen "
                "contracts; the feature budget is not justified by this corpus"
            ),
        },
    }
    write_json(output_path, report)
    return report


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--oracle-report", type=Path, required=True)
    parser.add_argument("--captures-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--backend-role", default=DEFAULT_BACKEND_ROLE)
    parser.add_argument("--models", default=",".join(DEFAULT_MODELS))
    parser.add_argument("--holdout", default="")
    parser.add_argument("--minimum-gain", type=float, default=DEFAULT_MINIMUM_GAIN)
    parser.add_argument("--seed", type=int, default=0)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _build_parser().parse_args(argv)
    models = [name for name in arguments.models.split(",") if name]
    holdout = [name for name in arguments.holdout.split(",") if name] or None
    report = run_selector_analysis(
        oracle_report_path=arguments.oracle_report,
        captures_dir=arguments.captures_dir,
        output_path=arguments.output,
        backend_role=arguments.backend_role,
        models=models,
        holdout_ids=holdout,
        minimum_gain=arguments.minimum_gain,
        seed=arguments.seed,
    )
    print(f"report : {arguments.output}")
    for name, entry in report["models"].items():
        metrics = entry["metrics"]
        print(
            f"{name:18} selected={metrics['selectedGeometricSpeedup']:.4f}x "
            f"bestFixed={metrics['bestFixedGeometricSpeedup']:.4f}x "
            f"oracle={metrics['oracleGeometricSpeedup']:.4f}x "
            f"top1={metrics['top1Recall']:.2f} "
            f"beatsBestFixed={metrics['beatsBestFixed']} "
            f"beatsDefault={metrics['beatsDefault']} useful={metrics['useful']}"
        )
    print(f"verdict: {report['gate']['reason']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
