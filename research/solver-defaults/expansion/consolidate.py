"""Combine the two releases and measured expansion without counting identical streams twice."""

import argparse
from collections import Counter, defaultdict
import gzip
import json
from pathlib import Path
import statistics
import sys

PIPE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PIPE))
import dataset as ds
from outcomes import session_outcome
from release import as_json, bundle


def position(row):
    return row["position"] if "position" in row else row["order"]


class Panel:
    def __init__(self):
        self.sessions = {}
        self.inputs = {}
        self.blocks = {}
        self.sources = {}

    def add(
        self, app, engine, binary, version, sources, inputs, flags, expected, rows, wave
    ):
        digests = {a: p.name.split(".")[0] for a, p in inputs.items()}
        for arm, p in inputs.items():
            digest = digests[arm]
            if digest not in self.inputs:
                if ds.sha(gzip.decompress(p.read_bytes())) != digest:
                    raise ValueError(f"Corrupt input {p.name}")
                self.inputs[digest] = p
        key = ds.sha(as_json([app, binary, digests, flags]))
        repeats = 6 if engine == "cvc5" else 4
        outcomes = session_outcome(expected, rows, repeats)
        pairs = {(r["repeat"], r["arm"]): r for r in rows}
        ratios = []
        cores = set()
        orders = []
        for i in range(repeats):
            shipped, default = (pairs[i, a] for a in ("shipped", "default"))

            if {position(shipped), position(default)} != {0, 1}:
                raise ValueError("Pair order")
            cores.update([shipped["cpu"], default["cpu"]])
            orders.append(position(shipped))
            if all(
                r["answers"] == expected and not r["diagnostic"] and r["rc"] == 0
                for r in (shipped, default)
            ):
                ratios.append(shipped["wall_s"] / default["wall_s"])
        if len(cores) != 1 or orders not in (
            [0, 1] * (repeats // 2),
            [1, 0] * (repeats // 2),
        ):
            raise ValueError("Pairing or affinity changed")
        if not expected or any(len(r["answers"]) > len(expected) for r in rows):
            raise ValueError("Unexpected number of replies")
        for source in sources:
            self.sources.setdefault(source["sha256"], source)
            if self.sources[source["sha256"]]["app"] != app:
                raise ValueError("Source identity shared across producers")
        block = ds.sha(as_json([key, wave, rows[0]["id"]]))
        self.blocks[block] = as_json(
            [
                {
                    k: r[k]
                    for k in (
                        "repeat",
                        "arm",
                        "cpu",
                        "wall_s",
                        "rc",
                        "diagnostic",
                        "answers",
                    )
                }
                | {"position": position(r)}
                for r in rows
            ]
        )
        if key in self.sessions:
            s = self.sessions[key]
            if s["expected"] != expected:
                raise ValueError("Different captures for identical stream")
            s["sources"] = sorted(set(s["sources"]) | {r["sha256"] for r in sources})
            s["observations"].append(block)
            return
        self.sessions[key] = dict(
            id=key,
            app=app,
            engine=engine,
            binary_sha256=binary,
            version=version,
            sources=sorted({s["sha256"] for s in sources}),
            input_sha256=digests,
            argv=flags,
            expected=expected,
            first_wave=wave,
            observations=[block],
            fully_solved=outcomes,
            paired_time_ratio=(
                statistics.median(ratios) if len(ratios) == repeats else None
            ),
        )

    def z3(self, data, old, selected):
        if old:
            cases = {c["sha256"]: c for c in ds.load(data / "capture-cases.json")}
        for r in ds.load(data / "sessions.json"):
            if ds.treatment(r["options"]) != "explicit nondefault":
                continue
            h = r["source_sha256"]
            if old:
                src = cases[h]["source"].split("/app-sessions/")[-1]
            else:
                src = selected[h]["source"]
            source = dict(app=r["app"], sha256=h, source=src)
            records = ds.load(
                data / ("blocks" if old else "fresh-blocks") / (r["id"] + ".json")
            )
            self.add(
                r["app"],
                "z3",
                r["solver"]["binary_sha256"],
                r["solver"]["version"][0],
                [source],
                {
                    a: data / "inputs" / (r[a + "_sha256"] + ".smt2.gz")
                    for a in ("shipped", "default")
                },
                {a: r["argv"] for a in ("shipped", "default")},
                r["expected"],
                records,
                "v1" if old else "v2",
            )

    def kind2(self, data, wave):
        m = ds.load(data / "manifest.json")
        sources = {
            Path(c["source"]).name: dict(
                app="Kind 2", source=c["source"], sha256=c["sha256"]
            )
            for c in m["captures"]
        }
        if len(sources) != len(m["captures"]):
            raise ValueError("Ambiguous Kind 2 path")
        blocks = defaultdict(list)
        for r in ds.load(data / "observations.json"):
            blocks[r["id"]].append(r)
        for s in m["sessions"]:
            self.add(
                "Kind 2",
                "cvc5",
                m["binary_hashes"][1],
                m["versions"][1],
                [sources[k] for k in s["models"]],
                {
                    a: data / "inputs" / (s["input"] + ".smt2.gz")
                    for a in ("default", "shipped")
                },
                {a: s[a] for a in ("shipped", "default")},
                s["expected"],
                blocks[s["id"]],
                wave,
            )

    def summary(self):
        apps = defaultdict(list)
        for s in self.sessions.values():
            apps[s["app"]].append(s)
        report = {}
        for app, ss in sorted(apps.items()):
            by_source = defaultdict(list)
            for s in ss:
                for h in s["sources"]:
                    group = by_source[h]
                    if s["paired_time_ratio"] is not None:
                        group.append(s["paired_time_ratio"])
            timing = [statistics.geometric_mean(g) for g in by_source.values() if g]
            report[app] = dict(
                engine=ss[0]["engine"],
                sources=len(by_source),
                sessions=len(ss),
                checks=sum(len(s["expected"]) for s in ss),
                comparable=sum(s["paired_time_ratio"] is not None for s in ss),
                default=sum(s["fully_solved"]["default"] for s in ss),
                shipped=sum(s["fully_solved"]["shipped"] for s in ss),
                conflicts=sum(s["fully_solved"]["conflicts"] for s in ss),
                new_sessions=sum(s["first_wave"] == "v2" for s in ss),
                ratio=statistics.geometric_mean(timing) if timing else None,
            )
        return report

    def export(self, work, out, old):
        out.mkdir(parents=True, exist_ok=True)
        reference = {
            "sessions.json": as_json(list(self.sessions.values())),
            "sources.json": as_json(list(self.sources.values())),
            "summary.json": as_json(self.summary()),
            "selected.json": work / "sources.json",
            "holdout.json": work / "holdout.json",
            "kind2-protocol.json": work / "kind2-protocol.json",
            "provenance.json": work / "provenance.json",
            "README.md": Path(__file__).with_name("README.md"),
        }
        for block, content in self.blocks.items():
            reference["observations/" + block + ".json"] = content
        for h, p in self.inputs.items():
            reference["inputs/" + h + ".smt2.gz"] = p
        audit = []
        for p in sorted((work / "cases").glob("*/*/case.json")):
            audit.append({k: v for k, v in ds.load(p).items() if k != "records"})
        audit.extend(
            dict(app="Kind 2", **c)
            for c in ds.load(work / "kind2/manifest.json")["captures"]
        )
        reference["acquisition.json"] = as_json(audit)
        docs = {
            "notices/" + str(p.relative_to(old / "notices")): p
            for p in (old / "notices").rglob("*")
            if p.is_file()
            and p.relative_to(old / "notices").parts[0]
            in {"boogie", "dafny", "fstar-src", "kind2", "silver", "stainless", "verus"}
        }
        for p in (work / "notices").rglob("*"):
            if p.is_file():
                docs["notices/" + str(p.relative_to(work / "notices"))] = p
        reference.update(docs)
        bundle(out / "solver-settings-v2-reference.tar.gz", reference)
        self.export_blind(out, docs, ds.load(work / "holdout.json"))
        ds.dump(out / "summary.json", self.summary())

    def export_blind(self, out, notices, patterns):
        # Connected groups keep shared sources and identical tuner-visible inputs on one side.
        parents = {}

        def root(i):
            parents.setdefault(i, i)
            while i != parents[i]:
                parents[i] = parents[parents[i]]
                i = parents[i]
            return i

        hold = set()
        for h, s in self.sources.items():
            if any(p in "/" + s["source"] for p in patterns[s["app"]]):
                hold.add(h)
        records = []
        payloads = {}
        seen = set()
        for s in self.sessions.values():
            h = s["input_sha256"]["default"]
            if h not in payloads:
                raw = gzip.decompress(self.inputs[h].read_bytes())
                raw = ds.TOKEN.sub(
                    lambda m: b"" if m[0].startswith(b";") else m[0], raw
                )
                if ds.strip_search(raw)[0] != raw:
                    raise ValueError("Search option in tuner input")
                payloads[h] = (ds.sha(raw), gzip.compress(raw, mtime=0))
            digest, _ = payloads[h]
            for source in s["sources"]:
                parents[root(source)] = root(digest)
            argv = s["argv"]["default"]
            identity = (s["binary_sha256"], tuple(argv), digest)
            if identity in seen:
                continue
            seen.add(identity)
            records.append(
                dict(
                    input=digest,
                    build=s["binary_sha256"],
                    version=s["version"],
                    argv=argv,
                    checks=len(s["expected"]),
                    timeout_s=10 if s["engine"] == "cvc5" else 90,
                )
            )
        held = {root(h) for h in hold}
        blobs = dict(payloads.values())
        for split in ("train", "holdout"):
            files = dict(notices)
            manifest = []
            for row in records:
                group = root(row["input"])
                if (group in held) != (split == "holdout"):
                    continue
                files["inputs/" + row["input"] + ".smt2.gz"] = blobs[row["input"]]
                manifest.append(dict(**row, group=ds.sha(group.encode())[:20]))
            files["manifest.json"] = as_json(manifest)
            bundle(out / ("solver-settings-v2-" + split + ".tar.gz"), files)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("old", type=Path)
    p.add_argument("work", type=Path)
    p.add_argument("out", type=Path)
    args = p.parse_args()
    new = {
        src["sha256"]: src
        for group in ds.load(args.work / "sources.json").values()
        for src in group
    }
    panel = Panel()
    for data, wave in [(args.old, "v1"), (args.work / "z3", "v2")]:
        panel.z3(data, wave == "v1", new)
    for data, wave in [(args.old / "kind2", "v1"), (args.work / "kind2", "v2")]:
        panel.kind2(data, wave)
    panel.export(args.work, args.out, args.old)
