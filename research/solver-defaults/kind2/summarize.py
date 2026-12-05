"""Audit the pairs and summarize Kind 2's native cvc5 backend."""

import argparse
from collections import Counter, defaultdict
import itertools
import gzip
import json
from pathlib import Path
import statistics as stats

from .bench import PLAN, dump, inspect_stream, sha


def ablation_results(data, sessions, observations):
    rows = json.loads((data / "ablation.json").read_bytes())
    indexed = {(r["id"], tuple(r["flags"]), r["repeat"]): r for r in rows}
    changed = {
        r["id"] for r in observations if r["answers"] != sessions[r["id"]]["expected"]
    }
    configurations = defaultdict(Counter)
    count = 0
    for sid in sorted(changed):
        session = sessions[sid]
        flags = [f for f in session["shipped"] if f in PLAN["search_flags"]]
        for size in range(len(flags) + 1):
            for subset in itertools.combinations(flags, size):
                repetitions = [indexed[sid, subset, i] for i in range(3)]
                count += len(repetitions)
                totals = configurations[subset]
                totals["sessions"] += 1
                if all(
                    r["rc"] == 0
                    and not r["diagnostic"]
                    and r["answers"] == session["expected"]
                    for r in repetitions
                ):
                    totals["recovered"] += 1
                totals["timeouts"] += sum(r["rc"] == 124 for r in repetitions)
    if count != len(rows) or len(indexed) != count:
        raise ValueError("Unexpected ablation measurements")
    return [
        dict(flags=list(flags), **counts) for flags, counts in configurations.items()
    ]


def summarize(data):
    manifest = json.loads((data / "manifest.json").read_bytes())
    rows = json.loads((data / "observations.json").read_bytes())
    sessions = {s["id"]: s for s in manifest["sessions"]}
    pairs = {(r["id"], r["repeat"], r["arm"]): r for r in rows}
    repeats = PLAN["pairs"]
    if len(rows) != len(pairs) or len(rows) != len(sessions) * 2 * repeats:
        raise ValueError("Missing or duplicated measurements")
    timings = defaultdict(list)
    differences = defaultdict(set)
    per_arm = defaultdict(Counter)
    checks = stable = 0
    models = Counter()
    for sid, session in sessions.items():
        expected = session["expected"]
        blob = gzip.decompress(
            (data / "inputs" / (session["input"] + ".smt2.gz")).read_bytes()
        )
        if (
            sha(blob) != session["input"]
            or inspect_stream(blob)[0] != len(expected)
            or session["default"] == session["shipped"]
            or session["default"]
            != [f for f in session["shipped"] if f not in PLAN["search_flags"]]
        ):
            raise ValueError("Invalid workload or configuration")
        checks += len(expected)
        models.update(session["models"])
        durations = {"default": [], "shipped": []}
        ratios = []
        first_positions = []
        cores = set()
        for rep in range(repeats):
            d, s = (pairs[sid, rep, arm] for arm in ("default", "shipped"))
            first_positions.append(d["position"])
            if {d["position"], s["position"]} != {0, 1}:
                raise ValueError("Invalid paired order")
            for r in (d, s):
                cores.add(r["cpu"])
                arm = r["arm"]
                durations[arm].append(r["wall_s"])
                per_arm[arm].update(r["answers"])
                if r["rc"] == 124:
                    per_arm[arm]["timeouts"] += 1
                elif r["diagnostic"] or r["rc"]:
                    per_arm[arm]["errors"] += 1
                if len(r["answers"]) != len(expected):
                    per_arm[arm]["incomplete"] += 1
                for pos, (actual, target) in enumerate(zip(r["answers"], expected)):
                    if actual != target:
                        differences[arm, target, actual].add((sid, pos))
            if all(
                r["rc"] == 0 and not r["diagnostic"] and r["answers"] == expected
                for r in (d, s)
            ):
                ratios.append(s["wall_s"] / d["wall_s"])
        if len(cores) != 1 or first_positions not in (
            [0, 1] * (repeats // 2),
            [1, 0] * (repeats // 2),
        ):
            raise ValueError("Unbalanced order or CPU migration")
        if len(ratios) == repeats:
            stable += 1
            timing = (
                stats.median(ratios),
                stats.median(durations["default"]),
                stats.median(durations["shipped"]),
            )
            for model in session["models"]:
                timings[model].append(timing)
    by_model = {}
    for model, count in sorted(models.items()):
        group = timings[model]
        by_model[model] = dict(total=count, comparable=len(group))
        if group:
            ratios, default, shipped = zip(*group)
            by_model[model].update(
                ratio=stats.geometric_mean(ratios),
                median_default_ms=1000 * stats.median(default),
                median_shipped_ms=1000 * stats.median(shipped),
            )
    comparable_models = [v for v in by_model.values() if v["comparable"]]
    return dict(
        ablation=ablation_results(data, sessions, rows),
        models=by_model,
        attempted=len(manifest["captures"]),
        sessions=len(sessions),
        checks=checks,
        comparable=stable,
        runs=len(rows),
        per_arm=dict(per_arm),
        ratio=(
            stats.geometric_mean(v["ratio"] for v in comparable_models)
            if comparable_models
            else None
        ),
        differences=[
            dict(
                arm=k[0],
                recorded=k[1],
                observed=k[2],
                positions=len(v),
                sessions=len({sid for sid, pos in v}),
            )
            for k, v in sorted(differences.items())
        ],
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("data", type=Path)
    p.add_argument("output", type=Path)
    a = p.parse_args()
    dump(a.output, summarize(a.data))
