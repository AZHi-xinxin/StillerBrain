"""Build a portable x64 app using Roslyn and pinned upstream binary packages."""
import argparse,hashlib,json,os,subprocess,shutil,tempfile,zipfile
from pathlib import Path
from urllib.request import urlopen
import compose
ROOT=Path(__file__).resolve().parent
VERSION='0.1.4'
def sha(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()

def dependencies(cache,folder):
    cache.mkdir(exist_ok=True,parents=True)
    for name,item in json.loads((ROOT/'packages.lock.json').read_text()).items():
        file=cache/name
        if not file.exists():
            with urlopen(item['url'],timeout=90) as source:
                data=source.read()
                if hashlib.sha256(data).hexdigest()!=item['sha256']:raise ValueError(name)
                file.write_bytes(data)
        if sha(file)!=item['sha256']: raise ValueError('依赖校验未通过 '+name)
        target='wv' if 'microsoft.web.webview2' in name else 'ref' if 'referenceassemblies' in name else 'bridge'
        with zipfile.ZipFile(file) as z:z.extractall(folder/target)

def compile_app(tmp,out,dotnet):
    versions=subprocess.check_output([dotnet,'--list-sdks'],text=True).strip().splitlines()
    version,path=versions[-1].split(' [',1)
    csc=Path(path.rstrip(']'))/version/'Roslyn'/'bincore'/'csc.dll'
    ref=tmp/'ref/build/.NETFramework/v4.7.2'
    common=['System','System.Core','System.Windows.Forms','System.Drawing','System.Web.Extensions','mscorlib']
    wv=['Microsoft.Web.WebView2.'+s for s in ('Core','WinForms')]
    for name,paper in [('sky',False),('wall',True)]:
        (tmp/(name+'.html')).write_bytes(compose.page(paper).encode('utf-8'))
    args=[dotnet,str(csc),'/nologo','/noconfig','/nostdlib+','/deterministic+','/target:winexe','/platform:x64',
          '/optimize+','/langversion:7.2','/codepage:65001','/utf8output','/warn:4','/warnaserror+',
          '/win32icon:src/atlas.ico','/win32manifest:src/app.manifest','/out:'+str(out/'星海桌面.exe'),
          '/pathmap:'+str(ROOT)+'=/src,'+str(tmp)+'=/build',
          *['/reference:'+str(ref/(n+'.dll')) for n in common],
          *['/reference:'+str(out/(n+'.dll')) for n in wv],
          *['/resource:'+str(tmp/n)+','+n for n in ['sky.html','wall.html']],
          *[str(p.relative_to(ROOT)) for p in sorted((ROOT/'src').glob('*.cs'))]]
    subprocess.run(args,cwd=ROOT,check=True)

def archive(output,files):
    with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED,compresslevel=9) as z:
        for name,src in sorted(files):
            zi=zipfile.ZipInfo(name,(2026,12,17,0,0,0))
            zi.create_system=3
            zi.external_attr=0o100644<<16
            z.writestr(zi,src.read_bytes(),compress_type=zipfile.ZIP_DEFLATED,compresslevel=9)
    print(output.name,output.stat().st_size,sha(output))

def source_files():
    docs=['LICENSE','NOTICE','THIRD_PARTY_NOTICES.md','使用说明.txt','README.md',
          'orbis.svg','compose.py','build_windows.py','packages.lock.json']
    for name in docs:
        yield ROOT/name
    for directory in ['src','ui','bridge','tests']:
        for f in (ROOT/directory).rglob('*'):
            if f.is_file() and f.suffix in {'.py','.ico','.manifest','.cs','.txt','.js','.html','.css'}:
                yield f

def build(args):
    dest=Path(args.out).resolve()
    dest.mkdir(exist_ok=True,parents=True)
    with tempfile.TemporaryDirectory() as folder:
        tmp=Path(folder)
        dependencies(Path(args.cache).resolve(),tmp)
        out=tmp/'app'
        out.mkdir()
        shutil.move(tmp/'bridge',out/'bridge')
        shutil.copytree(ROOT/'bridge',out/'bridge',dirs_exist_ok=True,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
        (out/'bridge/python313._pth').write_bytes(b'python313.zip\r\n.\r\n')
        for f in ('Core','WinForms'):
            shutil.copy(tmp/('wv/lib/net462/Microsoft.Web.WebView2.'+f+'.dll'),out)
        loader=Path('runtimes/win-x64/native/WebView2Loader.dll')
        (out/loader).parent.mkdir(parents=True)
        shutil.copy(tmp/'wv'/loader,out/loader)
        for n in ('LICENSE','NOTICE'):
            shutil.copy(tmp/('wv/'+n+'.txt'),out/('WebView2-'+n+'.txt'))
        compile_app(tmp,out,args.dotnet)
        if args.scenes:
            Path(args.scenes).mkdir(exist_ok=True,parents=True)
            for f in ('sky.html','wall.html'):shutil.copy(tmp/f,args.scenes)
        if args.compile_only: return
        for n in ('LICENSE','NOTICE','THIRD_PARTY_NOTICES.md','使用说明.txt'):shutil.copy(ROOT/n,out)
        source='StillerBrain-Atlas-Windows-'+VERSION+'-source'
        archive(out/(source+'.zip'),[(source+'/'+p.relative_to(ROOT).as_posix(),p) for p in source_files()])
        result=dest/('StillerBrain-Atlas-Windows-x64-'+VERSION+'.zip')
        archive(result,[('星海桌面/'+p.relative_to(out).as_posix(),p) for p in out.rglob('*') if p.is_file()])
        shutil.copy(out/(source+'.zip'),dest)
        (dest/'SHA256SUMS.txt').write_text(''.join(sha(p)+'  '+p.name+'\n' for p in [result,dest/(source+'.zip')]),encoding='ascii')

if __name__=='__main__':
    cli=argparse.ArgumentParser()
    cli.add_argument('--out',default='dist')
    cli.add_argument('--cache',default='.cache')
    cli.add_argument('--dotnet',default='dotnet')
    cli.add_argument('--compile-only',action='store_true')
    cli.add_argument('--scenes')
    build(cli.parse_args())
