"""Run an application against a recording solver and admit reproducible multi-check sessions."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from dataset import ANS, ERROR, dump, sha

def capture(args):
    dest = args.bundle.resolve()
    dest.mkdir(parents=True, exist_ok=False)
    exe = args.solver.resolve(strict=True)
    bindir = dest / 'bin'
    bindir.mkdir()
    shim = bindir / args.solver_name
    shim.symlink_to(Path(__file__).with_name('wire.py').resolve())
    env = dict(os.environ, PATH=str(bindir) + os.pathsep + os.environ['PATH'],
               SOLVER_BINARIES=json.dumps({args.solver_name: str(exe)}),
               SESSION_DIR=str(dest / 'sessions'))
    command = [str(shim) if v == '{solver}' else v for v in args.application]
    if command[:1] == ['--']:
        command = command[1:]
    result = subprocess.run(command, env=env)
    source_hash = hashlib.sha256(args.source.read_bytes()).hexdigest()
    group = args.app + '/' + args.source.name
    rows = []
    for path in sorted(dest.glob('sessions/*/commands.smt2')):
        folder = path.parent
        data = path.read_bytes()
        reply = (folder / 'replies.txt').read_bytes()
        expected = [s.decode() for s in ANS.findall(reply)]
        argv = json.loads((folder / 'start.json').read_text())['argv']
        end = folder / 'end.json'
        admitted = (result.returncode == 0 and end.exists() and
                    json.loads(end.read_text())['returncode'] == 0 and
                    len(expected) >= 2 and not ERROR.search(reply))
        if admitted:
            try:
                check = subprocess.run(argv, input=data, capture_output=True, timeout=90)
                admitted = (check.returncode == 0 and ANS.findall(reply) == ANS.findall(check.stdout)
                            and not ERROR.search(check.stdout + check.stderr))
            except subprocess.TimeoutExpired:
                admitted = False
        from dataset import strip_search
        options = strip_search(data)[1] if admitted else []
        rows.append(dict(app=args.app, case=args.source.stem, mode='wire',
                         path=str(path.relative_to(dest)), sha256=sha(data), source_sha256=source_hash,
                         solver_argv=argv, workload_group=group, checks=len(expected), expected=expected,
                         ops={'set-option':len(options)}, included=admitted))
    dump(dest / 'manifest.json', dict(sessions=rows, cases=[dict(app=args.app,case=args.source.stem,
         source=args.source.name,sha256=source_hash)], revisions={args.app:{'revision':args.revision}}))
    return 0 if any(r['included'] for r in rows) else 1

if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--bundle',required=True,type=Path)
    p.add_argument('--app',required=True)
    p.add_argument('--source',required=True,type=Path)
    p.add_argument('--revision',required=True)
    p.add_argument('--solver',required=True,type=Path)
    p.add_argument('--solver-name',choices=['z3','cvc5','yices-smt2'],default='z3')
    p.add_argument('application',nargs=argparse.REMAINDER)
    sys.exit(capture(p.parse_args()))
