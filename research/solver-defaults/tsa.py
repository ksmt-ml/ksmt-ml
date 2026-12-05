"""Supplemental live TSA comparisons, separate from fixed-input solver timing."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import binascii, collections, hashlib, json, os, re, shutil, subprocess as sp, time
from dataset import HERE,OUT,dump,load,sha
def prepare():
    src=TSA_SRC/'tsa-core/src/main/kotlin/org/usvm/machine/TvmComponents.kt'
    manifest=load(FIXTURES/'manifest.json')
    if sha(JAR.read_bytes())!=manifest['jar_sha256'] or sha(src.read_bytes())!=manifest['component_sha256']:
        raise ValueError('TSA release JAR or source checksum differs from the original build')
    orig=src.read_text()
    source=orig.replace('regularSolver = bvSolver,','regularSolver = Meter("yices", bvSolver),').replace('                        intSolver,','                        Meter("z3", intSolver),')
    assert source.count('Meter(')==2
    first=source.index('        val bvSolver =')
    end=source.index('        val solver =',first)
    region=source[first:end]
    assert region.count('optimizeForTheories(')==2 and region.count('setBoolParameter(')+region.count('setIntParameter(')==8
    bare=source[:first]+'''        val bvSolver = KYicesSolver(ctx)
        val intSolver = KZ3Solver(ctx)

'''+source[end:]
    for kind,body in [('default',bare),('shipped',source)]:
        sub=D/'build'/kind
        sub.mkdir(parents=True,exist_ok=True)
        (sub/'TvmComponents.kt').write_text(body)
        shutil.copyfile(HERE/'Meter.kt',sub/'Meter.kt')
        sp.run(['kotlinc','-no-stdlib','-no-reflect','-jvm-target','17','-cp',JAR,'-Xfriend-paths='+str(JAR),'Meter.kt','TvmComponents.kt','-d','overlay'],cwd=sub,check=True)
    for case,info in manifest['cases'].items():
        source=FIXTURES/'boc'/(case+'.boc')
        if sha(source.read_bytes())!=info['boc_sha256']:raise ValueError(case)
        (D/'boc').mkdir(exist_ok=True)
        shutil.copyfile(source,D/'boc'/source.name)
    dump(D/'manifest.json',manifest)
def measure(case,method,arm,rep,pos,cpu):
    directory=D/'observations'/case/f'{rep}-{arm}';directory.mkdir(parents=True,exist_ok=True)
    if (directory/'row.json').exists():return load(directory/'row.json')
    cp=str(JAR) if arm=='release' else f'{D}/build/{arm}/overlay:{JAR}'
    cmd=['taskset','-c',str(cpu),'java','-Xmx1500m','-XX:+UseSerialGC','-XX:ActiveProcessorCount=1','-cp',cp,'org.ton.MainKt','boc','--input',str(D/'boc'/(case+'.boc')),'--method',str(65536|binascii.crc_hqx(method.encode(),0)),'--output',str(directory/'result.sarif')]
    start=time.monotonic()
    with (directory/'log.txt').open('wb') as out:
        try: rc=sp.run(cmd,stdout=out,stderr=sp.STDOUT,timeout=100).returncode
        except sp.TimeoutExpired:rc=124
    wall=time.monotonic()-start
    log=(directory/'log.txt').read_text(errors='replace')
    covers=re.findall(r'Coverage: ([\d.]+), transitive coverage: ([\d.]+), main method coverage: ([\d.]+)',log)
    meters={}
    for layer,ns,counts in re.findall(r'^METER (\w+) (\d+) ([^\r\n]*)',log,re.M):
        m=meters.setdefault(layer,{'ns':0,'status_and_timeout':{}})
        m['ns']+=int(ns)
        for part in filter(None,counts.split(',')):
            k,v=part.split('=');m['status_and_timeout'][k]=m['status_and_timeout'].get(k,0)+int(v)
    findings=[]
    dest=directory/'result.sarif'
    if dest.exists():
        for run in load(dest)['runs']:
            for item in run.get('results',[]):
                locations=[ll.get('properties',{}).get('position',{}) for loc in item.get('locations',[]) for ll in loc.get('logicalLocations',[])]
                findings.append([item.get('ruleId'),item.get('message',{}).get('text'),locations])
    row=dict(case=case,arm=arm,repeat=rep,position=pos,cpu=cpu,wall_s=wall,rc=rc,ok=rc==0 and bool(covers) and dest.exists() and (arm=='release' or set(meters)=={'yices','z3'}),coverage=covers,findings=sorted(findings,key=str),meters=meters)
    dump(directory/'row.json',row);return row
def run():
    prepare();cases=list(load(D/'manifest.json')['cases'].items())
    def lane(idx):
        cpu=CPUS[idx];rows=[]
        for i in range(idx,len(cases),len(CPUS)):
            case,m=cases[i];method=m['getter']
            rows.append(measure(case,method,'release',-1,0,cpu))
            for rep in range(4):
                order=['default','shipped'] if (rep+i)%2==0 else ['shipped','default']
                for pos,arm in enumerate(order):rows.append(measure(case,method,arm,rep,pos,cpu))
        return rows
    with ThreadPoolExecutor(max_workers=len(CPUS)) as pool:
        dump(D/'rows.json',[r for bucket in pool.map(lane,range(len(CPUS))) for r in bucket])
if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('fixtures','jar','source','out'):parser.add_argument('--'+name,required=True,type=Path)
    parser.add_argument('--cpus',type=int,nargs='+',required=True)
    args=parser.parse_args()
    FIXTURES,JAR,TSA_SRC,D=(p.resolve() for p in (args.fixtures,args.jar,args.source,args.out))
    D.mkdir(parents=True,exist_ok=False)
    CPUS=args.cpus
    run()
