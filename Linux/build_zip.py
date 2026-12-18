"""Build the Linux desktop release from a fixed list of source files."""
from hashlib import sha256
from pathlib import Path
import stat
import sys
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parent
NAME = "StillerBrain-Atlas-Linux-0.1.4.zip"
EXECUTABLES = {"打开星海", "安装快捷方式.py", "sky.py"}
FILES = """
LICENSE NOTICE THIRD_PARTY_NOTICES.md 使用说明.md
打开星海 安装快捷方式.py orbis.svg
sky.py compose.py pairing.py session.py vault.py atlas_client.py
background.py wallpaper.py wall_render.py wall_protocol.py
extension/extension.js extension/metadata.json
ui/dialog.html ui/online.css ui/online.html ui/online.js ui/scene.html ui/sync.js
ui/cruise.js ui/wall-render.js ui/wall.css ui/wall.html ui/wall.js
vendor/LICENSE-qrcodegen.txt vendor/__init__.py vendor/qrcodegen.py
""".split()


def build(folder):
    folder.mkdir(exist_ok=True, parents=True)
    dest = folder / NAME
    entries = {}
    for name in sorted(FILES):
        src = ROOT / name
        if src.resolve() != src or not src.is_file():
            raise ValueError(name)
        entries[name] = src.read_bytes()
    with ZipFile(dest, "w") as archive:
        for name, data in entries.items():
            info = ZipInfo("星海桌面/" + name, date_time=(2026, 12, 18, 0, 0, 0))
            info.create_system = 3
            mode = 0o755 if name in EXECUTABLES else 0o644
            info.external_attr = (stat.S_IFREG | mode) << 16
            archive.writestr(info, data, compress_type=ZIP_DEFLATED, compresslevel=9)
    print(sha256(dest.read_bytes()).hexdigest(), " ", dest.name, sep="")


if __name__ == "__main__":
    build(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd())
