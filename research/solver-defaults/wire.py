#!/usr/bin/python3
"""Mirror an application's real stdio solver, preserving byte streams and receipt times."""
import json, os, subprocess, sys, threading, time
from pathlib import Path
name = Path(sys.argv[0]).name
real = json.loads(os.environ["SOLVER_BINARIES"])[name]
dest = Path(os.environ["SESSION_DIR"]) / (name + "-" + str(os.getpid()))
dest.mkdir(parents=True)
args = [real, *sys.argv[1:]]
solver = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
(dest / "start.json").write_text(json.dumps(dict(argv=args, started_ns=time.time_ns(),child_pid=solver.pid)))
def tee(source, target, label):
    with (dest/label).open("wb", buffering=0) as capture, (dest/(label+".times")).open("w", buffering=1) as times:
        offset = 0
        while chunk := os.read(source,65536):
            capture.write(chunk)
            offset += len(chunk)
            times.write(f"{time.monotonic_ns()} {offset}\n")
            view = memoryview(chunk)
            while view:
                try: view = view[os.write(target,view):]
                except BrokenPipeError: return
def upstream():
    try: tee(0,solver.stdin.fileno(),"commands.smt2")
    finally: solver.stdin.close()
thread = threading.Thread(target=upstream,daemon=True)
thread.start()
tee(solver.stdout.fileno(),1,"replies.txt")
rc = solver.wait()
(dest/"end.json").write_text(json.dumps(dict(returncode=rc,ended_ns=time.time_ns())))
sys.exit(rc)
