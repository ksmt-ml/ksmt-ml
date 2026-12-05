"""Build and measure paired, full-session replays of captured application SMT inputs."""
from pathlib import Path
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import argparse, gzip, hashlib, json, os, random, re, subprocess, time

HERE = Path(__file__).resolve().parent
OUT = Path('data')
SEARCH = set('auto_config smt.mbqi smt.arith.solver smt.case_split smt.delay_units smt.qi.eager_threshold pi.decompose_patterns rewriter.enable_der rewriter.sort_disjunctions smt.arith.nl.grobner_expand_terms smt.random_seed smt.relevancy smt.mbqi.max_iterations smt.qi.max_multi_patterns combined_solver.ignore_solver1 pi.enabled smt.arith.nl'.split())
KEEP = set('model.compact model.v2 pp.bv_literals print_success rlimit timeout model.completion model_evaluator.completion produce_models type_check global_decls model produce_unsat_assumptions produce_unsat_cores encoding model.partial'.split())
# Token boundaries are SMT-LIB boundaries. Never edit text inside comments, strings, or quoted symbols.
TOKEN = re.compile(rb';[^\n]*|"(?:[^"]|"")*"|\|[^|]*\||[()]|[^\s();"|]+')
ANS = re.compile(rb'(?m)^\s*(sat|unsat|unknown)\s*$')
ERROR = re.compile(rb'(?im)^\s*(?:\(error\b|error:|parse error|unsupported\s*$)')
ARGS = {'-in','-smt2','SMTLIB2_COMPLIANT=true','WARNING=false','-t:300000','--incremental','-q','--produce-models','--print-success','--lang','smt2.6','--strings-alpha-card=65536','--arrays-exp'}
def sha(data): return hashlib.sha256(data).hexdigest()
def write(path,content):
    path.parent.mkdir(parents=True,exist_ok=True)
    part=path.with_suffix(path.suffix+'.tmp')
    part.write_bytes(content)
    part.replace(path)
def dump(path,obj): write(path,(json.dumps(obj,indent=2,ensure_ascii=False)+'\n').encode())
def load(path): return json.loads(path.read_bytes())
def norm(word): return word.lower().replace('-','_')
def strip_search(data):
    depth=0; start=0; head=None; parts=[]; cuts=[]; found=[]
    for m in TOKEN.finditer(data):
        t=m[0]
        if t.startswith(b';'):continue
        if t==b'(':
            if depth==0: start=m.start();head=None;parts=[]
            depth+=1
        elif t==b')':
            depth-=1
            if depth<0: raise ValueError('unmatched close')
            if depth==0 and head==b'set-option':
                if len(parts)!=2: raise ValueError(parts)
                k,v=(s.decode() for s in parts)
                key=norm(k.removeprefix(':'))
                if key not in SEARCH|KEEP: raise ValueError('unclassified '+k)
                found.append(dict(key=k,value=v,role='search' if key in SEARCH else 'retained'))
                if key in SEARCH: cuts.append((start,m.end()))
        elif depth==1:
            if head is None: head=t
            elif head==b'set-option':parts.append(t)
    if depth:raise ValueError('incomplete input')
    chunks=[];pos=0
    for a,b in cuts: chunks.append(data[pos:a]);pos=b
    return b''.join([*chunks,data[pos:]]),found
def engine(command):
    exe=Path(command).resolve()
    version=subprocess.run([exe,'--version'],capture_output=True,timeout=15)
    txt=(version.stdout or version.stderr).decode(errors='replace').strip().splitlines()[:3]
    digest=sha(exe.read_bytes())
    defaults={}
    if 'z3' in exe.name or any('Z3 version' in l for l in txt):
        proc=subprocess.run([exe,'-p'],capture_output=True,timeout=15,check=True)
        module=''
        for line in proc.stdout.decode(errors='replace').splitlines():
            if line.startswith('[module] '):module=line[9:].split(',')[0].strip()
            m=re.match(r'\s+([^ ]+) \([^)]*\) \(default: (.*?)\)\s*$',line)
            if m:defaults[norm((module+'.' if module else '')+m[1])]=m[2]
        write(OUT/'engine-defaults'/(digest+'.txt'),proc.stdout)
    return dict(binary_sha256=digest,version=txt),defaults
def equivalent(v,d):
    if d is None:return None
    if v.lower()==d.lower():return True
    try:return float(v)==float(d)
    except ValueError:return False
DEFAULT_RESTATEMENT = 'restates printed default'

def treatment(options):
    search=[o for o in options if o['role']=='search']
    if not search:return 'identical input'
    if any(o['matches_engine_default'] is False for o in search):return 'explicit nondefault'
    return 'unresolved' if any(o['matches_engine_default'] is None for o in search) else DEFAULT_RESTATEMENT

