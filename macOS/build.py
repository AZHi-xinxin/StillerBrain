"""Cross-build an ad hoc signed universal macOS bundle on x86_64 Linux."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import struct
import subprocess
import tarfile
import tempfile
import zipfile

SOURCE = Path(__file__).resolve().parent
VERSION = '0.1.4'
NAME = f'StillerBrain-Atlas-macOS-{VERSION}-universal'
APP_ID = 'org.orbis.StarSea'
APP_FILES = ('atlas_client.py', 'background.py', 'compose.py', 'pairing.py', 'session.py',
             'sky.py', 'vault.py', 'wallpaper.py', 'ui', 'vendor', 'orbis.svg',
             'NOTICE', 'LICENSE', 'THIRD_PARTY_NOTICES.md', 'licenses')
ARCHES = ('x86_64', 'aarch64')


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def dependencies(directory):
    directory.mkdir(parents=True, exist_ok=True)
    items = []
    for name, info in json.loads((SOURCE / 'dependencies.json').read_text()).items():
        target = directory / name
        if not target.exists():
            with tempfile.TemporaryDirectory(dir=directory) as temp:
                staged = Path(temp) / name
                subprocess.run(['curl', '--proto', '=https', '--fail', '--location', '--retry', '2',
                                '--max-time', '240', '-o', staged, info['url']], check=True)
                if digest(staged) != info['sha256']:
                    raise ValueError('下载文件校验失败 ' + name)
                staged.replace(target)
        if digest(target) != info['sha256']:
            raise ValueError('依赖校验失败 ' + name)
        items.append(target)
    return items


def merge(target, binaries):
    """Write a universal Mach-O with 16 KiB aligned slices."""
    out = bytearray(struct.pack('>II', 0xcafebabe, 2) + bytes(40))
    for i, binary in enumerate(binaries):
        magic, cpu, kind = struct.unpack_from('<III', binary)
        if magic != 0xfeedfacf or cpu != (0x1000007, 0x100000c)[i]:
            raise ValueError('架构错误 ' + target.name)
        out.extend(bytes(-len(out) % 16384))
        struct.pack_into('>IIIII', out, 8+i*20, cpu, kind, len(out), len(binary), 14)
        out.extend(binary)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(out)
    target.chmod(0o755)


def runtime(content, roots):
    libs = [root/'python/lib' for root in roots]
    merge(content/'Frameworks/libpython3.13.dylib', [ (lib/'libpython3.13.dylib').read_bytes() for lib in libs ])
    sources = [lib/'python3.13' for lib in libs]
    dest = content/'Resources/runtime/lib/python3.13'
    for path in sorted(sources[0].rglob('*')):
        rel = path.relative_to(sources[0])
        if (not path.is_file() or '__pycache__' in rel.parts or
                rel.parts[0] in {'site-packages','ensurepip','idlelib','turtledemo','tkinter',
                                 'test','config-3.13-darwin','venv','lib2to3'} or
                rel.name.startswith(('_tkinter.', '_xxtestfuzz.', 'xxsubtype.'))):
            continue
        target = dest/rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix == '.so':
            merge(target, [(directory/rel).read_bytes() for directory in sources])
        elif rel.name == '_sysconfigdata__darwin_darwin.py':
            for arch, directory in zip(ARCHES, sources):
                shutil.copyfile(directory/rel, dest/('_config_'+arch+'.py'))
            target.write_text('import os\nif os.uname().machine == "arm64":\n'
                              '    from _config_aarch64 import build_time_vars\nelse:\n'
                              '    from _config_x86_64 import build_time_vars\n')
        else:
            if path.read_bytes() != (sources[1]/rel).read_bytes():
                raise ValueError('架构资源差异 ' + str(rel))
            shutil.copyfile(path, target)


def packages(content, wheels):
    dest = content/'Resources/packages'
    cffi = []
    for file in sorted(wheels):
        with zipfile.ZipFile(file) as z:
            if file.name.startswith('cffi-'):
                mod = next(n for n in z.namelist() if n.startswith('_cffi_backend.') and n.endswith('.so'))
                cffi.append(z.read(mod))
                if 'x86_64' not in file.name:
                    continue
            for item in z.infolist():
                if item.filename.startswith('_cffi_backend.') or item.filename.endswith(('/RECORD', '/WHEEL')):
                    continue
                z.extract(item, dest)
    merge(dest/mod, cffi)


def executable(content, cache, zig, temp):
    env = dict(os.environ, ZIG_GLOBAL_CACHE_DIR=str(cache/'zig-global'),
               ZIG_LOCAL_CACHE_DIR=str(cache/'zig-local'))
    slices = []
    for arch in ARCHES:
        out = temp / ('StarSea.' + arch)
        subprocess.run([zig, 'cc', '-target', arch+'-macos.13.0', '-Oz', '-Werror', '-Wl,-headerpad,0x200',
                        '-o', out, 'launcher.c'], cwd=SOURCE, env=env, check=True)
        slices.append(out.read_bytes())
    merge(content/'MacOS/StarSea', slices)


def archive(root, output):
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for path in sorted(root.rglob('*')):
            if path.is_file() and '__pycache__' not in path.parts and path.suffix != '.pyc':
                info = zipfile.ZipInfo(str(path.relative_to(root)), (2026, 12, 18, 0, 0, 0))
                info.create_system = 3
                info.external_attr = (0o100755 if path.name=='StarSea' or path.suffix in ('.dylib','.so')
                                      else 0o100644) << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                z.writestr(info, path.read_bytes())


def build(cache, output, work):
    tools = dependencies(cache)
    dist = work/'dist'
    app = dist/'星海桌面.app'
    content = app/'Contents'
    res = content/'Resources'
    roots = [work/arch for arch in ARCHES]
    wheels = []
    for file in tools:
        if file.name.startswith('ziglang-'):
            with zipfile.ZipFile(file) as z:
                z.extractall(work)
            zig = work/'ziglang/zig'
            zig.chmod(0o755)
        elif file.name.startswith('apple-codesign-'):
            with tarfile.open(file) as t:
                t.extractall(work, filter='data')
            signer = next(work.glob('apple-codesign-*/rcodesign'))
        elif file.name.startswith('cpython-'):
            root = roots[0 if 'x86_64' in file.name else 1]
            with tarfile.open(file) as t:
                t.extractall(root, filter='data')
        else:
            wheels.append(file)
    executable(content, cache, zig, work)
    runtime(content, roots)
    packages(content, wheels)
    info = dict(CFBundleIdentifier=APP_ID, CFBundleName='星海桌面', CFBundleDisplayName='星海桌面',
                CFBundleExecutable='StarSea', CFBundlePackageType='APPL', CFBundleInfoDictionaryVersion='6.0',
                CFBundleShortVersionString=VERSION, CFBundleVersion='104', CFBundleIconFile='StarSea.icns',
                CFBundleDevelopmentRegion='zh_CN', CFBundleLocalizations=['zh_CN'], LSMinimumSystemVersion='13.0',
                LSApplicationCategoryType='public.app-category.utilities', NSHighResolutionCapable=True,
                NSPrincipalClass='NSApplication', NSLocalNetworkUsageDescription='连接局域网中的 ST 模型网关，同步记忆星图。')
    (content/'Info.plist').write_bytes(plistlib.dumps(info))
    shutil.copyfile(SOURCE/'StarSea.icns', res/'StarSea.icns')
    (res/'app').mkdir()
    for entry in APP_FILES:
        src = SOURCE/entry
        target = res/'app'/entry
        if src.is_dir():
            shutil.copytree(src, target, ignore=shutil.ignore_patterns('*.pyc','__pycache__'))
        else:
            shutil.copyfile(src, target)
    for name in ('使用说明.md', 'NOTICE', 'LICENSE', 'THIRD_PARTY_NOTICES.md'):
        shutil.copyfile(SOURCE/name, dist/name)
    # rcodesign signs each nested Mach-O before sealing the outer bundle.
    def sign(path):
        ret = subprocess.run([signer, 'sign', '-C', '/dev/null', path], capture_output=True)
        if ret.returncode:
            raise RuntimeError(ret.stderr.decode(errors='replace'))
    sign(app)
    output.mkdir(parents=True, exist_ok=True)
    artifact = output/(NAME+'.zip')
    archive(dist, artifact)
    print(artifact.name, digest(artifact), flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--cache', type=Path, default=Path.cwd()/'downloads')
    p.add_argument('--out', type=Path, default=Path.cwd()/'dist')
    args=p.parse_args()
    with tempfile.TemporaryDirectory(prefix='starsea-') as temp:
        build(args.cache.resolve(), args.out.resolve(), Path(temp))
