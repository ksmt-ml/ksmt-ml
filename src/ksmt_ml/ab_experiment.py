"""Self-contained A/B experiment: default cvc5 vs single-parameter flips.

The question: given one contract, should we keep the default cvc5 configuration
or apply a configuration that differs from it by a *single* parameter, and can a
model decide this from a cheap profile of the workload?

This module runs the whole path by itself:

1. discover every usable workload in a captures directory;
2. drop a workload whose *default* replay is not correct (so the comparison is
   well defined);
3. build a portfolio of ``default`` plus the requested single-parameter flips;
4. measure the ``workload x candidate`` replay matrix (reuse-safe);
5. project each workload into the ``cvc5-selector-features-v0`` vector;
6. train selectors and evaluate them leave-one-contract-out against
   ``default`` / ``bestFixed`` / ``oracle``;
7. write a JSON report and a human-readable Markdown summary.

Everything is written below ``--work-dir`` and ``--output``; nothing is
committed. The evaluator (real cvc5 replay) is the same one used by
:mod:`ksmt_ml.oracle`, so the correctness gate and scoring are identical.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import subprocess
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

from ksmt_ml.evaluator import (
    DEFAULT_TIMEOUT_PENALTY,
    EvaluatorError,
    build_baseline_manifest,
    describe_workload,
    load_json,
    normalize_candidate,
    run_profile_replay_matrix,
    score_reports,
    sha256_file,
    sha256_json,
    write_json,
)
from ksmt_ml.oracle import discover_workloads
from ksmt_ml.selector import fit_predict
from ksmt_ml.selector_features import (
    SELECTOR_FEATURE_SCHEMA_VERSION,
    extract_workload_features,
    feature_keys,
    feature_vector,
)


AB_SCHEMA_VERSION = "cvc5-ab-experiment-v0"
DEFAULT_BACKEND_ROLE = "regular-bv"
DEFAULT_MODELS = ("decision_tree", "random_forest", "logistic_regression", "nearest_neighbor")


def _log(message: str) -> None:
    print(f"[ab] {message}", flush=True)


def _candidate_library(
    default_candidate_path: Path,
    candidates_dir: Path,
    parameter_space: Mapping[str, Any],
    *,
    single_parameter_only: bool,
    max_candidates: int | None,
) -> list[dict[str, Any]]:
    """Load the default candidate plus every candidate document in a directory."""

    default_document = load_json(default_candidate_path)
    normalize_candidate(default_document, parameter_space)
    documents: list[dict[str, Any]] = [default_document]
    seen = {default_document["candidateId"]}
    for path in sorted(candidates_dir.glob("*.json")):
        if not path.is_file():
            continue
        document = load_json(path)
        if single_parameter_only and len(document.get("options", {})) != 1:
            continue
        normalize_candidate(document, parameter_space)
        if document["candidateId"] in seen:
            continue
        seen.add(document["candidateId"])
        documents.append(document)
    if max_candidates is not None:
        documents = documents[: max_candidates + 1]
    return documents


def _default_candidate_id(documents: Sequence[Mapping[str, Any]]) -> str:
    for document in documents:
        if not document["options"]:
            return str(document["candidateId"])
    raise EvaluatorError("candidate library has no empty default candidate")


def capture_contracts(
    *,
    contracts_tsv: Path,
    captures_dir: Path,
    tsa_cli_jar: Path,
    solver_timeout_seconds: int = 5,
    iteration_limit: int = 6,
    max_recursion_depth: int = 5,
    java: str = "java",
) -> None:
    """Optionally capture new BoC contracts before measurement.

    Each non-comment TSV line is: ``id<TAB>contract.boc<TAB>timeout_seconds`` with
    an optional fourth ``data_hex`` column. A directory that already contains
    profiles is skipped, so the capture step is resume-safe.
    """

    if not contracts_tsv.is_file():
        raise EvaluatorError(f"contracts TSV does not exist: {contracts_tsv}")
    for raw in contracts_tsv.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        columns = line.split("\t")
        if len(columns) < 3:
            raise EvaluatorError(f"invalid contracts TSV line: {raw}")
        workload_id, contract = columns[0], columns[1]
        timeout_seconds = int(columns[2])
        data_hex = columns[3] if len(columns) >= 4 and columns[3] else None
        target = captures_dir / workload_id / "rev-0"
        target.mkdir(parents=True, exist_ok=True)
        if any(target.glob("*.json")):
            _log(f"capture skip (exists): {workload_id}")
            continue
        command = [java, "-Xmx8g", "-jar", str(tsa_cli_jar), "boc", "-i", contract]
        if data_hex:
            command += ["-d", data_hex]
        command += [
            "--analyze-receivers",
            "--timeout", str(timeout_seconds),
            "--solver-timeout", str(solver_timeout_seconds),
            "--iteration-limit", str(iteration_limit),
            "--max-recursion-depth", str(max_recursion_depth),
            "--solver-profile-dir", str(target),
            "--solver-profile-run-id", f"{workload_id}-run",
            "--solver-profile-workload-id", workload_id,
            "--solver-profile-checkpoint-interval", "500",
            "-o", str(target / "analysis.sarif"),
        ]
        _log(f"capture start: {workload_id} (timeout {timeout_seconds}s)")
        try:
            subprocess.run(
                command, check=False, timeout=timeout_seconds + 180
            )
        except subprocess.TimeoutExpired:
            _log(f"capture wall-clock timeout: {workload_id}")
        _log(f"capture done: {workload_id}")


def _replay_or_reuse(
    *,
    tsa_cli_jar: Path,
    candidate: Mapping[str, Any],
    parameter_space: Mapping[str, Any],
    output_path: Path,
    profile_paths: Sequence[Path],
    backend_role: str,
    repetitions: int,
    java: str,
    reuse_cache: bool,
    progress_interval_seconds: int,
) -> dict[str, Any]:
    if reuse_cache and output_path.is_file():
        cached = load_json(output_path)
        if cached.get("repetitions") == repetitions:
            return cached
        _log(f"cache repetitions mismatch, re-running: {output_path.name}")
    return run_profile_replay_matrix(
        tsa_cli_jar=tsa_cli_jar,
        candidate=candidate,
        parameter_space=parameter_space,
        output_path=output_path,
        profiles=profile_paths,
        backend_role=backend_role,
        repetitions=repetitions,
        java=java,
        progress_interval_seconds=progress_interval_seconds,
    )


def _feasible(
    workloads: Sequence[str], candidate_ids: Sequence[str],
    eligibility: Mapping[tuple[str, str], bool],
) -> list[str]:
    return [
        candidate
        for candidate in candidate_ids
        if all(eligibility[(w, candidate)] for w in workloads)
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


def _mean_reward(
    workload_ids: Sequence[str], candidate: str,
    reward: Mapping[tuple[str, str], float],
) -> float:
    return sum(reward[(w, candidate)] for w in workload_ids) / len(workload_ids)


def _bootstrap(
    differences: Sequence[float], *, seed: int, resamples: int = 2000
) -> dict[str, float]:
    if not differences:
        return {"low": 0.0, "high": 0.0, "mean": 0.0}
    import random

    rng = random.Random(seed)
    n = len(differences)
    means = sorted(
        sum(differences[rng.randrange(n)] for _ in range(n)) / n
        for _ in range(resamples)
    )
    return {
        "low": means[int(0.025 * len(means))],
        "high": means[min(len(means) - 1, int(0.975 * len(means)))],
        "mean": sum(differences) / n,
    }


def _per_candidate_stats(
    candidates: Sequence[Mapping[str, Any]],
    workload_ids: Sequence[str],
    eligibility: Mapping[tuple[str, str], bool],
    reward: Mapping[tuple[str, str], float],
    default_id: str,
    seed: int,
) -> list[dict[str, Any]]:
    stats: list[dict[str, Any]] = []
    for candidate in candidates:
        candidate_id = candidate["candidateId"]
        eligible_workloads = [w for w in workload_ids if eligibility[(w, candidate_id)]]
        rewards = [reward[(w, candidate_id)] for w in eligible_workloads]
        base_rewards = [reward[(w, default_id)] for w in eligible_workloads]
        diffs = [r - b for r, b in zip(rewards, base_rewards)]
        stats.append(
            {
                "candidateId": candidate_id,
                "options": candidate["options"],
                "isDefault": candidate_id == default_id,
                "eligibleWorkloadCount": len(eligible_workloads),
                "eligibleOnEveryWorkload": len(eligible_workloads) == len(workload_ids),
                "geometricSpeedup": math.exp(statistics.fmean(rewards)) if rewards else None,
                "helpCount": sum(1 for d in diffs if d > 0.0),
                "hurtCount": sum(1 for d in diffs if d < 0.0),
                "minLogSpeedup": min(rewards) if rewards else None,
                "maxLogSpeedup": max(rewards) if rewards else None,
                "bootstrap95LogSpeedup": _bootstrap(rewards, seed=seed),
            }
        )
    return stats


def _evaluate_leave_one_out(
    model_name: str,
    workload_ids: Sequence[str],
    candidate_ids: Sequence[str],
    eligibility: Mapping[tuple[str, str], bool],
    reward: Mapping[tuple[str, str], float],
    x_by_workload: Mapping[str, list[float]],
    default_id: str,
    *,
    seed: int,
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for index, test_workload in enumerate(workload_ids):
        train = [w for w in workload_ids if w != test_workload]
        subset = _feasible(train, candidate_ids, eligibility) or [default_id]
        labels = [str(_best_among(w, subset, eligibility, reward)) for w in train]
        predicted = fit_predict(
            model_name,
            [x_by_workload[w] for w in train],
            labels,
            [x_by_workload[test_workload]],
            seed=seed + index,
        )[0]
        used_fallback = not eligibility[(test_workload, predicted)]
        chosen = default_id if used_fallback else predicted
        best_fixed_id = min(subset, key=lambda c: (-_mean_reward(train, c, reward), c))
        actual_best = _best_among(test_workload, candidate_ids, eligibility, reward)
        rows.append(
            {
                "workloadId": test_workload,
                "predictedCandidateId": predicted,
                "effectiveCandidateId": chosen,
                "usedFallback": used_fallback,
                "changed": chosen != default_id,
                "actualBestIsDefault": actual_best == default_id,
                "selectedReward": reward[(test_workload, chosen)] if not used_fallback else 0.0,
                "defaultReward": reward[(test_workload, default_id)],
                "bestFixedReward": (
                    reward[(test_workload, best_fixed_id)]
                    if eligibility[(test_workload, best_fixed_id)]
                    else 0.0
                ),
                "oracleReward": reward[(test_workload, actual_best)] if actual_best else 0.0,
            }
        )

    def mean(values: Sequence[float]) -> float:
        return sum(values) / len(values) if values else 0.0

    selected = [r["selectedReward"] for r in rows]
    diffs = [r["selectedReward"] - r["bestFixedReward"] for r in rows]
    change_correct = sum(1 for r in rows if r["changed"] != r["actualBestIsDefault"])
    metrics = {
        "selectedGeometricSpeedup": math.exp(mean(selected)),
        "bestFixedGeometricSpeedup": math.exp(mean([r["bestFixedReward"] for r in rows])),
        "defaultGeometricSpeedup": math.exp(mean([r["defaultReward"] for r in rows])),
        "oracleGeometricSpeedup": math.exp(mean([r["oracleReward"] for r in rows])),
        "changeRate": mean([1.0 if r["changed"] else 0.0 for r in rows]),
        "changeDecisionAccuracy": change_correct / len(rows),
        "fallbackCount": sum(1 for r in rows if r["usedFallback"]),
        "logGainVsBestFixed": mean(diffs),
        "bootstrap95LogGain": _bootstrap(diffs, seed=seed),
        "beatsDefault": mean(selected) > 0.0,
        "beatsBestFixed": mean(diffs) > 0.0,
        "useful": mean(selected) > 0.0 and mean(diffs) > 0.0,
    }
    return {"evaluation": "leave-one-contract-out", "predictions": rows, "metrics": metrics}


def run_ab_experiment(
    *,
    captures_dir: Path,
    tsa_cli_jar: Path,
    parameter_space_path: Path,
    default_candidate_path: Path,
    candidates_dir: Path,
    work_dir: Path,
    output_path: Path,
    backend_role: str = DEFAULT_BACKEND_ROLE,
    repetitions: int = 2,
    single_parameter_only: bool = True,
    max_candidates: int | None = None,
    reuse_cache: bool = True,
    models: Sequence[str] = DEFAULT_MODELS,
    seed: int = 0,
    timeout_penalty: float = DEFAULT_TIMEOUT_PENALTY,
    reward_clip: float = 5.0,
    contracts_tsv: Path | None = None,
    java: str = "java",
    progress_interval_seconds: int = 15,
) -> dict[str, Any]:
    """Run the whole A/B experiment and write the report; return the report dict."""

    if repetitions <= 0:
        raise EvaluatorError("repetitions must be positive")
    if contracts_tsv is not None:
        capture_contracts(
            contracts_tsv=contracts_tsv, captures_dir=captures_dir,
            tsa_cli_jar=tsa_cli_jar, java=java,
        )

    parameter_space = load_json(parameter_space_path)
    candidates = _candidate_library(
        default_candidate_path, candidates_dir, parameter_space,
        single_parameter_only=single_parameter_only, max_candidates=max_candidates,
    )
    default_id = _default_candidate_id(candidates)
    candidate_ids = [c["candidateId"] for c in candidates]
    _log(f"candidate library: {len(candidates)} ({len(candidates) - 1} flips)")

    discovered = discover_workloads(captures_dir, backend_role)
    measure_dir = (work_dir / "measure").resolve()
    baseline_dir = (work_dir / "baseline").resolve()
    measure_dir.mkdir(parents=True, exist_ok=True)
    baseline_dir.mkdir(parents=True, exist_ok=True)

    observations: list[dict[str, Any]] = []
    feature_records: dict[str, dict[str, Any]] = {}
    workload_ids: list[str] = []
    excluded: list[dict[str, Any]] = []

    for workload in discovered:
        workload_id = workload["workloadId"]
        profile_paths = [Path(p) for p in workload["profiles"]]
        digest = sha256_json(workload_id)[:16]
        baseline_report = _replay_or_reuse(
            tsa_cli_jar=tsa_cli_jar, candidate=candidates[0],
            parameter_space=parameter_space,
            output_path=baseline_dir / f"{digest}-default-v0.json",
            profile_paths=profile_paths, backend_role=backend_role,
            repetitions=repetitions, java=java, reuse_cache=reuse_cache,
            progress_interval_seconds=progress_interval_seconds,
        )
        baseline_score = score_reports(
            baseline_report, baseline_report,
            timeout_penalty=timeout_penalty, reward_clip=reward_clip,
        )
        if not baseline_score["eligible"]:
            reason = "default replay is not eligible (wrong answer / known timeout / failed replay)"
            excluded.append({"workloadId": workload_id, "reason": reason})
            _log(f"EXCLUDED {workload_id}: {reason}")
            continue
        workload_ids.append(workload_id)
        observations.append(
            {"workloadId": workload_id, "candidateId": default_id,
             "eligible": True, "reward": 0.0}
        )
        feature_records[workload_id] = extract_workload_features(profile_paths)
        for candidate in candidates[1:]:
            candidate_id = candidate["candidateId"]
            report = _replay_or_reuse(
                tsa_cli_jar=tsa_cli_jar, candidate=candidate,
                parameter_space=parameter_space,
                output_path=measure_dir
                / f"{digest}--{sha256_json(candidate_id)[:16]}-v0.json",
                profile_paths=profile_paths, backend_role=backend_role,
                repetitions=repetitions, java=java, reuse_cache=reuse_cache,
                progress_interval_seconds=progress_interval_seconds,
            )
            score = score_reports(
                baseline_report, report,
                timeout_penalty=timeout_penalty, reward_clip=reward_clip,
            )
            observations.append(
                {"workloadId": workload_id, "candidateId": candidate_id,
                 "eligible": bool(score["eligible"]),
                 "reward": float(score["reward"]) if score["eligible"] else None}
            )
        _log(f"measured {workload_id}: {len(candidates)} candidates")

    if len(workload_ids) < 2:
        raise EvaluatorError(
            f"A/B experiment needs at least two usable workloads, got {len(workload_ids)}"
        )
    return _summarize_and_write(
        candidates=candidates, candidate_ids=candidate_ids, default_id=default_id,
        workload_ids=workload_ids, excluded=excluded, observations=observations,
        feature_records=feature_records, parameter_space=parameter_space,
        backend_role=backend_role, tsa_cli_jar=tsa_cli_jar, output_path=output_path,
        models=models, repetitions=repetitions, single_parameter_only=single_parameter_only,
        max_candidates=max_candidates, reuse_cache=reuse_cache, seed=seed,
        timeout_penalty=timeout_penalty, reward_clip=reward_clip,
    )


def _summarize_and_write(
    *,
    candidates: Sequence[Mapping[str, Any]],
    candidate_ids: Sequence[str],
    default_id: str,
    workload_ids: Sequence[str],
    excluded: Sequence[Mapping[str, Any]],
    observations: Sequence[Mapping[str, Any]],
    feature_records: Mapping[str, Mapping[str, Any]],
    parameter_space: Mapping[str, Any],
    backend_role: str,
    tsa_cli_jar: Path,
    output_path: Path,
    models: Sequence[str],
    repetitions: int,
    single_parameter_only: bool,
    max_candidates: int | None,
    reuse_cache: bool,
    seed: int,
    timeout_penalty: float,
    reward_clip: float,
) -> dict[str, Any]:
    """Derive selectors, train models, write the JSON report and Markdown summary."""

    from ksmt_ml.evaluator import write_json

    eligibility = {(o["workloadId"], o["candidateId"]): o["eligible"] for o in observations}
    reward = {
        (o["workloadId"], o["candidateId"]): (
            float(o["reward"]) if o["reward"] is not None else math.nan
        )
        for o in observations
    }
    x_by_workload = {w: feature_vector(feature_records[w]) for w in workload_ids}

    per_candidate = _per_candidate_stats(
        candidates, workload_ids, eligibility, reward, default_id, seed
    )
    feasible_all = _feasible(workload_ids, candidate_ids, eligibility)
    best_fixed_id = (
        min(feasible_all, key=lambda c: (-_mean_reward(workload_ids, c, reward), c))
        if feasible_all else default_id
    )
    best_fixed_reward = _mean_reward(workload_ids, best_fixed_id, reward)
    oracle_reward = statistics.fmean(
        reward[(w, _best_among(w, candidate_ids, eligibility, reward))]
        for w in workload_ids
    )
    models_report = {
        name: _evaluate_leave_one_out(
            name, workload_ids, candidate_ids, eligibility, reward,
            x_by_workload, default_id, seed=seed,
        )
        for name in models
    }
    useful_models = [n for n, e in models_report.items() if e["metrics"]["useful"]]
    verdict = (
        "at least one selector beats both default and bestFixed on unseen contracts"
        if useful_models
        else "no selector beats both default and bestFixed on unseen contracts; "
        "a per-contract A/B switch is not justified by this corpus"
    )
    report = {
        "schemaVersion": AB_SCHEMA_VERSION,
        "createdAtEpochMillis": int(time.time() * 1000),
        "tsaCliJarSha256": sha256_file(tsa_cli_jar),
        "parameterSpaceId": parameter_space["parameterSpaceId"],
        "backendRole": backend_role,
        "featureSchemaVersion": SELECTOR_FEATURE_SCHEMA_VERSION,
        "featureKeys": feature_keys(),
        "config": {
            "repetitions": repetitions,
            "singleParameterOnly": single_parameter_only,
            "maxCandidates": max_candidates,
            "reuseCache": reuse_cache,
            "seed": seed,
            "timeoutPenalty": timeout_penalty,
            "rewardClip": reward_clip,
        },
        "workloadIds": list(workload_ids),
        "excludedWorkloads": list(excluded),
        "candidates": [
            {"candidateId": c["candidateId"], "options": c["options"]} for c in candidates
        ],
        "observations": list(observations),
        "perCandidate": per_candidate,
        "selectors": {
            "default": {"candidateId": default_id, "geometricSpeedup": 1.0},
            "bestFixed": {
                "candidateId": best_fixed_id,
                "geometricSpeedup": math.exp(best_fixed_reward),
            },
            "oracle": {"geometricSpeedup": math.exp(oracle_reward)},
            "ceiling": math.exp(oracle_reward - best_fixed_reward),
        },
        "models": models_report,
        "gate": {"usefulModels": useful_models, "reason": verdict},
    }
    write_json(output_path, report)
    _write_summary(output_path.with_suffix(".md"), report)
    _log(f"report: {output_path}")
    _log(
        "default=%.4fx bestFixed=%.4fx oracle=%.4fx ceiling=%.4fx; %s"
        % (
            report["selectors"]["default"]["geometricSpeedup"],
            report["selectors"]["bestFixed"]["geometricSpeedup"],
            report["selectors"]["oracle"]["geometricSpeedup"],
            report["selectors"]["ceiling"],
            verdict,
        )
    )
    return report


def _write_summary(path: Path, report: Mapping[str, Any]) -> None:
    """Write a human-readable Markdown summary next to the JSON report."""

    lines: list[str] = []
    lines.append("# A/B эксперимент: default vs одно-опционные изменения cvc5")
    lines.append("")
    lines.append(f"- schemaVersion: `{report['schemaVersion']}`")
    lines.append(f"- parameterSpaceId: `{report['parameterSpaceId']}`")
    lines.append(f"- backendRole: `{report['backendRole']}`")
    lines.append(f"- tsa-cli jar sha256: `{report['tsaCliJarSha256']}`")
    cfg = report["config"]
    lines.append(
        f"- repetitions: {cfg['repetitions']}, singleParameterOnly: "
        f"{cfg['singleParameterOnly']}, seed: {cfg['seed']}"
    )
    lines.append(f"- пригодных контрактов: {len(report['workloadIds'])}")
    lines.append(f"- исключённых контрактов: {len(report['excludedWorkloads'])}")
    lines.append("")
    lines.append("## Контракты")
    lines.append("")
    lines.append("- включены: " + ", ".join(f"`{w}`" for w in report["workloadIds"]))
    if report["excludedWorkloads"]:
        for entry in report["excludedWorkloads"]:
            lines.append(f"- исключён `{entry['workloadId']}`: {entry['reason']}")
    else:
        lines.append("- исключённых нет")
    lines.append("")
    sel = report["selectors"]
    lines.append("## Ориентиры (внутри выборки)")
    lines.append("")
    lines.append(f"- default: {sel['default']['geometricSpeedup']:.4f}x")
    lines.append(
        f"- bestFixed: {sel['bestFixed']['geometricSpeedup']:.4f}x "
        f"(`{sel['bestFixed']['candidateId']}`)"
    )
    lines.append(f"- oracle: {sel['oracle']['geometricSpeedup']:.4f}x")
    lines.append(f"- ceiling (oracle/bestFixed): {sel['ceiling']:.4f}x")
    lines.append("")
    lines.append("## Параметры (изменения одного параметра)")
    lines.append("")
    lines.append("| candidate | speedup | helps | hurts | 95% CI (low..high) |")
    lines.append("|---|---|---|---|---|")
    ranked = sorted(
        report["perCandidate"],
        key=lambda e: (e["geometricSpeedup"] is None, -(e["geometricSpeedup"] or 0.0)),
    )
    for entry in ranked:
        speedup = entry["geometricSpeedup"]
        speedup_text = f"{speedup:.4f}" if speedup is not None else "n/a"
        ci = entry["bootstrap95LogSpeedup"]
        options = entry["options"]
        label = (
            "(default)"
            if entry["isDefault"]
            else ", ".join(f"{k}={v}" for k, v in sorted(options.items()))
        )
        lines.append(
            f"| {label} | {speedup_text} | "
            f"{entry['helpCount']} | {entry['hurtCount']} | "
            f"{ci['low']:.4f}..{ci['high']:.4f} |"
        )
    lines.append("")
    lines.append("## Модели (leave-one-contract-out)")
    lines.append("")
    lines.append("| model | selected | bestFixed | oracle | changeRate | decisionAcc | useful |")
    lines.append("|---|---|---|---|---|---|---|")
    for name, entry in report["models"].items():
        m = entry["metrics"]
        lines.append(
            f"| {name} | {m['selectedGeometricSpeedup']:.4f} | "
            f"{m['bestFixedGeometricSpeedup']:.4f} | {m['oracleGeometricSpeedup']:.4f} | "
            f"{m['changeRate']:.2f} | {m['changeDecisionAccuracy']:.2f} | {m['useful']} |"
        )
    lines.append("")
    lines.append("## Вердикт")
    lines.append("")
    lines.append(f"{report['gate']['reason']}")
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--captures-dir", type=Path, required=True)
    parser.add_argument("--tsa-cli-jar", type=Path, required=True)
    parser.add_argument("--parameter-space", type=Path, required=True)
    parser.add_argument("--default-candidate", type=Path, required=True)
    parser.add_argument("--candidates-dir", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--backend-role", default=DEFAULT_BACKEND_ROLE)
    parser.add_argument("--repetitions", type=int, default=2)
    parser.add_argument("--max-candidates", type=int)
    parser.add_argument("--models", default=",".join(DEFAULT_MODELS))
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--timeout-penalty", type=float, default=DEFAULT_TIMEOUT_PENALTY)
    parser.add_argument("--reward-clip", type=float, default=5.0)
    parser.add_argument("--contracts-tsv", type=Path)
    parser.add_argument("--allow-combinations", action="store_true")
    parser.add_argument("--no-reuse-cache", action="store_true")
    parser.add_argument("--java", default="java")
    parser.add_argument("--progress-interval-seconds", type=int, default=15)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _build_parser().parse_args(argv)
    models = [name for name in arguments.models.split(",") if name]
    report = run_ab_experiment(
        captures_dir=arguments.captures_dir,
        tsa_cli_jar=arguments.tsa_cli_jar,
        parameter_space_path=arguments.parameter_space,
        default_candidate_path=arguments.default_candidate,
        candidates_dir=arguments.candidates_dir,
        work_dir=arguments.work_dir,
        output_path=arguments.output,
        backend_role=arguments.backend_role,
        repetitions=arguments.repetitions,
        single_parameter_only=not arguments.allow_combinations,
        max_candidates=arguments.max_candidates,
        reuse_cache=not arguments.no_reuse_cache,
        models=models,
        seed=arguments.seed,
        timeout_penalty=arguments.timeout_penalty,
        reward_clip=arguments.reward_clip,
        contracts_tsv=arguments.contracts_tsv,
        java=arguments.java,
        progress_interval_seconds=arguments.progress_interval_seconds,
    )
    print(f"report : {arguments.output}")
    print(f"summary: {arguments.output.with_suffix('.md')}")
    print(f"verdict: {report['gate']['reason']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