def prepare(bundle):
    source=load(bundle/'manifest.json')
    manifest=[]; inventory=[]; engines={}
    for r in source['sessions']:
        if not r['included']:continue
        if r['mode']!='wire':
            inventory.append({k:r.get(k) for k in ['app','case','mode','path','checks','workload_group']})
            continue
        path=bundle/r['path'];data=path.read_bytes()
        assert sha(data)==r['sha256']
        cmd=r['solver_argv']
        if set(cmd[1:])-ARGS:raise ValueError(cmd)
        if cmd[0] not in engines:engines[cmd[0]]=engine(cmd[0])
        info,defs=engines[cmd[0]]
        default,opts=strip_search(data)
        assert len(opts)==r['ops'].get('set-option',0)
        assert strip_search(default)[0]==default
        for o in opts:
            if o['role']=='search':
                o['engine_default']=defs.get(norm(o['key'][1:]))
                o['matches_engine_default']=equivalent(o['value'],o['engine_default'])
        if treatment(opts)==DEFAULT_RESTATEMENT:
            entry={k:r.get(k) for k in ['app','case','mode','path','checks','workload_group']}
            inventory.append(dict(entry,reason=DEFAULT_RESTATEMENT))
            continue
        sid=sha(r['path'].encode())[:20]
        for buf in (data,default):
            store=OUT/'inputs'/(sha(buf)+'.smt2.gz')
            if not store.exists():write(store,gzip.compress(buf,mtime=0))
        manifest.append(dict(id=sid,app=r['app'],case=r['case'],group=r['workload_group'],capture=r['path'],source_sha256=r['source_sha256'],
                        default_sha256=sha(default),shipped_sha256=sha(data),solver=info,argv=cmd[1:],options=opts,
                        checks=r['checks'],expected=r['expected'],has_search_override=default!=data))
    assert len({r['id'] for r in manifest})==len(manifest)
    used={(r['app'],r['case']) for r in manifest}
    dump(OUT/'capture-cases.json',[c for c in source['cases'] if (c['app'],c['case']) in used])
    dump(OUT/'sessions.json',manifest);dump(OUT/'excluded.json',inventory)
    dump(OUT/'provenance.json',{'source_manifest_sha256':sha((bundle/'manifest.json').read_bytes()),'source_revisions':source['revisions'],'watchdog_seconds':90,'repetitions':4})
    print('Prepared',len(manifest),'wire sessions;',sum(r['has_search_override'] for r in manifest),'with explicit search options',flush=True)
def measure(r,arm,data,repeat,position,cpu,exe):
    cmd=[exe,*r['argv']]
    start=time.monotonic_ns()
    proc=subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    timeout=False
    try:out,err=proc.communicate(data,timeout=90)
    except subprocess.TimeoutExpired:
        timeout=True;proc.kill();out,err=proc.communicate()
    wall=(time.monotonic_ns()-start)/1e9
    answers=[a.decode() for a in ANS.findall(out)]
    exp=r['expected']
    diagnostic=bool(ERROR.search(out) or ERROR.search(err))
    mismatch=sum(a!=b and 'unknown' not in (a,b) for a,b in zip(answers,exp))
    status=('watchdog' if timeout else 'solver_error' if proc.returncode or diagnostic else 'incomplete' if len(answers)!=len(exp) else 'conflict' if mismatch else 'unknown_changed' if answers!=exp else 'match')
    return dict(id=r['id'],app=r['app'],group=r['group'],arm=arm,repeat=repeat,order=position,cpu=cpu,wall_s=wall,
                status=status,rc=proc.returncode,diagnostic=diagnostic,answers=answers,unknown=answers.count('unknown'),conflicts=mismatch,
                stderr_sample=err[:400].decode(errors='replace'),stdout_sha256=sha(out),stderr_sha256=sha(err))
def run(solver_map, cpus, selected):
    manifest=load(OUT/'sessions.json')
    jobs=[r for r in manifest if not selected or r['id'] in selected]
    unknown=set(selected)-{r['id'] for r in jobs}
    if unknown:raise ValueError(f'Unknown session IDs: {sorted(unknown)}')
    binaries=load(solver_map)
    for digest in {r['solver']['binary_sha256'] for r in jobs}:
        exe=Path(binaries[digest]).resolve()
        if sha(exe.read_bytes())!=digest:raise ValueError(f'Solver checksum mismatch: {exe}')
        binaries[digest]=str(exe)
    if not cpus or not set(cpus)<=os.sched_getaffinity(0) or len(set(cpus))!=len(cpus):
        raise ValueError('Specify distinct CPUs available to this Linux process')
    random.Random(120526).shuffle(jobs)
    def lane(idx):
        cpu=cpus[idx];os.sched_setaffinity(0,{cpu})
        for r in jobs[idx::len(cpus)]:
            dest=OUT/'fresh-blocks'/(r['id']+'.json')
            if dest.exists():raise FileExistsError(f'Fresh result already exists: {dest}')
            bufs={a:gzip.decompress((OUT/'inputs'/(r[a+'_sha256']+'.smt2.gz')).read_bytes()) for a in ['default','shipped']}
            offset=int(r['id'],16)%2
            result=[]
            for rep in range(4):
                order=['default','shipped'] if (rep+offset)%2==0 else ['shipped','default']
                for i,arm in enumerate(order):
                    result.append(measure(r,arm,bufs[arm],rep,i,cpu,binaries[r['solver']['binary_sha256']]))
            dump(dest,result)
        print('Completed lane',cpu,flush=True)
    with ThreadPoolExecutor(max_workers=len(cpus)) as pool:list(pool.map(lane,range(len(cpus))))
if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data',type=Path,default=Path('data'))
    commands=parser.add_subparsers(dest='command',required=True)
    commands.add_parser('prepare').add_argument('bundle',type=Path)
    replay=commands.add_parser('replay')
    replay.add_argument('solver_map',type=Path)
    replay.add_argument('--cpus',type=int,nargs='+',required=True)
    replay.add_argument('--session',action='append',default=[])
    args=parser.parse_args()
    OUT=args.data
    if args.command=='prepare':prepare(args.bundle)
    else:run(args.solver_map,args.cpus,args.session)
