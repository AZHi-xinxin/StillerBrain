#!/usr/bin/python3 -B
"""为本用户的应用菜单与桌面安装星海入口。"""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT=Path(__file__).resolve().parent
APP_ID="org.orbis.StarSea"
SIGNATURE="X-Orbis-StarSea=true"
def launcher():
    arg=str(ROOT/"sky.py")
    if any(c in arg for c in "\n\r"):
        raise ValueError("请将星海放在常规文件夹里再安装。")
    arg=arg.replace("%","%%")
    arg="".join(("\\" if c in '\\`"$' else "")+c for c in arg)
    arg=arg.replace("\\","\\\\")
    icon=str(ROOT/"orbis.svg").replace("\\","\\\\")
    return f"""[Desktop Entry]
Type=Application
Name=星海桌面
GenericName=Orbis 记忆星海
Comment=漫游 ST 记忆星图，设置桌面壁纸
Exec=/usr/bin/python3 -B "{arg}"
Icon={icon}
Terminal=false
StartupNotify=true
StartupWMClass={APP_ID}
Categories=Graphics;Viewer;
Keywords=ST;Orbis;星图;星海;记忆;
{SIGNATURE}
"""

def write(path, desktop=False):
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    if path.is_symlink() or (path.exists() and SIGNATURE not in path.read_text().splitlines()):
        raise SystemExit(f"同名文件已存在，请保留原文件并更换快捷方式名称。{path}")
    with tempfile.NamedTemporaryFile(dir=path.parent,suffix=".desktop",mode="w",encoding="utf-8",delete=False) as f:
        f.write(launcher())
    src=Path(f.name)
    try:
        src.chmod(0o700 if desktop else 0o600)
        if shutil.which("desktop-file-validate"):
            subprocess.run(["desktop-file-validate",str(src)],check=True)
        src.replace(path)
    finally:
        src.unlink(missing_ok=True)
    print(path)
    if desktop and shutil.which("gio"):
        subprocess.run(["gio","set","-t","string",str(path),"metadata::trusted","true"],check=False)

def main():
    os.umask(0o077)
    apps=Path(os.environ.get("XDG_DATA_HOME") or Path.home()/".local/share")/"applications"
    write(apps/(APP_ID+".desktop"))
    if shutil.which("xdg-user-dir"):
        desktop=Path(subprocess.check_output(["xdg-user-dir","DESKTOP"],text=True).strip())
        if desktop.is_absolute() and desktop!=Path.home() and desktop.is_dir():
            write(desktop/"星海桌面.desktop",True)
if __name__=="__main__":
    main()
