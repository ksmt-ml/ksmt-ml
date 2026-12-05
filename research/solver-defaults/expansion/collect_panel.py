"""Expand the recorded upstream workload panel on its provisioned Linux host."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import gzip
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile

PIPE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PIPE))
import dataset as ds
from kind2.bench import inspect_stream

LIT = "src/dafny/Source/IntegrationTests/TestFiles/LitTests/LitTest/"
ROSETTE = "tools/racket/addon/8.16/pkgs/rosette/"
# Source selection is independent of observed performance.
ROOTS = {
    "Boogie": [
        "src/boogie/Test/" + d
        for d in ["textbook", "bitvectors", "sequences", "datatypes", "test0", "test1"]
    ],
    "Dafny": [
        LIT + d
        for d in [
            "vstte2012",
            "VSComp2010",
            "VerifyThis2015",
            "examples",
            "benchmarks",
            "verification",
        ]
    ],
    "FStar": [
        "src/fstar-src/examples/" + d
        for d in ["algorithms", "data_structures", "termination", "verifythis"]
    ],
    "OpenJML": ["tools/openjml/tutorial", "tools/openjml/demos"],
    "Rosette": [
        ROSETTE + d
        for d in ["test/query", "test/base", "sdsl/bv/test", "sdsl/synthcl/examples"]
    ],
    "Silicon": [
        "src/silver/src/test/resources/" + d
        for d in [
            "examples",
            "tutorial",
            "quantifiedpermissions/sequences",
            "quantifiedpermissions/sets",
            "quantifiedpredicates",
        ]
    ],
    "Stainless": ["src/stainless/frontends/benchmarks/verification/valid"],
    "Verus": [
        "src/verus/examples",
        "src/verus/examples/guide",
        "src/verus/examples/integer_ring",
    ],
    "Kind 2": ["examples", "tests/regression/success", "tests/machine_integers"],
}
SUFFIX = dict(
    zip(
        ROOTS,
        [".bpl", ".dfy", ".fst", ".java", ".rkt", ".vpr", ".scala", ".rs", ".lus"],
    )
)
SAMPLES = {
    k: (48 if k == "Kind 2" else 32 if k in ("OpenJML", "Stainless") else 24)
    for k in ROOTS
}


def read(p):
    return json.loads(p.read_bytes())


def plan(root, work):
    legacy = root / "app-sessions"
    old = read(legacy / "bundle/manifest.json")
    old_kind = read(root / "kind2-shipped-v1/measured/manifest.json")
    selections = {}
    for app, dirs in ROOTS.items():
        base = root / "kind2-shipped-v1/upstream" if app == "Kind 2" else legacy
        seen = {r["sha256"] for r in old["cases"] if r["app"] == app}
        if app == "Kind 2":
            seen.update(r["sha256"] for r in old_kind["captures"])
        families = defaultdict(list)
        for directory in dirs:
            folder = base / directory
            paths = folder.rglob("*" + SUFFIX[app])
            if app == "Verus" or (
                app == "Silicon" and not directory.endswith("examples")
            ):
                paths = folder.glob("*" + SUFFIX[app])
            for p in sorted(paths):
                if not p.is_file():
                    continue
                relative = p.relative_to(base).as_posix()
                digest = ds.sha(p.read_bytes())
                if digest in seen:
                    continue
                seen.add(digest)
                # Balance across source collections before taking more from a large collection.
                ident = ds.sha(("panel-2026-12-06/" + relative).encode())
                families[directory].append(
                    (ident, dict(source=relative, sha256=digest, collection=directory))
                )
        for group in families.values():
            group.sort(reverse=True)
        picked = []
        while len(picked) < SAMPLES[app]:
            added = False
            for key in dirs:
                if families[key] and len(picked) < SAMPLES[app]:
                    picked.append(families[key].pop()[1])
                    added = True
            if not added:
                break
        if not picked:
            raise ValueError(f"No new sources for {app}")
        selections[app] = picked
    ds.dump(work / "sources.json", selections)
    print(
        "Frozen source counts:", {k: len(v) for k, v in selections.items()}, flush=True
    )


def collect(app, src, template, env_root, work, binary, defaults):
    source = env_root / src["source"]
    if ds.sha(source.read_bytes()) != src["sha256"]:
        raise ValueError(source)
    identifier = src["sha256"][:20]
    dest = work / "cases" / app / identifier
    if (dest / "case.json").exists():
        return
    dest.mkdir(parents=True, exist_ok=True)
    records = []
    excluded = Counter()
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        tmp = Path(tmp)
        argv = template["argv"]
        if argv[0] == "strace":
            argv = argv[argv.index("-o") + 2 :]
        if argv[-1] != template["source"]:
            raise ValueError(argv)
        argv = [*argv[:-1], str(source)]
        env = dict(
            os.environ,
            PATH=str(env_root / "shims") + ":" + os.environ["PATH"],
            SESSION_DIR=str(tmp / "streams"),
            SOLVER_BINARIES=json.dumps(template["solvers"]),
        )
        if app == "Verus":
            env.update(
                VERUS_Z3_PATH=str(env_root / "shims/z3"),
                RUSTUP_HOME=str(env_root / "tools/rust"),
            )
        if app == "Rosette":
            env["PLTADDONDIR"] = str(env_root / "tools/racket/addon")
        with (tmp / "client.log").open("wb") as log:
            proc = subprocess.Popen(
                [
                    "strace",
                    "--seccomp-bpf",
                    "-qq",
                    "-f",
                    "-e",
                    "trace=exit,exit_group",
                    "-o",
                    tmp / "exits.log",
                    *argv,
                ],
                env=env,
                cwd=tmp,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            try:
                rc = proc.wait(timeout=240)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                rc = 124
        ok = rc == 0 or (app == "OpenJML" and rc == 6) or (app == "Dafny" and rc == 4)
        log = (tmp / "client.log").read_bytes()[-2000:].decode(errors="replace")
        if not ok:
            excluded["client error or timeout"] += 1
        for start in sorted(tmp.glob("streams/z3-*/start.json")) if ok else []:
            folder = start.parent
            cmd = read(start)["argv"]
            if cmd[0] != template["solvers"]["z3"] or set(cmd[1:]) - ds.ARGS:
                excluded["unclassified solver invocation"] += 1
                continue
            if not all((folder / n).exists() for n in ("commands.smt2", "replies.txt")):
                excluded["missing wire stream"] += 1
                continue
            data = (folder / "commands.smt2").read_bytes()
            reply = (folder / "replies.txt").read_bytes()
            expected = [a.decode() for a in ds.ANS.findall(reply)]
            if len(expected) < 2 or ds.ERROR.search(reply):
                excluded["fewer than two replies or diagnostic"] += 1
                continue
            try:
                checks, _ = inspect_stream(data)
                if checks != len(expected):
                    raise ValueError("unanswered check")
                default, opts = ds.strip_search(data)
            except (ValueError, UnicodeDecodeError) as err:
                excluded[str(err)[:160]] += 1
                continue
            for opt in opts:
                if opt["role"] == "search":
                    opt["engine_default"] = defaults.get(ds.norm(opt["key"][1:]))
                    opt["matches_engine_default"] = ds.equivalent(
                        opt["value"], opt["engine_default"]
                    )
            if ds.treatment(opts) != "explicit nondefault":
                excluded[ds.treatment(opts)] += 1
                continue
            digest = ds.sha(data)
            sid = ds.sha(
                json.dumps(
                    [app, identifier, binary["binary_sha256"], cmd[1:], digest]
                ).encode()
            )[:24]
            if any(r["id"] == sid for r in records):
                excluded["duplicate stream within source"] += 1
                continue
            try:
                replay = subprocess.run(
                    cmd, input=data, capture_output=True, timeout=90
                )
            except subprocess.TimeoutExpired:
                excluded["shipped replay timeout"] += 1
                continue
            if (
                replay.returncode
                or ds.ERROR.search(replay.stdout + replay.stderr)
                or ds.ANS.findall(replay.stdout) != ds.ANS.findall(reply)
            ):
                excluded["shipped replay failed"] += 1
                continue
            for digest_, raw in [(digest, data), (ds.sha(default), default)]:
                target = dest / (digest_ + ".smt2.gz")
                if not target.exists():
                    ds.write(target, gzip.compress(raw, mtime=0))
            records.append(
                dict(
                    id=sid,
                    app=app,
                    case=src["source"],
                    group=app + "/" + src["source"],
                    source_sha256=src["sha256"],
                    shipped_sha256=digest,
                    default_sha256=ds.sha(default),
                    solver=binary,
                    argv=cmd[1:],
                    options=opts,
                    checks=len(expected),
                    expected=expected,
                    has_search_override=True,
                )
            )
        ds.dump(
            dest / "case.json",
            dict(**src, app=app, client_rc=rc, excluded=excluded, records=records),
        )
        (dest / "tail.log").write_text(log)
    print(app, source.name, "rc", rc, "admitted", len(records), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["plan", "capture"])
    parser.add_argument("root", type=Path)
    parser.add_argument("work", type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    if args.stage == "plan":
        if (work / "sources.json").exists():
            raise FileExistsError("Source selection already frozen")
        plan(root, work)
        return
    env_root = root / "app-sessions"
    old = read(env_root / "bundle/manifest.json")
    selected = read(work / "sources.json")
    ds.OUT = work
    jobs = []
    engines = {}
    for app, group in selected.items():
        if app == "Kind 2":
            continue
        template = next(
            r for r in old["cases"] if r["app"] == app and r["accepted_client_outcome"]
        )
        exe = template["solvers"]["z3"]
        if exe not in engines:
            engines[exe] = ds.engine(exe)
        jobs.append([(app, s, template, env_root, work, *engines[exe]) for s in group])
    import itertools

    ordered = [j for batch in itertools.zip_longest(*jobs) for j in batch if j]
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda j: collect(*j), ordered))
    ds.dump(
        work / "solvers.json", {e[0]["binary_sha256"]: p for p, e in engines.items()}
    )
    print("Z3 acquisition complete", flush=True)


if __name__ == "__main__":
    main()
