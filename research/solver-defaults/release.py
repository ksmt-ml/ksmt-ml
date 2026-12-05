"""Publish measured sessions as reference and tuner-only tarballs without redistributing solver binaries."""
import argparse
import gzip
import io
import json
from pathlib import Path
import re
import tarfile

from dataset import sha, TOKEN, strip_search

def as_json(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2)+'\n').encode()

def bundle(path, files):
    with path.open('wb') as stream, gzip.GzipFile(fileobj=stream,mode='wb',mtime=0,filename='') as gz, tarfile.open(fileobj=gz,mode='w') as archive:
        for name,value in sorted(files.items()):
            data=value if isinstance(value,bytes) else value.read_bytes()
            info=tarfile.TarInfo(name)
            info.size=len(data)
            archive.addfile(info,io.BytesIO(data))

def blind(sessions, inputs):
    parents={}
    def root(key):
        parents.setdefault(key,key)
        while key!=parents[key]:
            parents[key]=parents[parents[key]]
            key=parents[key]
        return key
    files={}
    records=[]
    for r in sessions:
        raw=gzip.decompress(inputs[r['default_sha256']].read_bytes())
        clean=TOKEN.sub(lambda m:b'' if m[0].startswith(b';') else m[0],raw)
        assert not any(o['role']=='search' for o in strip_search(clean)[1])
        digest=sha(clean)
        key='w:'+r['group']
        for k in ('s:'+r['source_sha256'],'d:'+digest):parents[root(k)]=root(key)
        name='inputs/'+digest+'.smt2.gz'
        files[name]=gzip.compress(clean,mtime=0)
        records.append(dict(id=r['id'],group=key,input=name,engine_sha256=r['solver']['binary_sha256'],
                            version=r['solver']['version'][0],argv=r['argv'],checks=r['checks']))
    for r in records:r['group']=sha(root(r['group']).encode())[:20]
    files['manifest.json']=as_json(records)
    return files

def export(data, out):
    out.mkdir(parents=True,exist_ok=True)
    records=json.loads((data/'sessions.json').read_bytes())
    inputs={}
    files={}
    for r in records:
        r['solver'].pop('executable',None)
        for arm in ('default','shipped'):
            h=r[arm+'_sha256']
            p=data/'inputs'/(h+'.smt2.gz')
            if sha(gzip.decompress(p.read_bytes()))!=h:raise ValueError(p)
            inputs[h]=p
        p=data/'blocks'/(r['id']+'.json')
        files['data/blocks/'+p.name]=p
    files['data/sessions.json']=as_json(records)
    for p in inputs.values():files['data/inputs/'+p.name]=p
    for name in ['host.json','provenance.json','summary.json','session-scores.csv','application-scores.csv','excluded.json','observations.json',
                 'tsa/manifest.json','tsa/scores.csv','tsa/rows.json']:
        files['data/'+name]=data/name
    for folder in ('notices','engine-defaults','tsa/boc'):
        for p in (data/folder).rglob('*'):
            if p.is_file():files['data/'+p.relative_to(data).as_posix()]=p
    cases=json.loads((data/'capture-cases.json').read_bytes())
    for c in cases:
        for key in ('argv','source','solvers'):
            # Preserve the acquisition recipe and dependency layout without requiring the original home directory.
            c[key]=json.loads(re.sub(r'/(?:home|Users)/[^/"\s]+/Dev/cvc5-ai-pilot/',r'{campaign}/',json.dumps(c[key])))
    files['data/capture-cases.json']=as_json(cases)
    checks=[]
    for k,v in sorted(files.items()):checks.append(sha(v if isinstance(v,bytes) else v.read_bytes())+'  '+k)
    files['SHA256SUMS']=('\n'.join(checks)+'\n').encode()
    bundle(out/'reference-dataset.tar.gz',files)
    bundle(out/'tuner-inputs.tar.gz',blind(records,inputs))

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('data',type=Path)
    p.add_argument('out',type=Path)
    args=p.parse_args()
    export(args.data,args.out)
