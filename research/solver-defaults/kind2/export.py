"""Package the measured inputs and evaluator records in separate archives."""

import argparse
import gzip
import json
from pathlib import Path

from .bench import HERE, PLAN, inspect_stream, sha
from .summarize import summarize
from release import as_json, bundle


def export(data, out):
    manifest = json.loads((data / "manifest.json").read_bytes())
    notice = b"SMT-LIB inputs derived from Kind 2 v3.0.0, https://github.com/kind2-mc/kind2. See LICENSE.kind2.rst.\n"
    blind = {"LICENSE.kind2.rst": data / "LICENSE.kind2.rst", "NOTICE": notice}
    reference = dict(blind)
    for name in ["manifest.json", "observations.json", "ablation.json"]:
        reference[name] = data / name
    reference["protocol.json"] = HERE / "protocol.json"
    reference["summary.json"] = as_json(summarize(data))
    model_sets = []
    records = []
    for s in manifest["sessions"]:
        name = "inputs/" + s["input"] + ".smt2.gz"
        raw = gzip.decompress((data / name).read_bytes())
        checks, opts = inspect_stream(raw)
        if sha(raw) != s["input"] or set(opts) - {
            ":print-success",
            ":produce-models",
            ":produce-unsat-cores",
            ":produce-unsat-assumptions",
        }:
            raise ValueError("Inspect input before releasing it to the tuner")
        if any(f in s["default"] for f in PLAN["search_flags"]):
            raise ValueError("Default arguments expose the treatment")
        reference[name] = blind[name] = data / name
        linked = set(s["models"]) | {s["input"]}
        for group in model_sets[:]:
            if group & linked:
                linked.update(group)
                model_sets.remove(group)
        model_sets.append(linked)
        records.append(
            dict(input=name, sha256=s["input"], argv=s["default"], checks=checks)
        )
    for r in records:
        group = next(group for group in model_sets if r["sha256"] in group)
        r["group"] = sha(as_json(sorted(group)))[:20]
    blind["manifest.json"] = as_json(
        dict(
            version=manifest["versions"][1],
            binary_sha256=manifest["binary_hashes"][1],
            timeout_s=PLAN["replay_wall_seconds"],
            sessions=records,
        )
    )
    out.mkdir(parents=True, exist_ok=True)
    bundle(out / "kind2-reference.tar.gz", reference)
    bundle(out / "kind2-tuner-inputs.tar.gz", blind)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    export(args.data, args.out)
