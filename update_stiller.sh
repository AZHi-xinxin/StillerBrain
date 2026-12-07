#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

PYTHON_BIN=""
for candidate in python3.12 python3.13 python3.14 python3 "$HOME/StillerBrain-private/venv/bin/python"; do
  if [[ -x "$candidate" ]] || command -v "$candidate" >/dev/null 2>&1; then
    PYTHON_BIN="$candidate"
    break
  fi
done

if [[ -z "$PYTHON_BIN" ]]; then
  echo "未检测到 Python 3，请先安装 Python 3 后再运行更新。" >&2
  exit 1
fi

exec "$PYTHON_BIN" -B "$SCRIPT_DIR/scripts/update_stiller.py" "$@"
