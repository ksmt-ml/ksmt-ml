"""Compare three replay metrics on the frozen multi-seed confirmation matrix."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any

from .evaluator import WORKLOAD_TOTAL_AGGREGATION, score_reports


def load_bound_report(root: Path, binding: dict[str, str]) -> dict[str, Any]:
    path = (root / binding["path"]).resolve()
    path.relative_to(root)
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != binding["sha256"]:
        raise ValueError(f"Confirmation report differs from the frozen matrix: {path.name}")
    return json.loads(raw)


def profile_metrics(
    rows: list[dict[str, Any]], profile_ids: set[str], cutoff_nanos: int,
) -> tuple[int, int]:
    """Return PAR-2 cost in nanoseconds and the number of fully resolved profile trials."""
    costs = []
    solved = 0
    for row in rows:
        if row["profileId"] not in profile_ids:
            continue
        wall = row["wallDurationNanos"]
        resolved = (
            row["outcome"] == "SUCCESS"
            and row["wrongAnswerCount"] == 0
            and row["knownStatusTimeoutCount"] == 0
            and wall <= cutoff_nanos
        )
        solved += int(resolved)
        costs.append(max(wall, 1) if resolved else 2 * cutoff_nanos)
    return sum(costs), solved


def rescore(summary: dict[str, Any], root: Path) -> dict[str, Any]:
    observations = summary["pairedObservations"]
    schedule = summary["confirmationSchedule"]
    if (
        not observations["complete"]
        or observations["scheduleSha256"] != schedule["scheduleSha256"]
        or observations["scoreAggregation"] != WORKLOAD_TOTAL_AGGREGATION
    ):
        raise ValueError("Expected complete confirmation observations for the frozen schedule")

    cutoff = round(summary["campaign"]["budget"]["perTrialTimeoutSeconds"] * 1_000_000_000)
    if cutoff <= 0:
        raise ValueError("Expected a positive profile cutoff")
    expected = {
        (trial["pairId"], trial["candidateId"], trial["workloadGroupId"], trial["repetition"])
        for trial in schedule["trials"] if trial["configurationRole"] == "candidate"
    }
    seen = set()
    grouped = defaultdict(list)
    for pair in observations["results"]:
        pair_id, candidate, group, repetition = (
            pair[field] for field in ("pairId", "candidateId", "workloadGroupId", "repetition")
        )
        identity = (pair_id, candidate, group, repetition)
        if identity not in expected or identity in seen:
            raise ValueError(f"Unexpected confirmation pair: {pair_id}")
        seen.add(identity)
        baseline = load_bound_report(root, pair["defaultReport"])
        tested = load_bound_report(root, pair["candidateReport"])
        current = score_reports(baseline, tested, aggregation=WORKLOAD_TOTAL_AGGREGATION)
        if current["eligible"] != pair["eligible"] or not math.isclose(current["reward"], pair["reward"]):
            raise ValueError(f"Original score drifted for confirmation pair: {pair_id}")

        profile_ids = {row["profileId"] for row in current["profiles"]}
        default_rows, candidate_rows = baseline["results"], tested["results"]
        default_keys = {(row["profileId"], row["runId"], row["repetition"]) for row in default_rows}
        candidate_keys = {(row["profileId"], row["runId"], row["repetition"]) for row in candidate_rows}
        if default_keys != candidate_keys:
            raise ValueError(f"Candidate and default use different profiles: {pair_id}")
        default_par2, default_solved = profile_metrics(default_rows, profile_ids, cutoff)
        candidate_par2, candidate_solved = profile_metrics(candidate_rows, profile_ids, cutoff)
        grouped[candidate, group].append({
            "originalLogSpeedup": current["reward"],
            "par2LogSpeedup": math.log(default_par2 / candidate_par2),
            "candidateSolved": candidate_solved,
            "defaultSolved": default_solved,
            "profilesPerSide": sum(row["profileId"] in profile_ids for row in default_rows),
            "wrongAnswers": sum(row["wrongAnswerCount"] for row in candidate_rows),
            "eligible": current["eligible"] and all(row["wrongAnswerCount"] == 0 for row in candidate_rows),
        })
    if seen != expected:
        raise ValueError("Confirmation schedule has missing pairs")

    results = []
    for (candidate, group), pairs in sorted(grouped.items()):
        results.append({
            "candidateId": candidate,
            "workloadGroupId": group,
            "pairs": len(pairs),
            "eligible": all(pair["eligible"] for pair in pairs),
            "wrongAnswers": sum(pair["wrongAnswers"] for pair in pairs),
            "profilesPerSide": sum(pair["profilesPerSide"] for pair in pairs),
            "candidateSolved": sum(pair["candidateSolved"] for pair in pairs),
            "defaultSolved": sum(pair["defaultSolved"] for pair in pairs),
            "medianOriginalLogSpeedup": statistics.median(pair["originalLogSpeedup"] for pair in pairs),
            "medianPar2LogSpeedup": statistics.median(pair["par2LogSpeedup"] for pair in pairs),
        })
    return {
        "schemaVersion": "cvc5-demo2-confirmation-rescore-v0",
        "scheduleSha256": schedule["scheduleSha256"],
        "pairs": len(seen),
        "par2CutoffNanos": cutoff,
        "groups": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--summary", type=Path, required=True)
    parser.add_argument("--archive-root", type=Path, required=True)
    args = parser.parse_args()
    root = args.archive_root / "campaign-workspace-total-objective-v0" / "confirmation" / "run"
    summary = json.loads(args.summary.read_bytes())
    print(json.dumps(rescore(summary, root.resolve()), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
