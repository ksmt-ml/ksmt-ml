"""Measure cvc5 on complete, reproducible incremental Kind 2 streams."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import gzip

import json
import os
from pathlib import Path
import platform
import random
import signal
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from dataset import ANS, ERROR, TOKEN, dump, sha

PLAN = json.loads((HERE / "protocol.json").read_text())
CHECKS = {b"check-sat", b"check-sat-assuming"}


def inspect_stream(data):
    depth = 0
    head = None
    opts = []
    counts = Counter()
    for token in TOKEN.finditer(data):
        t = token[0]
        if t.startswith(b";"):
            continue
        if t == b"(":
            depth += 1
            if depth == 1:
                head = None
        elif t == b")":
            depth -= 1
            if depth < 0:
                raise ValueError("extra closing parenthesis")
        elif depth == 1:
            if head is None:
                head = t
                counts[t] += 1
            elif head == b"set-option":
                opts.append(t.decode())
                head = b"option read"
    if depth:
        raise ValueError("partial command")
    return sum(counts[k] for k in CHECKS), opts


def trial(exe, flags, data):
    start = time.perf_counter_ns()
    try:
        p = subprocess.run(
            [exe, *flags],
            input=data,
            capture_output=True,
            timeout=PLAN["replay_wall_seconds"],
        )
        rc, stdout, stderr = p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired as e:
        rc, stdout, stderr = 124, e.stdout or b"", e.stderr or b""
    wall = (time.perf_counter_ns() - start) / 1e9
    return dict(
        rc=rc,
        wall_s=wall,
        answers=[x.decode() for x in ANS.findall(stdout)],
        diagnostic=bool(ERROR.search(stdout) or ERROR.search(stderr)),
    )


def capture_model(args, source, sessions):
    pending = []
    rejected = Counter()
    with tempfile.TemporaryDirectory() as work:
        d = Path(work)
        proxy = d / "cvc5"
        proxy.symlink_to(HERE.parent / "wire.py")
        env = dict(
            os.environ,
            SOLVER_BINARIES=json.dumps({"cvc5": str(args.solver)}),
            SESSION_DIR=str(d / "streams"),
        )
        cmd = [
            "strace",
            "-qq",
            "-f",
            "-e",
            "trace=exit,exit_group",
            "-o",
            d / "exits.log",
            args.kind2,
            "--smt_solver",
            "cvc5",
            "--cvc5_bin",
            proxy,
            "--timeout_wall",
            str(PLAN["capture_wall_seconds"]),
            "--output_dir",
            d / "out",
            source,
        ]
        with (d / "client.log").open("wb") as log:
            proc = subprocess.Popen(
                cmd,
                cwd=d,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            try:
                rc = proc.wait(timeout=PLAN["capture_wall_seconds"] + 10)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                rc = 124
        for start in sorted(d.glob("streams/*/start.json")):
            folder = start.parent
            flags = json.loads(start.read_bytes())["argv"][1:]
            if (
                not (folder / "commands.smt2").exists()
                or not (folder / "replies.txt").exists()
            ):
                rejected["no stream"] += 1
                continue
            data = (folder / "commands.smt2").read_bytes()
            reply = (folder / "replies.txt").read_bytes()
            expected = [x.decode() for x in ANS.findall(reply)]
            if rc not in (0, 30, 40) or len(expected) < 2 or ERROR.search(reply):
                rejected["client failure, fewer than two answers, or diagnostic"] += 1
                continue
            try:
                checks, opts = inspect_stream(data)
            except ValueError:
                rejected["partial stream"] += 1
                continue
            if checks != len(expected):
                rejected["unanswered check"] += 1
                continue
            default_flags = [f for f in flags if f not in PLAN["search_flags"]]
            if len(flags) == len(default_flags):
                rejected["no setting changed"] += 1
                continue
            if any(
                f not in ("--lang=smt2", "--incremental")
                and not f.startswith("--tlimit=")
                for f in default_flags
            ):
                raise ValueError(f"Unclassified Kind 2 argument: {default_flags}")
            if set(opts) & {":" + f[2:].split("=")[0] for f in PLAN["search_flags"]}:
                raise ValueError("SMT stream overrides the command-line treatment")
            sid = sha(json.dumps(flags).encode() + b"\0" + data)
            if sid in sessions:
                if sessions[sid]["expected"] != expected:
                    raise ValueError("Conflicting capture for identical session")
                sessions[sid]["models"] = sorted(
                    set(sessions[sid]["models"]) | {source.name}
                )
                rejected["duplicate stream"] += 1
                continue
            check = trial(args.solver, flags, data)
            if check["rc"] or check["diagnostic"] or check["answers"] != expected:
                rejected["shipped replay failed admission"] += 1
                continue
            digest = sha(data)
            (args.out / "inputs" / (digest + ".smt2.gz")).write_bytes(
                gzip.compress(data, mtime=0)
            )
            sessions[sid] = dict(
                id=sid,
                models=[source.name],
                input=digest,
                shipped=flags,
                default=default_flags,
                expected=expected,
                stream_options=sorted(set(opts)),
            )
            pending.append(sid)
    return dict(
        source=str(source.relative_to(args.source)),
        sha256=sha(source.read_bytes()),
        rc=rc,
        new_sessions=len(pending),
        excluded=dict(rejected),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("kind2", "solver", "source", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--cpus", type=int, nargs="+", required=True)
    args = parser.parse_args()
    for key in ("kind2", "solver", "source", "out"):
        setattr(args, key, getattr(args, key).resolve())
    revision = subprocess.check_output(
        ["git", "-C", args.source, "rev-parse", "HEAD"], text=True
    ).strip()
    if revision != PLAN["kind2_revision"]:
        raise ValueError("Unexpected Kind 2 source revision")
    cpus = args.cpus
    if len(set(cpus)) != len(cpus) or not set(cpus) <= os.sched_getaffinity(0):
        raise ValueError("Invalid CPU allocation")
    sources = [args.source / name for name in PLAN["models"]]
    if not all(p.is_file() for p in sources):
        raise FileNotFoundError([str(p) for p in sources if not p.is_file()])
    versions = [
        subprocess.check_output([p, "--version"], text=True).splitlines()[0]
        for p in (args.kind2, args.solver)
    ]
    if (
        PLAN["kind2_version"] not in versions[0]
        or PLAN["cvc5_version"] not in versions[1]
    ):
        raise ValueError(versions)
    # Query the actual binaries instead of inferring their default values from option names.
    keys = [f[2:].split("=")[0] for f in PLAN["search_flags"]]
    query = "".join(f"(get-option :{key})\n" for key in keys).encode()
    defaults = (
        subprocess.check_output([args.solver, "--lang=smt2"], input=query)
        .decode()
        .splitlines()
    )
    if len(defaults) != len(keys):
        raise ValueError(defaults)
    args.out.mkdir(parents=True, exist_ok=False)
    (args.out / "inputs").mkdir()
    sessions = {}
    captures = []
    for source in sources:
        capture = capture_model(args, source, sessions)
        captures.append(capture)
        print(source.name, capture["new_sessions"], capture["rc"], flush=True)
    dump(
        args.out / "manifest.json",
        dict(
            versions=versions,
            source_revision=revision,
            default_values=dict(zip(keys, defaults)),
            binary_hashes=[sha(p.read_bytes()) for p in (args.kind2, args.solver)],
            host=platform.platform(),
            cpus=cpus,
            captures=captures,
            sessions=list(sessions.values()),
        ),
    )
    if not sessions:
        raise ValueError("No admitted incremental sessions")
    jobs = sorted(sessions)
    random.Random(PLAN["seed"]).shuffle(jobs)

    def lane(idx):
        cpu = cpus[idx]
        os.sched_setaffinity(0, {cpu})
        rows = []
        for sid in jobs[idx :: len(cpus)]:
            s = sessions[sid]
            data = gzip.decompress(
                (args.out / "inputs" / (s["input"] + ".smt2.gz")).read_bytes()
            )
            assert sha(data) == s["input"]
            first = int(sid, 16) % 2
            for rep in range(PLAN["pairs"]):
                arms = (
                    ["shipped", "default"]
                    if (rep + first) % 2
                    else ["default", "shipped"]
                )
                for pos, arm in enumerate(arms):
                    r = trial(args.solver, s[arm], data)
                    r.update(id=sid, repeat=rep, position=pos, arm=arm, cpu=cpu)
                    rows.append(r)
        return rows

    with ThreadPoolExecutor(len(cpus)) as pool:
        dump(
            args.out / "observations.json",
            [row for rows in pool.map(lane, range(len(cpus))) for row in rows],
        )


if __name__ == "__main__":
    main()
