set -eu
root="$(cd "$(dirname "$0")" && pwd)"
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
cd "$stage"
PYTHONPATH="$root" python3 -B - <<'PY'
from pathlib import Path
from compose import page
Path('home.html').write_text(page())
Path('wall.html').write_text(page(True))
PY
export HOME="$stage/play-home" XDG_CACHE_HOME="$stage/play-cache" XDG_CONFIG_HOME="$stage/play-config"
mkdir -p "$HOME" "$XDG_CACHE_HOME" "$XDG_CONFIG_HOME"
node "$root/render.cjs"
python3 -B - <<'PY'
from PIL import Image
from PIL.ImageStat import Stat
for f,fmt in [('test.jpg','JPEG'),('test.png','PNG')]:
 im=Image.open(f)
 assert im.format==fmt and max(im.size)==3840 and min(Stat(im).stddev[:3])>2
 print(f,im.format,im.size)
PY
