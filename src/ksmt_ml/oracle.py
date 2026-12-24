"""Oracle ceiling analysis over a fixed portfolio of cvc5 configurations.

The question this module answers: given a small set of *already validated* cvc5
configurations, how much can a workload-aware selector gain over

* the fresh default cvc5 configuration, and
* the best single fixed configuration chosen on the same workloads?

Both quantities are measured on a deterministic replay of captured TSA profiles.
Every measured configuration is applied to a fresh solver before its first
assertion, and a candidate that produces a wrong answer, a timeout of a known
status, or a failed replay is never eligible to win a workload.

The measured matrix is ``workload x candidate -> mean log speedup`` against the
default baseline. Three selectors are derived from it:

``default``
    The empty patch. Its speedup is 1.0 by construction.
``best-fixed``
    The single candidate with the highest geometric-mean speedup over every
    workload. This is the strongest baseline that spends no feature budget.
``oracle``
    The per-workload best candidate. It is an upper bound for *any* per-workload
    selector, including a trained model, because a selector can never do better
    than always picking the winning candidate.

The reported ceiling is ``oracle / best-fixed``: the headroom a feature-based
selector could exploit. A ceiling close to 1.0 means no selector can help, and
the model path should be abandoned before spending training budget.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

from ksmt_ml.evaluator import (
    DEFAULT_TIMEOUT_PENALTY,
    PROFILE_MACRO_AGGREGATION,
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


ORACLE_SCHEMA_VERSION = "cvc5-oracle-analysis-v0"
DEFAULT_MINIMUM_HEADROOM = 1.02
DEFAULT_BACKEND_ROLE = "regular-bv"


def _closed_profiles(profile_directory: Path, backend_role: str) -> list[Path]:
    """Return closed, complete regular profiles of the requested backend role."""

    selected: list[Path] = []
    for path in sorted(profile_directory.glob("*.json")):
        if not path.is_file():
            continue
        header = json.loads(_profile_prefix(path))
        if header.get("state") != "CLOSED":
            continue
        producer = header.get("producer")
        if not isinstance(producer, dict) or producer.get("captureComplete") is not True:
            continue
        solver = header.get("solver")
        attributes = solver.get("attributes") if isinstance(solver, dict) else None
        role = attributes.get("backend-role") if isinstance(attributes, dict) else None
        if role != backend_role:
            continue
        selected.append(path)
    return selected


def _profile_prefix(path: Path) -> str:
    """Read a profile header without materializing its AST stream."""

    lines: list[str] = []
    found = False
    with path.open(encoding="utf-8") as source:
        for line in source:
            stripped = line.lstrip()
            if stripped.startswith('"events"'):
                indent = line[: len(line) - len(line.lstrip())]
                lines.append(f'{indent}"events": []\n')
                found = True
                break
            lines.append(line)
    if not found:
        raise EvaluatorError(f"profile has no events field: {path}")
    lines.append("}\n")
    return "".join(lines)


def discover_workloads(captures_dir: Path, backend_role: str) -> list[dict[str, Any]]:
    """Find replayable workloads below ``captures_dir/<workloadId>/rev-0``."""

    captures_dir = captures_dir.resolve()
    if not captures_dir.is_dir():
        raise EvaluatorError(f"captures directory does not exist: {captures_dir}")
    workloads: list[dict[str, Any]] = []
    for entry in sorted(captures_dir.iterdir()):
        if not entry.is_dir():
            continue
        revision = entry / "rev-0"
        if not revision.is_dir():
            continue
        profiles = _closed_profiles(revision, backend_role)
        if not profiles:
            continue
        workloads.append(
            {
                "workloadId": entry.name,
                "revision": "rev-0",
                "profileDirectory": str(revision),
                "profiles": [str(path) for path in profiles],
                "profileCount": len(profiles),
            }
        )
    if not workloads:
        raise EvaluatorError(
            f"no workload below {captures_dir} has a closed {backend_role} profile"
        )
    return workloads


def summarize_selection(
    *,
    workload_ids: Sequence[str],
    candidates: Sequence[Mapping[str, Any]],
    observations: Sequence[Mapping[str, Any]],
    default_candidate_id: str,
    minimum_headroom: float = DEFAULT_MINIMUM_HEADROOM,
) -> dict[str, Any]:
    """Derive default, best-fixed, oracle and ceiling selectors from a measured matrix.

    ``observations`` carries one record per (workload, candidate) pair with
    ``eligible`` and ``reward`` (mean log speedup against the default baseline).
    An ineligible pair contributes no reward and can never win a workload.
    """

    candidate_ids = [str(candidate["candidateId"]) for candidate in candidates]
    if len(set(candidate_ids)) != len(candidate_ids):
        raise EvaluatorError("candidate library contains duplicate candidate IDs")
    if default_candidate_id not in candidate_ids:
        raise EvaluatorError("candidate library does not contain the default candidate")
    if not workload_ids:
        raise EvaluatorError("oracle analysis needs at least one workload")
    if minimum_headroom <= 1.0 or not math.isfinite(minimum_headroom):
        raise EvaluatorError("minimum headroom must be finite and greater than 1")

    eligible: dict[tuple[str, str], bool] = {}
    reward: dict[tuple[str, str], float] = {}
    for observation in observations:
        key = (str(observation["workloadId"]), str(observation["candidateId"]))
        if key in eligible:
            raise EvaluatorError(f"duplicate observation for {key}")
        eligible[key] = bool(observation["eligible"])
        raw = observation["reward"]
        if eligible[key] and raw is None:
            raise EvaluatorError(f"eligible observation {key} has no reward")
        if not eligible[key] and raw is not None:
            raise EvaluatorError(f"ineligible observation {key} must not carry a reward")
        reward[key] = float(raw) if raw is not None else -math.inf

    missing = [
        f"{workload_id}/{candidate_id}"
        for workload_id in workload_ids
        for candidate_id in candidate_ids
        if (workload_id, candidate_id) not in eligible
    ]
    if missing:
        raise EvaluatorError(f"measured matrix is incomplete: {missing[:5]}")

    per_candidate: list[dict[str, Any]] = []
    for candidate_id in candidate_ids:
        rewards = [reward[(workload_id, candidate_id)] for workload_id in workload_ids]
        is_eligible_everywhere = all(
            eligible[(workload_id, candidate_id)] for workload_id in workload_ids
        )
        geometric_speedup = (
            math.exp(statistics.fmean(rewards)) if is_eligible_everywhere else None
        )
        per_candidate.append(
            {
                "candidateId": candidate_id,
                "eligibleOnEveryWorkload": is_eligible_everywhere,
                "eligibleWorkloadCount": sum(
                    eligible[(workload_id, candidate_id)] for workload_id in workload_ids
                ),
                "geometricSpeedup": geometric_speedup,
            }
        )

    admissible = [
        entry["candidateId"]
        for entry in per_candidate
        if entry["eligibleOnEveryWorkload"]
    ]
    if default_candidate_id not in admissible:
        raise EvaluatorError("the default candidate is not eligible on every workload")

    def mean_reward(candidate_id: str) -> float:
        return statistics.fmean(
            reward[(workload_id, candidate_id)] for workload_id in workload_ids
        )

    best_fixed_id = min(
        admissible,
        key=lambda candidate_id: (-mean_reward(candidate_id), candidate_id),
    )
    best_fixed_reward = mean_reward(best_fixed_id)

    per_workload: list[dict[str, Any]] = []
    for workload_id in workload_ids:
        winners = [
            candidate_id
            for candidate_id in candidate_ids
            if eligible[(workload_id, candidate_id)]
        ]
        winner_id = min(
            winners,
            key=lambda candidate_id: (
                -reward[(workload_id, candidate_id)],
                candidate_id,
            ),
        )
        per_workload.append(
            {
                "workloadId": workload_id,
                "winnerId": winner_id,
                "winnerReward": reward[(workload_id, winner_id)],
                "bestFixedReward": reward[(workload_id, best_fixed_id)],
                "defaultReward": reward[(workload_id, default_candidate_id)],
            }
        )

    oracle_reward = statistics.fmean(entry["winnerReward"] for entry in per_workload)
    ceiling_speedup = math.exp(oracle_reward - best_fixed_reward)

    winner_counts: dict[str, int] = {}
    for entry in per_workload:
        winner_counts[entry["winnerId"]] = winner_counts.get(entry["winnerId"], 0) + 1
    non_best_fixed = sum(entry["winnerId"] != best_fixed_id for entry in per_workload)

    has_headroom = ceiling_speedup >= minimum_headroom
    reason = (
        "oracle-over-K headroom exceeds the declared minimum"
        if has_headroom
        else "oracle-over-K headroom is within the declared minimum of the best "
        "fixed configuration; a feature-based selector cannot pay for itself"
    )

    return {
        "selectors": {
            "default": {
                "candidateId": default_candidate_id,
                "geometricSpeedup": math.exp(mean_reward(default_candidate_id)),
            },
            "bestFixed": {
                "candidateId": best_fixed_id,
                "geometricSpeedup": math.exp(best_fixed_reward),
            },
            "oracle": {
                "geometricSpeedup": math.exp(oracle_reward),
                "perWorkloadWinner": per_workload,
            },
        },
        "ceiling": {
            "logHeadroom": oracle_reward - best_fixed_reward,
            "geometricSpeedup": ceiling_speedup,
        },
        "heterogeneity": {
            "distinctWinnerCount": len(winner_counts),
            "winnerCounts": dict(sorted(winner_counts.items())),
            "workloadsWhereWinnerIsNotBestFixed": non_best_fixed,
            "workloadCount": len(workload_ids),
        },
        "perCandidate": per_candidate,
        "gate": {
            "minimumHeadroom": minimum_headroom,
            "selectionHasHeadroom": has_headroom,
            "reason": reason,
        },
    }


def _candidate_library(
    default_candidate_path: Path,
    candidates_dir: Path,
    parameter_space: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Load the default candidate plus every candidate document in ``candidates_dir``."""

    default_document = load_json(default_candidate_path)
    normalize_candidate(default_document, parameter_space)
    documents: list[dict[str, Any]] = [default_document]
    seen = {default_document["candidateId"]}
    for path in sorted(candidates_dir.glob("*.json")):
        if not path.is_file():
            continue
        document = load_json(path)
        normalize_candidate(document, parameter_space)
        if document["candidateId"] in seen:
            continue
        seen.add(document["candidateId"])
        documents.append(document)
    return documents


