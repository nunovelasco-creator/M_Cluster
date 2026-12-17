#!/usr/bin/env python3
"""Qualify a pinned upstream snapshot and a branding-only adaptation; never publish from this script."""
import hashlib, json, os, pathlib, re, shutil, subprocess, sys, tarfile, tempfile
P=pathlib.Path
ROOT=P.cwd()
C=json.loads((ROOT/'upstream.json').read_text())
UP=P(os.environ['UPSTREAM_DIR'])
OUT=P(os.environ['QUALIFY_DIR'])
SNAP=OUT/'snapshot'
APP=P('apps/cluster_themes')
MANAGED=[APP,P('shared'),P('kit'),P('bench'),P('docs/images'),P('docs/DEVELOPING.md'),P('mgu-repo.json'),P('LICENSE.upstream'),P('UPSTREAM_README.md')]
SOURCE_PATHS=[str(p) for p in MANAGED[:-2]]+['LICENSE','README.md']
def run(*a, cwd=ROOT, **kw):
    return subprocess.run(a,cwd=cwd,check=True,**kw)
def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()
def inventory(root):
    d={}
    for rel in MANAGED:
        q=root/rel
        if not q.exists(): continue
        for p in ([q] if q.is_file() else q.rglob('*')):
            if p.is_symlink(): raise ValueError(f'Symlink blocked: {p}')
            if p.is_file(): d[str(p.relative_to(root))]=digest(p)
    return d
def version(s):
    if not re.fullmatch(r'\d+\.\d+\.\d+',s): raise ValueError('Invalid version '+s)
    return tuple(map(int,s.split('.')))
def save(p,obj):
    p.write_text(json.dumps(obj,indent=2,ensure_ascii=False)+'\n')
def archive(sha,target):
    target.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile() as f:
        run('git','archive','--format=tar',sha,*SOURCE_PATHS,cwd=UP,stdout=f)
        f.seek(0)
        with tarfile.open(fileobj=f) as tar:
            for m in tar.getmembers():
                if not (m.isfile() or m.isdir()): raise ValueError('Unsafe archive entry '+m.name)
            tar.extractall(target,filter='data')
    (target/'LICENSE').rename(target/'LICENSE.upstream')
    (target/'README.md').rename(target/'UPSTREAM_README.md')
def validate_layouts(stage):
    # Reuse the original validator, without modifying app/shared/kit source.
    run('node','-e',"""const fs=require('fs'),path=require('path'),L=require('./dist/cluster_themes/source/javascript/layouts');const v=Object.create(L.prototype);v.size=[1920,720];const d='apps/cluster_themes/hud/layouts';const files=fs.readdirSync(d).filter(x=>x.endsWith('.json'));if(!files.length)throw Error('No layouts');for(const f of files){v._validate(JSON.parse(fs.readFileSync(path.join(d,f),'utf8')),f)}console.log('Validated '+files.length+' layouts')""",cwd=stage)
    for d in [stage/APP,stage/'shared',stage/'kit/runtime']:
        for p in d.rglob('*.js'): run('node','--check',str(p),cwd=stage)
def build(stage):
    # Packaging-only patch, exact anchors. Never insert an SDK or a test stub.
    path=stage/'kit/tools/build.py'
    raw=path.read_text()
    anchors=["    os.makedirs(os.path.join(src, 'node_modules', 'oap-sdk'))\n","    shutil.copy(os.path.join(SDK, 'index.js'), os.path.join(src, 'node_modules', 'oap-sdk', 'index.js'))\n","    shutil.copy(os.path.join(SDK, 'package.json'), os.path.join(src, 'node_modules', 'oap-sdk', 'package.json'))\n"]
    for a in anchors:
        if raw.count(a)!=1: raise ValueError('SDK packaging anchor changed; review required')
        raw=raw.replace(a,'')
    path.write_text(raw)
    run('python3','kit/tools/build.py','cluster_themes',cwd=stage)
    spec=json.loads((stage/APP/'app.json').read_text())
    artifact=stage/'dist'/('cluster_themes@'+spec['version']+'.tgz')
    with tarfile.open(artifact,'r:gz') as t:
        members=t.getnames()
        if any('oap-sdk' in n.split('/') for n in members): raise ValueError('SDK found in package')
        pkg=json.load(t.extractfile('package/package.json'))
        assert pkg['name']==C['appId'] and pkg['version']==spec['version']
        assert 'package/javascript/app.js' in members
        icon=t.extractfile('package/rhmiData/variantGroups/Common/images/cluster_themes_icon.png').read()
        assert hashlib.sha256(icon).hexdigest()==digest(stage/APP/'icon.png')
        return artifact, {n:hashlib.sha256(t.extractfile(n).read()).hexdigest() for n in members if n.startswith('package/javascript/') and n.endswith('.js')}
