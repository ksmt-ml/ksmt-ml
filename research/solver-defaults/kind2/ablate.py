"""Explore which subsets recover the captured answers on sessions with changed answers."""

import argparse
import gzip
import itertools
import json
from pathlib import Path

from bench import PLAN, dump, sha, trial


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("solver", type=Path)
    args = parser.parse_args()
    manifest = json.loads((args.data / "manifest.json").read_bytes())
    if sha(args.solver.read_bytes()) != manifest["binary_hashes"][1]:
        raise ValueError("Different solver build")
    observations = json.loads((args.data / "observations.json").read_bytes())
    sessions = {s["id"]: s for s in manifest["sessions"]}
    selected = sorted(
        {r["id"] for r in observations if r["answers"] != sessions[r["id"]]["expected"]}
    )
    results = []
    for sid in selected:
        session = sessions[sid]
        data = gzip.decompress(
            (args.data / "inputs" / (session["input"] + ".smt2.gz")).read_bytes()
        )
        if sha(data) != session["input"]:
            raise ValueError("Input digest mismatch")
        flags = [flag for flag in session["shipped"] if flag in PLAN["search_flags"]]
        for size in range(len(flags) + 1):
            for subset in itertools.combinations(flags, size):
                argv = [f for f in session["shipped"] if f not in flags or f in subset]
                for rep in range(3):
                    row = trial(args.solver, argv, data)
                    del row["wall_s"]
                    results.append(dict(id=sid, flags=subset, repeat=rep, **row))
    dump(args.data / "ablation.json", results)


if __name__ == "__main__":
    main()
