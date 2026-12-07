#!/usr/bin/env python3
"""Simple one-click desktop updater for StillerBrain (no Git required).

Design principles:
- Only keep real data-safety protections: automatic database + old-source backup
  with auto-restore on failure, and best-effort SHA-256 verification.
- Never block users on cryptic checks: explain every failure in plain Chinese
  with the exact next step.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener
import zipfile

ROOT = Path(__file__).resolve().parents[1]
REPO = "AZHi-xinxin/StillerBrain"
DEFAULT_API_LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
DEFAULT_API_TAG_PREFIX = f"https://api.github.com/repos/{REPO}/releases/tags/"
MAX_API_BYTES = 1024 * 1024
MAX_SUMS_BYTES = 256 * 1024
MAX_ZIP_BYTES = 256 * 1024 * 1024
DEFAULT_HTTP_TIMEOUT = 30
DOWNLOAD_HTTP_TIMEOUT = 120
MANIFEST_NAME = "SOURCE-PACKAGE-MANIFEST.json"
IGNORED_BACKUP_DIRS = {".git", "__pycache__", ".pytest_cache"}
_SEMVER_RE = re.compile(r"^v?(\d{1,8})\.(\d{1,8})\.(\d{1,8})$")
_DIGEST_RE = re.compile(r"^sha256:([0-9a-fA-F]{64})$")
_SUMS_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})[ \t]+\*?([A-Za-z0-9._-]{1,180})$")


class UpdateError(RuntimeError):
    """Plain-Chinese user-facing update explanation."""


def _load_script(root: Path, name: str):
    path = root / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"stiller_upd_{name}_{id(root)}", path)
    if spec is None or spec.loader is None:
        raise UpdateError(f"无法读取内部脚本 {name}.py，请检查源码目录是否完整。")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read_local_version(root: Path = ROOT) -> str:
    try:
        data = json.loads((root / "release-state.json").read_text(encoding="utf-8"))
        version = data.get("version") if isinstance(data, dict) else None
        if isinstance(version, str) and version.strip():
            return version.strip()
    except (OSError, UnicodeError, json.JSONDecodeError):
        pass
    return "unknown"


def parse_semver(value: str | None) -> tuple[int, int, int] | None:
    if not isinstance(value, str):
        return None
    match = _SEMVER_RE.fullmatch(value.strip())
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def version_is_newer(candidate: str | None, current: str | None) -> bool:
    cand = parse_semver(candidate)
    curr = parse_semver(current)
    if cand is None or curr is None:
        return False
    return cand > curr


def build_http_opener(proxy: str | None = None):
    if proxy:
        parsed = urlsplit(proxy.strip())
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise UpdateError("代理地址格式不正确，请使用例如 http://127.0.0.1:7890 的格式。")
        return build_opener(ProxyHandler({"http": proxy.strip(), "https": proxy.strip()}))
    return build_opener()


def apply_mirror(url: str, mirror: str | None) -> str:
    if not mirror:
        return url
    prefix = mirror.strip()
    if not prefix:
        return url
    parsed = urlsplit(prefix)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise UpdateError("镜像加速前缀格式不正确，请以 https:// 或 http:// 开头。")
    if url.startswith(("https://github.com/", "https://objects.githubusercontent.com/",
                       "https://release-assets.githubusercontent.com/")):
        return prefix.rstrip("/") + "/" + url
    return url


def _http_get_bytes(opener, url: str, *, max_bytes: int, timeout: int, user_agent: str) -> bytes:
    request = Request(url, headers={"User-Agent": user_agent, "Accept": "application/vnd.github+json"})
    try:
        with opener.open(request, timeout=timeout) as response:
            chunks = []
            total = 0
            while True:
                chunk = response.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise UpdateError("下载内容超过预期大小限制，已取消。")
                chunks.append(chunk)
            return b"".join(chunks)
    except HTTPError as exc:
        if exc.code == 404:
            raise UpdateError("未找到对应的发布版本，请确认版本号或稍后重试。") from None
        if exc.code == 403:
            raise UpdateError("GitHub 请求暂时受限（可能触发频率限制），请稍等几分钟或换用代理/镜像重试。") from None
        raise UpdateError(f"连接更新服务器失败（HTTP {exc.code}），请稍后重试或检查网络。") from None
    except (URLError, TimeoutError, OSError):
        raise UpdateError("无法连接到更新服务器，请检查网络；如无法直连 GitHub，可加上 --proxy 或 --mirror 参数重试。") from None


def fetch_release(
    *,
    tag: str | None = None,
    api_url: str | None = None,
    proxy: str | None = None,
    current_ver: str = "unknown",
) -> dict:
    """Fetch official release metadata from GitHub Releases API."""
    if api_url:
        url = api_url
    elif tag:
        clean_tag = tag.strip()
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", clean_tag):
            raise UpdateError("版本号格式不正确，例如请填写 v1.0.3。")
        url = DEFAULT_API_TAG_PREFIX + clean_tag
    else:
        url = DEFAULT_API_LATEST

    opener = build_http_opener(proxy)
    raw = _http_get_bytes(opener, url, max_bytes=MAX_API_BYTES,
                          timeout=DEFAULT_HTTP_TIMEOUT,
                          user_agent=f"StillerBrain-Updater/{current_ver}")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise UpdateError("更新服务器返回的内容无法解析，请稍后重试。") from None
    if not isinstance(data, dict) or not isinstance(data.get("tag_name"), str):
        raise UpdateError("未获取到有效的发布版本信息，请稍后重试。")
    if not tag and (data.get("draft") or data.get("prerelease")):
        raise UpdateError("当前最新记录不是公开正式版，暂不自动更新。")
    return data


def select_source_zip_asset(release: dict) -> dict:
    assets = release.get("assets")
    if not isinstance(assets, list) or not assets:
        raise UpdateError("该版本尚未上传安装包（source.zip），请稍后再试或到发布页查看。")
    tag = str(release.get("tag_name", "")).lstrip("v")
    preferred_name = f"StillerBrain-{tag}-source.zip"
    for asset in assets:
        if isinstance(asset, dict) and asset.get("name") == preferred_name:
            return asset
    source_zips = [
        a for a in assets
        if isinstance(a, dict) and isinstance(a.get("name"), str)
        and a["name"].startswith("StillerBrain-") and a["name"].endswith("-source.zip")
    ]
    if len(source_zips) == 1:
        return source_zips[0]
    any_zips = [a for a in assets if isinstance(a, dict) and str(a.get("name", "")).endswith(".zip")]
    if len(any_zips) == 1:
        return any_zips[0]
    raise UpdateError("发布页中未找到唯一的源码压缩包，请到 GitHub 发布页确认。")


def parse_sha256sums(text: str, filename: str) -> str | None:
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _SUMS_LINE_RE.fullmatch(line)
        if match and match.group(2) == filename:
            return match.group(1).lower()
    return None


def resolve_expected_sha256(
    release: dict,
    asset: dict,
    *,
    opener,
    mirror: str | None,
    user_agent: str,
) -> tuple[str | None, str]:
    """Best-effort SHA-256 resolution: API digest -> SHA256SUMS.txt -> manifest-only."""
    digest = asset.get("digest")
    if isinstance(digest, str):
        match = _DIGEST_RE.fullmatch(digest.strip())
        if match:
            return match.group(1).lower(), "github-digest"

    assets = release.get("assets") if isinstance(release.get("assets"), list) else []
    sums_asset = next(
        (a for a in assets if isinstance(a, dict) and a.get("name") == "SHA256SUMS.txt"
         and isinstance(a.get("browser_download_url"), str)),
        None,
    )
    if sums_asset is not None:
        sums_url = apply_mirror(sums_asset["browser_download_url"], mirror)
        try:
            raw = _http_get_bytes(opener, sums_url, max_bytes=MAX_SUMS_BYTES,
                                  timeout=DEFAULT_HTTP_TIMEOUT, user_agent=user_agent)
            found = parse_sha256sums(raw.decode("utf-8", errors="replace"), str(asset.get("name", "")))
            if found:
                return found, "sha256sums"
        except UpdateError:
            # Don't block users solely because SHA256SUMS.txt failed; manifest inside zip is still checked.
            pass
    return None, "manifest-only"


def download_file_with_sha256(
    opener,
    url: str,
    dest: Path,
    *,
    expected_sha256: str | None,
    user_agent: str,
    quiet: bool = False,
) -> str:
    request = Request(url, headers={"User-Agent": user_agent})
    hasher = hashlib.sha256()
    total = 0
    try:
        with opener.open(request, timeout=DOWNLOAD_HTTP_TIMEOUT) as response, dest.open("wb") as out:
            content_length = response.headers.get("Content-Length")
            expected_size = int(content_length) if content_length and content_length.isdigit() else 0
            last_pct = -10
            while True:
                chunk = response.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_ZIP_BYTES:
                    raise UpdateError("下载的安装包超出大小限制，已取消。原程序未改动。")
                out.write(chunk)
                hasher.update(chunk)
                if not quiet and expected_size > 0:
                    pct = int(total * 100 / expected_size)
                    if pct >= last_pct + 20 or pct == 100:
                        last_pct = pct
                        print(f"下载进度：{pct}%（{total / (1024 * 1024):.1f} MiB）", flush=True)
    except UpdateError:
        raise
    except HTTPError as exc:
        raise UpdateError(f"下载安装包失败（HTTP {exc.code}），请稍后重试或尝试 --proxy / --mirror。") from None
    except (URLError, TimeoutError, OSError):
        raise UpdateError("下载安装包中断，请检查网络后重试（或加 --proxy / --mirror）。原程序未改动。") from None

    actual = hasher.hexdigest().lower()
    if expected_sha256 and actual != expected_sha256:
        raise UpdateError("下载的安装包校验未通过（可能因网络传输损坏），已停止更新。请重新尝试，原程序和数据均未改动。")
    return actual


def extract_release_zip(zip_path: Path, dest_dir: Path) -> Path:
    """Safely extract zip_path into dest_dir and return the root containing SOURCE-PACKAGE-MANIFEST.json."""
    dest_resolved = dest_dir.resolve()
    try:
        with zipfile.ZipFile(zip_path) as archive:
            infos = archive.infolist()
            if not infos:
                raise UpdateError("安装包为空，已取消更新。原程序未改动。")
            for info in infos:
                mode = (info.external_attr >> 16) & 0o170000
                if mode == 0o120000:
                    raise UpdateError("安装包包含不支持的符号链接，已取消更新。原程序未改动。")
                raw_name = info.filename.replace("\\", "/")
                posix = PurePosixPath(raw_name)
                if posix.is_absolute() or ".." in posix.parts or any(":" in p for p in posix.parts):
                    raise UpdateError("安装包内文件路径异常，已取消更新。原程序未改动。")
                target = (dest_resolved / Path(*posix.parts)).resolve()
                if target != dest_resolved and dest_resolved not in target.parents:
                    raise UpdateError("安装包路径越界，已取消更新。原程序未改动。")
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(info) as src, target.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
    except UpdateError:
        raise
    except (zipfile.BadZipFile, OSError, EOFError):
        raise UpdateError("下载的压缩包已损坏，无法解压。请重试更新，原程序未改动。") from None

    if (dest_resolved / MANIFEST_NAME).is_file():
        return dest_resolved
    children = [p for p in dest_resolved.iterdir() if p.is_dir() and p.name != "__MACOSX"]
    if len(children) == 1 and (children[0] / MANIFEST_NAME).is_file():
        return children[0]
    raise UpdateError("安装包内缺少官方文件清单（SOURCE-PACKAGE-MANIFEST.json），已取消更新。")


def download_and_extract_release(
    release: dict,
    extract_parent: Path,
    *,
    proxy: str | None = None,
    mirror: str | None = None,
    current_ver: str = "unknown",
    source_root: Path = ROOT,
    quiet: bool = False,
) -> tuple[Path, str, str]:
    """Download, verify (best-effort), extract, and validate a release zip.

    Returns (extracted_root, verification_mode, zip_sha256).
    """
    asset = select_source_zip_asset(release)
    download_url = asset.get("browser_download_url")
    if not isinstance(download_url, str) or not download_url:
        raise UpdateError("发布文件缺少下载地址，请稍后重试。")
    user_agent = f"StillerBrain-Updater/{current_ver}"
    opener = build_http_opener(proxy)
    expected_sha, verify_mode = resolve_expected_sha256(
        release, asset, opener=opener, mirror=mirror, user_agent=user_agent
    )
    if not quiet:
        mode_text = {
            "github-digest": "使用 GitHub 官方摘要校验",
            "sha256sums": "使用发布页 SHA256SUMS.txt 校验",
            "manifest-only": "未获取到外部摘要，将通过压缩包内置文件清单校验完整性",
        }[verify_mode]
        print(f"正在下载 {asset['name']}（{mode_text}）...", flush=True)

    zip_path = extract_parent / "release-source.zip"
    actual_sha = download_file_with_sha256(
        opener, apply_mirror(download_url, mirror), zip_path,
        expected_sha256=expected_sha, user_agent=user_agent, quiet=quiet,
    )
    stage_dir = extract_parent / "extracted"
    stage_dir.mkdir(parents=True, exist_ok=True)
    extracted_root = extract_release_zip(zip_path, stage_dir)

    checker_root = extracted_root if (extracted_root / "scripts" / "check_source_package.py").is_file() else source_root
    checker = _load_script(checker_root, "check_source_package")
    pkg_failures = checker.failures(extracted_root)
    if pkg_failures:
        raise UpdateError("新版本安装包内容校验未通过，已停止更新，原程序和数据均未改动。")
    return extracted_root, verify_mode, actual_sha


def read_manifest_map(root: Path) -> dict[str, str]:
    manifest_path = root / MANIFEST_NAME
    if not manifest_path.is_file():
        return {}
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        rows = data.get("files") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            return {}
        return {row["path"]: row["sha256"] for row in rows
                if isinstance(row, dict) and isinstance(row.get("path"), str) and isinstance(row.get("sha256"), str)}
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}


def verify_manifest_files(root: Path) -> list[str]:
    """Verify every file listed in SOURCE-PACKAGE-MANIFEST.json matches its SHA-256.

    Intentionally ignores harmless user extras (e.g. .DS_Store, personal notes)
    so users are never blocked by OS metadata files.
    """
    expected = read_manifest_map(root)
    if not expected:
        return ["缺少新版本文件清单"]
    problems = []
    for rel, expected_sha in expected.items():
        path = root / Path(*PurePosixPath(rel).parts)
        if not path.is_file():
            problems.append(f"缺少文件：{rel}")
            continue
        actual_sha = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual_sha != expected_sha:
            problems.append(f"文件校验不一致：{rel}")
    return problems


def detect_private_dir(explicit: Path | None, source: Path, *, no_private: bool = False) -> Path | None:
    if no_private:
        return None
    if explicit is not None:
        candidate = explicit.expanduser().resolve()
        if not candidate.is_dir() or not (candidate / "config.env").is_file():
            raise UpdateError(f"指定的私有目录无效或缺少 config.env：{candidate}")
        if candidate == source.resolve() or source.resolve() in candidate.parents:
            raise UpdateError("私有目录不能位于源码目录内部，请检查 --directory 参数。")
        return candidate
    default_dir = Path.home() / "StillerBrain-private"
    if (default_dir.exists() and not default_dir.is_symlink() and default_dir.is_dir()
            and (default_dir / "installer.json").is_file() and (default_dir / "config.env").is_file()):
        return default_dir.resolve()
    return None


def _backup_existing_databases(source: Path, private: Path, config: dict[str, str],
                               current_ver: str, timestamp: str) -> Path | None:
    ops = _load_script(source, "stiller_ops")
    db_paths = {role: Path(config[key]).expanduser().resolve()
                for role, key in ops.DATABASES.items() if config.get(key)}
    existing = {role: p for role, p in db_paths.items() if p.is_file()}
    if not existing:
        print("尚未检测到数据库文件（可能还未首次启动过 ST），跳过数据库备份。", flush=True)
        return None

    backup_parent = private.parent / f"{private.name}-backups"
    backup_parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    safe_ver = re.sub(r"[^A-Za-z0-9._-]", "_", current_ver)
    backup_dir = backup_parent / f"pre-update-{safe_ver}-{timestamp}"
    if backup_dir.exists():
        backup_dir = backup_parent / f"pre-update-{safe_ver}-{timestamp}-{secrets.token_hex(3)}"

    if len(existing) == len(ops.DATABASES):
        try:
            ops.backup(config, backup_dir, confirm_stopped=True, root=source)
        except ops.OperationError as exc:
            msg = str(exc)
            if "port is occupied" in msg:
                raise UpdateError("检测到 ST 正在运行，请先关闭 ST 的运行窗口（按 Ctrl+C 停止），然后再重试更新。原程序和数据均未改动。") from None
            raise UpdateError(f"更新前备份数据库未成功，已停止更新以保护数据（原因：{msg}）。") from None
        return backup_dir

    # Partial DB set (e.g. only some modules initialized so far): back up each existing DB safely.
    backup_dir.mkdir(mode=0o700, parents=True)
    for role, db_path in existing.items():
        target = backup_dir / ops.FILES[role]
        with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=2)) as src, \
                closing(sqlite3.connect(target)) as dst:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
    return backup_dir


def _copy_source_backup(source: Path, current_ver: str, timestamp: str) -> Path:
    safe_ver = re.sub(r"[^A-Za-z0-9._-]", "_", current_ver)
    backup_dir = source.parent / f"{source.name}-backup-{safe_ver}-{timestamp}"
    if backup_dir.exists():
        backup_dir = source.parent / f"{source.name}-backup-{safe_ver}-{timestamp}-{secrets.token_hex(3)}"
    backup_dir.mkdir(parents=True)
    for directory, dirs, files in os.walk(source, followlinks=False):
        parent = Path(directory)
        dirs[:] = [d for d in dirs if d not in IGNORED_BACKUP_DIRS and not (parent / d).is_symlink()]
        rel_dir = parent.relative_to(source)
        target_dir = backup_dir / rel_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        for name in files:
            src_file = parent / name
            if src_file.is_symlink():
                continue
            shutil.copy2(src_file, target_dir / name)
    return backup_dir


def _atomic_copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.parent / f".{dst.name}.stiller-upd-{secrets.token_hex(4)}.tmp"
    try:
        shutil.copy2(src, tmp)
        if os.name != "nt" and dst.suffix == ".sh":
            os.chmod(tmp, 0o755)
        os.replace(tmp, dst)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _apply_staged_source(staged_root: Path, source: Path, old_manifest_paths: set[str], new_manifest_paths: set[str]) -> None:
    # Copy all files from staged_root (including SOURCE-PACKAGE-MANIFEST.json)
    for directory, dirs, files in os.walk(staged_root, followlinks=False):
        parent = Path(directory)
        dirs[:] = [d for d in dirs if d not in IGNORED_BACKUP_DIRS]
        rel_dir = parent.relative_to(staged_root)
        for name in files:
            src_file = parent / name
            rel_file = (rel_dir / name) if rel_dir != Path(".") else Path(name)
            _atomic_copy_file(src_file, source / rel_file)

    # Remove obsolete tracked files from old manifest that are absent in new release
    obsolete = sorted(old_manifest_paths - new_manifest_paths)
    for rel in obsolete:
        target = source / Path(*PurePosixPath(rel).parts)
        if target.is_file():
            target.unlink()
            cur = target.parent
            while cur != source and source in cur.parents:
                try:
                    cur.rmdir()
                except OSError:
                    break
                cur = cur.parent


def _restore_source_backup(source: Path, source_backup: Path, added_paths: set[str],
                           installer_json_path: Path | None, old_installer_bytes: bytes | None) -> None:
    # Remove newly added files that didn't exist before
    for rel in sorted(added_paths):
        target = source / Path(*PurePosixPath(rel).parts)
        if target.is_file():
            try:
                target.unlink()
            except OSError:
                pass
            cur = target.parent
            while cur != source and source in cur.parents:
                try:
                    cur.rmdir()
                except OSError:
                    break
                cur = cur.parent

    # Restore backed-up files
    for directory, dirs, files in os.walk(source_backup, followlinks=False):
        parent = Path(directory)
        rel_dir = parent.relative_to(source_backup)
        for name in files:
            src_file = parent / name
            rel_file = (rel_dir / name) if rel_dir != Path(".") else Path(name)
            try:
                _atomic_copy_file(src_file, source / rel_file)
            except OSError:
                pass

    if installer_json_path is not None and old_installer_bytes is not None:
        try:
            tmp = installer_json_path.parent / f".installer-restore-{secrets.token_hex(4)}.tmp"
            tmp.write_bytes(old_installer_bytes)
            os.replace(tmp, installer_json_path)
        except OSError:
            pass


def _detect_lock_name(source: Path, installer_mod, installer_json_path: Path | None) -> str | None:
    """Best-effort platform lockfile lookup without failing on launcher Python version mismatch."""
    if installer_json_path is not None and installer_json_path.is_file():
        try:
            marker = json.loads(installer_json_path.read_text(encoding="utf-8"))
            lock = marker.get("lock") if isinstance(marker, dict) else None
            if isinstance(lock, str) and lock.strip() and (source / lock.strip()).is_file():
                return lock.strip()
        except (OSError, UnicodeError, json.JSONDecodeError):
            pass
    try:
        return installer_mod.select_lock()
    except Exception:
        return None


def _sync_installer_marker(installer_json_path: Path, source: Path, lock_name: str | None) -> None:
    if not installer_json_path.is_file():
        return
    try:
        marker = json.loads(installer_json_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return
    if not isinstance(marker, dict) or marker.get("format") != "stiller-installer/1":
        return
    resolved_source = str(source.resolve())
    target_lock = lock_name or marker.get("lock")
    if marker.get("source") == resolved_source and marker.get("lock") == target_lock:
        return
    marker["source"] = resolved_source
    if target_lock:
        marker["lock"] = target_lock
    tmp = installer_json_path.parent / f".installer-{secrets.token_hex(4)}.tmp"
    tmp.write_text(json.dumps(marker, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, installer_json_path)


def _pip_env(proxy: str | None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("STBRAIN_") and k not in ("PYTHONPATH", "PYTHONHOME")}
    env.update({"PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"})
    if proxy:
        env["HTTP_PROXY"] = env["http_proxy"] = proxy
        env["HTTPS_PROXY"] = env["https_proxy"] = proxy
    return env


def run_update(
    *,
    source: Path = ROOT,
    private_dir: Path | None = None,
    no_private: bool = False,
    check_only: bool = False,
    yes: bool = False,
    force: bool = False,
    tag: str | None = None,
    proxy: str | None = None,
    mirror: str | None = None,
    api_url: str | None = None,
    skip_deps: bool = False,
    pip_runner=None,
    post_check_runner=None,
) -> dict:
    source = source.expanduser().resolve()
    current_ver = read_local_version(source)
    print(f"当前 ST 版本：{current_ver}", flush=True)
    print("正在检查 GitHub 最新正式版本...", flush=True)

    release = fetch_release(tag=tag, api_url=api_url, proxy=proxy, current_ver=current_ver)
    latest_tag = str(release.get("tag_name", "")).strip()
    latest_ver = latest_tag.lstrip("v")
    release_name = str(release.get("name") or latest_tag).strip()
    release_body = str(release.get("body") or "").strip()

    is_newer = version_is_newer(latest_ver, current_ver)
    print(f"最新正式版本：{latest_ver}（{release_name}）", flush=True)
    if release_body:
        preview_lines = release_body.splitlines()[:8]
        print("\n--- 更新说明 ---", flush=True)
        for line in preview_lines:
            print(line, flush=True)
        if len(release_body.splitlines()) > 8:
            print("...（完整说明见 GitHub 发布页）", flush=True)
        print("----------------\n", flush=True)

    if check_only:
        if is_newer:
            print(f"发现新版本 {latest_ver}！直接运行本工具（不加 --check）即可一键更新。", flush=True)
        else:
            print("当前已是最新版本，无需更新。", flush=True)
        return {
            "checked": True, "updated": False, "update_available": is_newer,
            "current_version": current_ver, "latest_version": latest_ver,
        }

    if not is_newer and not force and not tag:
        print("当前已是最新版本，无需更新。", flush=True)
        return {
            "checked": True, "updated": False, "update_available": False,
            "current_version": current_ver, "latest_version": latest_ver,
        }

    private = detect_private_dir(private_dir, source, no_private=no_private)
    if not yes and sys.stdin.isatty():
        answer = input(f"准备将 ST 从 {current_ver} 更新到 {latest_ver}，按回车继续（输入 n 取消）：").strip().lower()
        if answer in ("n", "no"):
            print("已取消更新，原程序和数据未改动。", flush=True)
            return {
                "checked": True, "updated": False, "cancelled": True,
                "current_version": current_ver, "latest_version": latest_ver,
            }

    # Check if ST is still running BEFORE downloading/modifying anything
    config = None
    if private is not None:
        ops = _load_script(source, "stiller_ops")
        try:
            config = ops.load_private_config(private / "config.env", root=source)
        except ops.OperationError as exc:
            raise UpdateError(f"读取私有配置失败，未改动任何文件（原因：{exc}）。") from None
        try:
            ops.check_ports_stopped(config)
        except ops.OperationError:
            raise UpdateError("检测到 ST 正在运行，请先关闭 ST 的运行窗口（按 Ctrl+C 停止），然后再重试更新。原程序和数据均未改动。") from None

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    with tempfile.TemporaryDirectory(prefix="stiller-update-") as tmp_dir:
        staged_root, verify_mode, zip_sha256 = download_and_extract_release(
            release, Path(tmp_dir), proxy=proxy, mirror=mirror,
            current_ver=current_ver, source_root=source,
        )

        # Snapshot old state before mutating anything
        old_manifest_paths = set(read_manifest_map(source).keys())
        new_manifest_paths = set(read_manifest_map(staged_root).keys())

        installer_json_path = (private / "installer.json") if private is not None else None
        old_installer_bytes = (
            installer_json_path.read_bytes()
            if installer_json_path is not None and installer_json_path.is_file()
            else None
        )

        installer_mod = _load_script(source, "install_stiller")
        old_lock_name = _detect_lock_name(source, installer_mod, installer_json_path)
        old_lock_bytes = (
            (source / old_lock_name).read_bytes()
            if old_lock_name and (source / old_lock_name).is_file()
            else None
        )

        # Real Protection 1: Back up databases + old source before touching live files
        db_backup_dir = None
        if private is not None and config is not None:
            print("正在更新前自动备份数据库...", flush=True)
            db_backup_dir = _backup_existing_databases(source, private, config, current_ver, timestamp)
            if db_backup_dir is not None:
                print(f"数据库备份完成：{db_backup_dir}", flush=True)

        print("正在备份当前程序代码...", flush=True)
        source_backup_dir = _copy_source_backup(source, current_ver, timestamp)
        print(f"旧代码备份完成：{source_backup_dir}", flush=True)

        added_paths = new_manifest_paths - old_manifest_paths
        deps_updated = False
        try:
            print("正在写入新版本文件...", flush=True)
            _apply_staged_source(staged_root, source, old_manifest_paths, new_manifest_paths)

            manifest_problems = verify_manifest_files(source)
            if manifest_problems:
                raise UpdateError("写入新文件后完整性校验未通过：" + "；".join(manifest_problems[:3]))

            new_installer_mod = _load_script(source, "install_stiller")
            new_lock_name = _detect_lock_name(source, new_installer_mod, installer_json_path) or old_lock_name
            new_lock_bytes = (
                (source / new_lock_name).read_bytes()
                if new_lock_name and (source / new_lock_name).is_file()
                else None
            )

            if private is not None:
                if installer_json_path is not None:
                    _sync_installer_marker(installer_json_path, source, new_lock_name)

                venv_py = new_installer_mod.venv_python(private)
                lock_changed = bool(new_lock_name) and (
                    (old_lock_name != new_lock_name) or (old_lock_bytes != new_lock_bytes)
                )
                if lock_changed and not skip_deps and venv_py.is_file() and (source / new_lock_name).is_file():
                    print("检测到依赖清单有更新，正在原虚拟环境中增量安装依赖...", flush=True)
                    pip_cmd = [
                        str(venv_py), "-m", "pip", "install",
                        "--require-hashes", "--only-binary=:all:", "--no-deps",
                        "-r", str(source / new_lock_name),
                    ]
                    if pip_runner is not None:
                        rc = pip_runner(pip_cmd, source, _pip_env(proxy))
                    else:
                        proc = subprocess.run(pip_cmd, cwd=source, env=_pip_env(proxy), check=False)
                        rc = proc.returncode
                    if rc != 0:
                        raise UpdateError("更新 Python 依赖失败（可能是网络或代理原因）。请检查网络后重试。")
                    deps_updated = True
                elif not lock_changed:
                    print("依赖未变化，跳过 pip 安装。", flush=True)

                # Refresh connection file safely (best-effort, never blocks update)
                try:
                    new_config = new_installer_mod.read_installation(private, root=source)
                    new_installer_mod.refresh_connection_file(new_config, private, root=source)
                except Exception:
                    pass

                # Post-update quick sanity check
                if venv_py.is_file():
                    check_cmd = [
                        str(venv_py), "-B", str(source / "scripts" / "stiller_ops.py"),
                        "check", "--config", str(private / "config.env"),
                    ]
                    if post_check_runner is not None:
                        check_rc = post_check_runner(check_cmd, source)
                    else:
                        proc = subprocess.run(
                            check_cmd, cwd=source, env=_pip_env(None),
                            capture_output=True, text=True, timeout=60, check=False,
                        )
                        check_rc = proc.returncode
                    if check_rc != 0:
                        raise UpdateError("更新后本地自检未通过。")
        except Exception as exc:
            print("更新过程中出现问题，正在自动恢复到旧版本...", file=sys.stderr, flush=True)
            _restore_source_backup(source, source_backup_dir, added_paths, installer_json_path, old_installer_bytes)
            print(f"已自动恢复为原来的 {current_ver} 版本，你的记忆、配置和原程序完好无损。", file=sys.stderr, flush=True)
            if isinstance(exc, UpdateError):
                raise
            if isinstance(exc, PermissionError):
                raise UpdateError("有文件正被其他程序占用，无法覆盖。请关闭占用窗口或杀毒软件拦截后重试（已自动恢复原版本）。") from None
            raise UpdateError(f"更新失败，已自动恢复原版本（详情：{type(exc).__name__}）。") from None

    final_ver = read_local_version(source)
    print("\n========================================", flush=True)
    print(f"更新完成！当前版本：{final_ver}", flush=True)
    if db_backup_dir is not None:
        print(f"更新前数据库备份：{db_backup_dir}", flush=True)
    print(f"旧版本代码备份：{source_backup_dir}", flush=True)
    print("现在可以照常启动 ST 了。确认新版本正常后，旧代码备份可按需自行清理。", flush=True)
    print("========================================", flush=True)
    return {
        "checked": True,
        "updated": True,
        "previous_version": current_ver,
        "current_version": final_ver,
        "verification": verify_mode,
        "zip_sha256": zip_sha256,
        "deps_updated": deps_updated,
        "db_backup": str(db_backup_dir) if db_backup_dir else None,
        "source_backup": str(source_backup_dir),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="StillerBrain 桌面一键更新工具（无需 Git，更新前自动备份）")
    parser.add_argument("--check", action="store_true", help="只检查是否有新版本，不执行更新")
    parser.add_argument("--directory", type=Path, help="ST 私有目录路径（默认自动识别 ~/StillerBrain-private）")
    parser.add_argument("--no-private", action="store_true", help="只更新源码，不联动私有目录")
    parser.add_argument("--yes", "-y", action="store_true", help="跳过确认提示，直接更新")
    parser.add_argument("--force", action="store_true", help="即使已是最新版本也强制重新拉取覆盖")
    parser.add_argument("--tag", help="指定更新到某个正式版本标签（例如 v1.0.3）")
    parser.add_argument("--proxy", help="HTTP/HTTPS 代理地址（例如 http://127.0.0.1:7890）")
    parser.add_argument("--mirror", help="GitHub 下载加速前缀（例如 https://gh-proxy.com/）")
    parser.add_argument("--api-url", help="自定义 GitHub Releases API 地址（测试或自建代理用）")
    parser.add_argument("--source", type=Path, default=ROOT, help=argparse.SUPPRESS)
    parser.add_argument("--skip-deps", action="store_true", help="跳过虚拟环境依赖同步")
    args = parser.parse_args(argv)
    try:
        run_update(
            source=args.source,
            private_dir=args.directory,
            no_private=args.no_private,
            check_only=args.check,
            yes=args.yes,
            force=args.force,
            tag=args.tag,
            proxy=args.proxy,
            mirror=args.mirror,
            api_url=args.api_url,
            skip_deps=args.skip_deps,
        )
        return 0
    except KeyboardInterrupt:
        print("\n已手动中断更新。", file=sys.stderr)
        return 130
    except UpdateError as exc:
        print(f"\n更新未完成：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