def main():
    OUT.mkdir(parents=True,exist_ok=True)
    old=C['acceptedSha']
    sha=old or C['referenceSha']
    if old:
        expected=json.loads((ROOT/'snapshot-manifest.json').read_text())
        actual=inventory(ROOT)
        # Only the explicitly approved launcher icon may differ from the accepted snapshot.
        icon_path=str(APP/'icon.png')
        approved=C.get('approvedIconSha256',C['iconSha256'])
        if actual.get(icon_path)==approved and digest(ROOT/'branding/icon.png')==approved and expected.get(icon_path)==C['iconSha256']:
            expected[icon_path]=approved
        if expected!=actual: raise ValueError('Local modifications overlap managed snapshot: '+str(sorted(k for k in set(expected)|set(actual) if expected.get(k)!=actual.get(k))))
        branding_changed = digest(ROOT/APP/'icon.png') != C['iconSha256']
        sha=old if branding_changed else run('git','rev-parse','refs/remotes/origin/main',cwd=UP,capture_output=True,text=True).stdout.strip()
        if sha==old and not branding_changed: print('Already synchronized');return
        run('git','merge-base','--is-ancestor',old,sha,cwd=UP)
        changed=run('git','diff','--name-only',old,sha,cwd=UP,capture_output=True,text=True).stdout.splitlines()
        # Shared engine/kit changes require explicit review rather than silently updating a common runtime.
        blocked=[p for p in changed if p.startswith(('kit/','shared/','bench/')) or p=='mgu-repo.json']
        if blocked: raise ValueError('Upstream runtime/build conflict: '+str(blocked))
    archive(sha,SNAP)
    source=json.loads((SNAP/APP/'app.json').read_text())
    assert source['id']==C['appId'] and source['config']['target']=='panel'
    if old:
        previous=json.loads((ROOT/APP/'app.json').read_text())
        for field in ('id','signals','config','loggingId','shared','autostart'):
            if source.get(field)!=previous.get(field): raise ValueError('Protected manifest field changed: '+field)
    else:
        assert source['version']==C['referenceVersion']
    uv=version(source['version'])
    mv=max((uv[0],uv[1],uv[2]+1),tuple(list(version(C['distributionVersion']))[:2]+[version(C['distributionVersion'])[2]+1]) if old else (0,0,0))
    mv='.'.join(map(str,mv))
    assert digest(ROOT/'branding/icon.png')==C.get('approvedIconSha256',C['iconSha256'])
    assert digest(ROOT/APP/'icon.png')==digest(ROOT/'branding/icon.png')
    orig=OUT/'original';shutil.copytree(SNAP,orig)
    source['title']=C['displayName'];source['version']=mv
    for screen in source['screens']:
        if screen.get('title')=='Cluster Themes': screen['title']=C['displayName']
    save(SNAP/APP/'app.json',source)
    shutil.copyfile(ROOT/'branding/icon.png',SNAP/APP/'icon.png')
    candidate=OUT/'candidate';shutil.copytree(SNAP,candidate)
    # Validate upstream and adapted package and compare all executable JS.
    _,original_js=build(orig);artifact,modified_js=build(candidate)
    validate_layouts(orig);validate_layouts(candidate)
    assert original_js==modified_js, 'Functional JavaScript changed'
    # Keep code snapshot unmodified by build; preserve upstream documentation and license.
    C.update(iconSha256=digest(ROOT/'branding/icon.png'),acceptedSha=sha,distributionVersion=mv,upstreamVersion=json.loads((orig/APP/'app.json').read_text())['version'])
    save(SNAP/'upstream.json',C);save(SNAP/'snapshot-manifest.json',inventory(SNAP))
    # The independent README is maintained by docs-sync/upstream-docs; never overwrite local documentation.
    release=OUT/'release';release.mkdir()
    shutil.copyfile(artifact,release/artifact.name)
    icon=release/'cluster_themes.png';shutil.copyfile(ROOT/'branding/icon.png',icon)
    url='https://github.com/nunovelasco-creator/M_Cluster/releases/download/v'+mv+'/'
    entry={'id':'cluster_themes','kind':'app','title':C['displayName'],'description':source['description'],'version':mv,'artifact':{'name':artifact.name,'size':artifact.stat().st_size,'sha256':digest(artifact),'url':url+artifact.name.replace('@','%40')},'requires':{'cluster-render':C['rendererMin']},'mguHmi':['ID7'],'uninstallable':True,'icon':url+icon.name,'iconSha256':digest(icon)}
    save(release/'catalog.json',{'schema':2,'components':[entry]})
    with tarfile.open(OUT/'snapshot.tar.gz','w:gz') as tar:
        for p in SNAP.iterdir(): tar.add(p,arcname=p.name)
    print('Qualified '+sha+' as '+mv)
if __name__=='__main__': main()
