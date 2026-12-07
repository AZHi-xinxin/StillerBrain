"""Lightweight version reader and semver helper for StillerBrain."""
from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
_SEMVER_RE = re.compile(r"^v?(\d{1,8})\.(\d{1,8})\.(\d{1,8})$")


def read_version(root: Path | None = None) -> str:
    """Read StillerBrain version string from release-state.json."""
    target = (Path(root) if root is not None else ROOT) / "release-state.json"
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return "unknown"
    version = payload.get("version") if isinstance(payload, dict) else None
    if isinstance(version, str) and version.strip():
        return version.strip()
    return "unknown"


@lru_cache(maxsize=1)
def current_version() -> str:
    """Cached version for the running StillerBrain source tree."""
    return read_version(ROOT)


def parse_semver(value: str | None) -> tuple[int, int, int] | None:
    """Parse X.Y.Z or vX.Y.Z into an integer triple."""
    if not isinstance(value, str):
        return None
    match = _SEMVER_RE.fullmatch(value.strip())
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def version_is_newer(candidate: str | None, current: str | None) -> bool:
    """Return True if candidate semver is strictly newer than current."""
    cand_tuple = parse_semver(candidate)
    curr_tuple = parse_semver(current)
    if cand_tuple is None or curr_tuple is None:
        return False
    return cand_tuple > curr_tuple