def run_oracle_analysis(
    *,
    captures_dir: Path,
    tsa_cli_jar: Path,
    parameter_space_path: Path,
    default_candidate_path: Path,
    candidates_dir: Path,
    work_dir: Path,
    output_path: Path,
    backend_role: str = DEFAULT_BACKEND_ROLE,
    repetitions: int = 1,
    timeout_penalty: float = DEFAULT_TIMEOUT_PENALTY,
    reward_clip: float = 5.0,
    minimum_headroom: float = DEFAULT_MINIMUM_HEADROOM,
    exclude_workload_ids: Sequence[str] = (),
    reuse_cache: bool = False,
    java: str = "java",
    progress_interval_seconds: int = 15,
) -> dict[str, Any]:
    """Measure every workload against every candidate and summarize the ceiling."""

    if repetitions <= 0:
        raise EvaluatorError("oracle repetitions must be positive")
    parameter_space = load_json(parameter_space_path)
    candidates = _candidate_library(
        default_candidate_path, candidates_dir, parameter_space
    )
    excluded = set(exclude_workload_ids)
    workload_records = [
        record
        for record in discover_workloads(captures_dir, backend_role)
        if record["workloadId"] not in excluded
    ]
    if not workload_records:
        raise EvaluatorError("no workload remains after exclusions")

    def replay_or_reuse(
        candidate: Mapping[str, Any],
        output_path: Path,
        profile_paths: Sequence[Path],
    ) -> dict[str, Any]:
        """Reuse an existing replay report when cache reuse is enabled."""

        if reuse_cache and output_path.is_file():
            return load_json(output_path)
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

    measure_dir = (work_dir / "measure").resolve()
    baseline_dir = (work_dir / "baseline").resolve()
    measure_dir.mkdir(parents=True, exist_ok=True)
    baseline_dir.mkdir(parents=True, exist_ok=True)

    observations: list[dict[str, Any]] = []
    workload_reports: list[dict[str, Any]] = []
    baseline_candidate = candidates[0]
    for workload in workload_records:
        workload_id = workload["workloadId"]
        profile_paths = [Path(path) for path in workload["profiles"]]
        digest = sha256_json(workload_id)[:16]
        baseline_report_path = baseline_dir / f"{digest}-default-v0.json"
        baseline_report = replay_or_reuse(
            baseline_candidate, baseline_report_path, profile_paths
        )
        baseline_workload = describe_workload(
            profiles=profile_paths, backend_role=backend_role
        )
        baseline_manifest = build_baseline_manifest(
            report_path=baseline_report_path,
            report=baseline_report,
            parameter_space_path=parameter_space_path,
            parameter_space=parameter_space,
            tsa_cli_jar=tsa_cli_jar,
            workload=baseline_workload,
            timeout_penalty=timeout_penalty,
        )
        baseline_manifest_path = baseline_dir / f"{digest}-default-manifest-v0.json"
        write_json(baseline_manifest_path, baseline_manifest)
        workload_reports.append(
            {
                "workloadId": workload_id,
                "revision": workload["revision"],
                "closedProfileCount": workload["profileCount"],
                "baselineManifestSha256": sha256_file(baseline_manifest_path),
            }
        )

        for candidate in candidates:
            candidate_id = candidate["candidateId"]
            if candidate_id == baseline_candidate["candidateId"]:
                report = baseline_report
            else:
                digest_candidate = sha256_json(candidate_id)[:16]
                report = replay_or_reuse(
                    candidate,
                    measure_dir / f"{digest}--{digest_candidate}-v0.json",
                    profile_paths,
                )
            score = score_reports(
                baseline_report,
                report,
                timeout_penalty=timeout_penalty,
                reward_clip=reward_clip,
            )
            observations.append(
                {
                    "workloadId": workload_id,
                    "candidateId": candidate_id,
                    "eligible": bool(score["eligible"]),
                    "reward": float(score["reward"]) if score["eligible"] else None,
                }
            )
        print(f"measured: {workload_id} x {len(candidates)} candidates")

    summary = summarize_selection(
        workload_ids=[record["workloadId"] for record in workload_records],
        candidates=candidates,
        observations=observations,
        default_candidate_id=baseline_candidate["candidateId"],
        minimum_headroom=minimum_headroom,
    )
    return {
        "schemaVersion": ORACLE_SCHEMA_VERSION,
        "createdAtEpochMillis": int(time.time() * 1000),
        "parameterSpaceId": parameter_space["parameterSpaceId"],
        "backendRole": backend_role,
        "aggregation": PROFILE_MACRO_AGGREGATION,
        "objective": "non-check-plus-known-check-time-v0",
        "repetitions": repetitions,
        "timeoutPenalty": timeout_penalty,
        "rewardClip": reward_clip,
        "tsaCliJarSha256": sha256_file(tsa_cli_jar),
        "workloads": workload_reports,
        "candidates": [
            {"candidateId": candidate["candidateId"], "options": candidate["options"]}
            for candidate in candidates
        ],
        "observations": observations,
        "summary": summary,
    }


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
    parser.add_argument("--repetitions", type=int, default=1)
    parser.add_argument("--timeout-penalty", type=float, default=DEFAULT_TIMEOUT_PENALTY)
    parser.add_argument("--reward-clip", type=float, default=5.0)
    parser.add_argument(
        "--minimum-headroom", type=float, default=DEFAULT_MINIMUM_HEADROOM
    )
    parser.add_argument(
        "--exclude-workload", action="append", default=[], dest="exclude_workloads"
    )
    parser.add_argument("--reuse-cache", action="store_true")
    parser.add_argument("--java", default="java")
    parser.add_argument("--progress-interval-seconds", type=int, default=15)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _build_parser().parse_args(argv)
    report = run_oracle_analysis(
        captures_dir=arguments.captures_dir,
        tsa_cli_jar=arguments.tsa_cli_jar,
        parameter_space_path=arguments.parameter_space,
        default_candidate_path=arguments.default_candidate,
        candidates_dir=arguments.candidates_dir,
        work_dir=arguments.work_dir,
        output_path=arguments.output,
        backend_role=arguments.backend_role,
        repetitions=arguments.repetitions,
        timeout_penalty=arguments.timeout_penalty,
        reward_clip=arguments.reward_clip,
        minimum_headroom=arguments.minimum_headroom,
        exclude_workload_ids=arguments.exclude_workloads,
        reuse_cache=arguments.reuse_cache,
        java=arguments.java,
        progress_interval_seconds=arguments.progress_interval_seconds,
    )
    write_json(arguments.output, report)
    summary = report["summary"]
    print(f"report         : {arguments.output}")
    print(f"default        : {summary['selectors']['default']['geometricSpeedup']:.4f}x")
    print(f"best fixed     : {summary['selectors']['bestFixed']['geometricSpeedup']:.4f}x"
          f"  ({summary['selectors']['bestFixed']['candidateId']})")
    print(f"oracle over K  : {summary['selectors']['oracle']['geometricSpeedup']:.4f}x")
    print(f"ceiling        : {summary['ceiling']['geometricSpeedup']:.4f}x")
    print(f"distinct winners: {summary['heterogeneity']['distinctWinnerCount']}"
          f" of {summary['heterogeneity']['workloadCount']} workloads")
    print(f"verdict        : {summary['gate']['reason']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
