"""Check ZIP contents, both Mach-O slices and the ad hoc signature hash chains."""
import ast
from hashlib import sha1, sha256
import json
from pathlib import Path
import plistlib
import struct
import sys
import zipfile

ROOT='星海桌面.app/Contents/'


def signature(blob, attached):
    magic,size,count=struct.unpack_from('>III',blob)
    assert magic==0xfade0cc0 and size<=len(blob)
    children={}
    for i in range(count):
        key,offset=struct.unpack_from('>II',blob,12+8*i)
        length,=struct.unpack_from('>I',blob,offset+4)
        children[key]=blob[offset:offset+length]
    directory=children[0]
    magic,length,version,flags,start,identifier,nspecial,nslots,limit=struct.unpack_from('>9I',directory)
    hsize,kind,_,page=struct.unpack_from('>4B',directory,36)
    assert magic==0xfade0c02 and flags & 2 and length==len(directory)
    assert kind==2 and hsize==32
    if attached:
        assert directory[identifier:].split(b'\0',1)[0]==b'org.orbis.StarSea'
        assert nspecial>=3
    for idx,data in {**children,**attached}.items():
        if 0<idx<=nspecial:
            assert sha256(data).digest()==directory[start-idx*hsize:start-idx*hsize+hsize]
    return directory,start,nslots,limit,1<<page


def check_slice(binary,attached,libs,minimum):
    magic,cpu,kind,typ,ncmds,size,flags,unused=struct.unpack_from('<8I',binary)
    assert magic==0xfeedfacf
    i=32
    for _ in range(ncmds):
        code,length=struct.unpack_from('<II',binary,i)
        if code==0x1d:
            sigoffset,siglen=struct.unpack_from('<II',binary,i+8)
        elif code in (0xc,0x80000018,0x8000001f,0x80000023):
            ptr,=struct.unpack_from('<I',binary,i+8)
            path=binary[i+ptr:i+length].split(b'\0',1)[0].decode()
            libs.add(path)
            assert path.startswith(('/usr/lib/','/System/Library/')) or path=='@rpath/libpython3.13.dylib',path
        elif code in (0x32,0x24):
            version,=struct.unpack_from('<I',binary,i+(12 if code==0x32 else 8))
            minimum.add(version)
            assert version <= 13<<16, hex(version)
        i+=length
    directory,start,count,limit,page=signature(binary[sigoffset:sigoffset+siglen],attached)
    assert limit==sigoffset and count==(limit+page-1)//page
    for i in range(count):
        piece=binary[i*page:min((i+1)*page,limit)]
        assert sha256(piece).digest()==directory[start+i*32:start+i*32+32]
    return sha256(directory).digest()[:20],count


def verify(path):
    libs=set()
    minimum=set()
    native=pages=0
    with zipfile.ZipFile(path) as z:
        names=z.namelist()
        assert len(set(names))==len(names)
        assert all(not n.startswith('/') and '..' not in Path(n).parts for n in names)
        info=z.read(ROOT+'Info.plist')
        manifest=z.read(ROOT+'_CodeSignature/CodeResources')
        plist=plistlib.loads(info)
        assert plist['LSMinimumSystemVersion']=='13.0'
        assert plist['CFBundleShortVersionString']=='0.1.4' and plist['CFBundleVersion']=='104'
        executable='MacOS/'+plist['CFBundleExecutable']
        assert (z.getinfo(ROOT+executable).external_attr>>16)&0o111==0o111
        seals=plistlib.loads(manifest)
        expected={n[len(ROOT):] for n in names if n.startswith(ROOT)}-{executable,'Info.plist','_CodeSignature/CodeResources'}
        assert expected==set(seals['files2'])
        for name in sorted({executable}|expected):
            data=z.read(ROOT+name)
            item=seals['files2'].get(name,{})
            if 'hash2' in item:
                assert item['hash2']==sha256(data).digest(),name
            if name in seals['files']:
                assert sha1(data).digest()==seals['files'][name],name
            if name.startswith('Resources/app/') and name.endswith('.py'):
                ast.parse(data,feature_version=(3,13))
            if name==executable or name.endswith(('.so','.dylib')):
                assert data[:8]==bytes.fromhex('cafebabe00000002'),name
                hashes=set()
                cpus=set()
                for i in range(2):
                    cpu,kind,offset,size,alignment=struct.unpack_from('>5I',data,8+i*20)
                    assert offset % (1<<alignment)==0
                    binary=data[offset:offset+size]
                    assert len(binary)==size and struct.unpack_from('<II',binary,4)==(cpu,kind)
                    cpus.add(cpu)
                    cd,count=check_slice(binary,{1:info,3:manifest} if name==executable else {},libs,minimum)
                    pages+=count
                    hashes.add(cd)
                assert cpus=={0x1000007,0x100000c}
                if 'cdhash' in item:
                    assert item['cdhash'] in hashes and all(h.hex() in item['requirement'] for h in hashes)
                native+=1
    print(json.dumps(dict(filename=path.name,bytes=path.stat().st_size,sha256=sha256(path.read_bytes()).hexdigest(),
        version=plist['CFBundleShortVersionString'],architectures=['arm64','x86_64'],bundleFiles=len(expected)+3,
        nativeFiles=native,verifiedCodePages=pages,resourceSeals=len(expected),dependencies=sorted(libs),
        maxMinimumMacOS=hex(max(minimum))), indent=2))


if __name__=='__main__':
    if not __debug__:
        sys.exit('请启用 Python 断言')
    verify(Path(sys.argv[1]))
