"""Replay new sessions with the original benchmark protocols and pinned binaries."""

import argparse
from pathlib import Path
import json
import os
import subprocess
import sys

PIPE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PIPE))
import dataset as ds
from kind2 import bench


def measure_kind2(root, work, selected):
    source = root / "kind2-shipped-v1/upstream"
    plan = []
    for entry in selected:
        path = source / entry["source"]
        if ds.sha(path.read_bytes()) != entry["sha256"]:
            raise ValueError(path)
        plan.append(entry["source"])
    if len({Path(p).name for p in plan}) != len(plan):
        raise ValueError("Ambiguous model name")
    bench.PLAN = dict(bench.PLAN, models=plan)
    ds.dump(work / "kind2-protocol.json", bench.PLAN)
    sys.argv = [
        "kind2/bench.py",
        "--kind2",
        str(root / "app-sessions/tools/kind2/kind2"),
        "--solver",
        str(root / "app-sessions/tools/stainless/cvc5/cvc5"),
        "--source",
        str(source),
        "--out",
        str(work / "kind2"),
        "--cpus",
        "8",
        "9",
        "10",
        "11",
    ]
    bench.main()


def measure_z3(work, selected):
    sessions = []
    data = work / "z3"
    (data / "inputs").mkdir(parents=True, exist_ok=True)
    for app, group in selected.items():
        if app == "Kind 2":
            continue
        for src in group:
            case = work / "cases" / app / src["sha256"][:20]
            record = ds.load(case / "case.json")
            for s in record["records"]:
                for arm in ["default", "shipped"]:
                    digest = s[arm + "_sha256"]
                    target = data / "inputs" / (digest + ".smt2.gz")
                    if not target.exists():
                        os.link(case / target.name, target)
                sessions.append(s)
    ds.dump(data / "sessions.json", sessions)
    missing = [
        s["id"]
        for s in sessions
        if not (data / "fresh-blocks" / (s["id"] + ".json")).exists()
    ]
    print(
        "Z3 sessions:",
        len(sessions),
        "awaiting measurements:",
        len(missing),
        flush=True,
    )
    ds.OUT = data
    if missing:
        ds.run(work / "solvers.json", [8, 9, 10, 11], missing)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("stage", choices=["kind2", "z3"])
    p.add_argument("root", type=Path)
    p.add_argument("work", type=Path)
    args = p.parse_args()
    work = args.work.resolve()
    selected = ds.load(work / "sources.json")
    if args.stage == "kind2":
        measure_kind2(args.root.resolve(), work, selected["Kind 2"])
    else:
        measure_z3(work, selected)
