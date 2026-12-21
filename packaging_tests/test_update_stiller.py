"""Unit and local-loopback tests for ST version exposure and one-click updaters."""
from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def _load(rel: str, name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


updater = _load("scripts/update_stiller.py", "test_update_stiller_mod")
installer = _load("scripts/install_stiller.py", "test_install_stiller_mod")
ops = _load("scripts/stiller_ops.py", "test_stiller_ops_mod")
phone = _load("scripts/install_phone.py", "test_install_phone_mod")
checker = _load("scripts/check_source_package.py", "test_check_source_pkg_mod")


def _write_manifest(root: Path, version: str) -> None:
    files, errors = checker.inventory(root)
    if errors:
        raise AssertionError(f"Synthetic source has package errors: {errors}")
    rows = []
    for rel in sorted(files):
        if rel == checker.MANIFEST:
            continue
        rows.append({"path": rel, "sha256": hashlib.sha256(files[rel].read_bytes()).hexdigest()})
    payload = {
        "format": "stiller-source-package/1",
        "distribution": "open-source-stable-release",
        "version": version,
        "files": rows,
    }
    (root / checker.MANIFEST).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _build_synthetic_source(target: Path, version: str, *, extra_files: dict[str, str] | None = None,
                            lock_suffix: str = "") -> None:
    """Create a minimal valid ST source tree that passes check_source_package.py."""
    target.mkdir(parents=True, exist_ok=True)
    # Copy real required scripts/docs so updater & installer & ops work end-to-end
    for rel in checker.REQUIRED:
        src = ROOT / rel
        dst = target / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    for extra in ("scripts/stiller_ops.py", "scripts/atlas_config.py", "scripts/configure_self_password.py",
                  "scripts/check_source_package.py", "scripts/update_stiller.py", "scripts/windows_process_job.py"):
        src = ROOT / extra
        dst = target / extra
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    state = json.loads((ROOT / "release-state.json").read_text(encoding="utf-8"))
    state["version"] = version
    (target / "release-state.json").write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if lock_suffix:
        lock_name = installer.select_lock()
        lock_path = target / lock_name
        lock_path.write_text(lock_path.read_text(encoding="utf-8") + f"\n# {lock_suffix}\n", encoding="utf-8")
    if extra_files:
        for rel, content in extra_files.items():
            dst = target / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(content, encoding="utf-8")
    _write_manifest(target, version)


def _zip_directory(source: Path, zip_path: Path, *, wrap_dir: str | None = None) -> str:
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(source.rglob("*")):
            if path.is_file():
                rel = path.relative_to(source).as_posix()
                arcname = f"{wrap_dir}/{rel}" if wrap_dir else rel
                zf.write(path, arcname)
    return hashlib.sha256(zip_path.read_bytes()).hexdigest()


def _create_synthetic_private(private: Path, source: Path, ports: tuple[int, int, int], *,
                              create_dbs: bool = True) -> dict[str, str]:
    config = installer.create_installation(
        private, "https://example.invalid/v1", "synthetic-model", "synthetic-secret-key", ports, root=source
    )
    venv_py = installer.venv_python(private)
    venv_py.parent.mkdir(parents=True, exist_ok=True)
    venv_py.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    if os.name != "nt":
        os.chmod(venv_py, 0o755)
    if create_dbs:
        for key in ops.DATABASES.values():
            db = Path(config[key])
            with sqlite3.connect(db) as conn:
                conn.execute("CREATE TABLE synthetic_note (id INTEGER PRIMARY KEY, body TEXT)")
                conn.execute("INSERT INTO synthetic_note (body) VALUES ('hello-memory')")
                conn.commit()
    return config


class _ReleaseServer:
    def __init__(self, routes: dict[str, tuple[int, bytes, str]]):
        self.routes = routes
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                entry = outer.routes.get(self.path)
                if entry is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                code, body, ctype = entry
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):  # noqa: A002
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()


def _free_ports() -> tuple[int, int, int]:
    socks = []
    ports = []
    try:
        for _ in range(3):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.bind(("127.0.0.1", 0))
            ports.append(s.getsockname()[1])
            socks.append(s)
        return tuple(ports)
    finally:
        for s in socks:
            s.close()


class VersionAndHealthTests(unittest.TestCase):
    def test_version_helpers(self):
        from runtime import version as ver_mod
        self.assertEqual(ver_mod.read_version(ROOT), ver_mod.current_version())
        self.assertRegex(ver_mod.current_version(), r"^\d+\.\d+\.\d+$")
        self.assertTrue(ver_mod.version_is_newer("v1.0.4", "1.0.3"))
        self.assertTrue(ver_mod.version_is_newer("1.1.0", "1.0.9"))
        self.assertFalse(ver_mod.version_is_newer("1.0.3", "1.0.3"))
        self.assertFalse(ver_mod.version_is_newer("1.0.2", "1.0.3"))
        self.assertFalse(ver_mod.version_is_newer("invalid", "1.0.3"))

    def test_current_release_source_with_atlas_downloads(self):
        version = updater.read_local_version(ROOT)
        metadata = json.loads((ROOT / "source-release-state.json").read_text(encoding="utf-8"))
        self.assertEqual(version, metadata["version"])
        tag = f"v{version}"
        prefix = f"https://github.com/AZHi-xinxin/StillerBrain/releases/download/{tag}/"
        expected = f"StillerBrain-{version}-source.zip"
        for doc in ("README.md", f"RELEASE-NOTES-{version}.md"):
            with self.subTest(doc=doc):
                text = (ROOT / doc).read_text(encoding="utf-8")
                assets = [{"name": part.split(")", 1)[0]} for part in text.split(f"({prefix}")[1:]]
                files = {asset["name"] for asset in assets}
                self.assertIn("SHA256SUMS.txt", files)
                for platform in ("Android", "Linux", "Clients"):
                    self.assertTrue(any(name.startswith(f"StillerBrain-Atlas-{platform}-") for name in files))
                release = {"tag_name": tag, "assets": list(reversed(assets))}
                self.assertEqual(expected, updater.select_source_zip_asset(release)["name"])

    def test_control_health_includes_version(self):
        from mcp_server.control_server import ControlApplication
        from runtime import ModuleOneOnboardingStore
        from runtime.version import current_version

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "main.db"
            onboarding = ModuleOneOnboardingStore(
                db, capability_secret=b"synthetic-capability-secret-0123456789abcdef"
            )
            app = ControlApplication(
                onboarding,
                owner_id="ai:test",
                model_id="model:test",
                host_token="host-secret-token-that-is-definitely-longer-than-32",
                human_token="human-secret-token-that-is-definitely-longer-than-32",
                human_actor_id="human:test",
            )
            status, body = app.handle("GET", "/health")
            self.assertEqual(200, status)
            self.assertTrue(body["ok"])
            self.assertEqual(current_version(), body["version"])

    def test_gateway_health_includes_version(self):
        from stillerbrain_gateway.server import _GatewayHandler
        from runtime.version import current_version

        captured = {}

        class FakeHandler:
            path = "/health"
            headers = {}

            def _json(self, code, payload):
                captured["code"] = code
                captured["payload"] = payload

        with patch("stillerbrain_gateway.server.handle_management_request", return_value=False), \
             patch("stillerbrain_gateway.server.handle_atlas_request", return_value=False):
            _GatewayHandler.do_GET(FakeHandler())
        self.assertEqual(200, captured["code"])
        self.assertTrue(captured["payload"]["ok"])
        self.assertEqual("stillerbrain-gateway", captured["payload"]["service"])
        self.assertEqual(current_version(), captured["payload"]["version"])


class DesktopUpdaterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="st-upd-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.source = self.tmp / "StillerBrain-live"
        self.private = self.tmp / "StillerBrain-private"
        self.new_stage = self.tmp / "new-release-src"
        self.zip_path = self.tmp / "StillerBrain-1.0.9-source.zip"

    def _serve_release(self, zip_sha: str | None, *, include_digest: bool = True,
                       include_sums: bool = False, tag: str = "v1.0.9",
                       zip_bytes: bytes | None = None) -> _ReleaseServer:
        raw_zip = zip_bytes if zip_bytes is not None else self.zip_path.read_bytes()
        srv = _ReleaseServer({})
        asset = {
            "name": "StillerBrain-1.0.9-source.zip",
            "browser_download_url": f"{srv.base}/download/StillerBrain-1.0.9-source.zip",
        }
        if include_digest and zip_sha:
            asset["digest"] = f"sha256:{zip_sha}"
        assets = [asset]
        routes = {
            "/download/StillerBrain-1.0.9-source.zip": (200, raw_zip, "application/zip"),
        }
        if include_sums and zip_sha:
            assets.append({
                "name": "SHA256SUMS.txt",
                "browser_download_url": f"{srv.base}/download/SHA256SUMS.txt",
            })
            routes["/download/SHA256SUMS.txt"] = (
                200, f"{zip_sha}  StillerBrain-1.0.9-source.zip\n".encode("utf-8"), "text/plain"
            )
        release_json = json.dumps({
            "tag_name": tag,
            "name": f"StillerBrain {tag}",
            "body": "新增一键更新测试说明",
            "draft": False,
            "prerelease": False,
            "assets": assets,
        }).encode("utf-8")
        routes["/releases/latest"] = (200, release_json, "application/json")
        srv.routes = routes
        return srv

    def test_mirror_rewriting(self):
        gh = "https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.3/a.zip"
        self.assertEqual("https://mirror.example/" + gh, updater.apply_mirror(gh, "https://mirror.example/"))
        self.assertEqual("http://127.0.0.1:9999/a.zip", updater.apply_mirror("http://127.0.0.1:9999/a.zip", "https://mirror.example"))

    def test_check_only_does_not_mutate(self):
        _build_synthetic_source(self.source, "1.0.3")
        _build_synthetic_source(self.new_stage, "1.0.9")
        sha = _zip_directory(self.new_stage, self.zip_path)
        with self._serve_release(sha) as srv:
            result = updater.run_update(
                source=self.source, no_private=True, check_only=True, api_url=f"{srv.base}/releases/latest"
            )
        self.assertTrue(result["update_available"])
        self.assertFalse(result["updated"])
        self.assertEqual("1.0.3", updater.read_local_version(self.source))

    def test_full_update_with_db_backup_source_backup_installer_sync_and_preserves_user_note(self):
        _build_synthetic_source(self.source, "1.0.3", extra_files={"docs/OLD_OBSOLETE.md": "old"})
        ports = _free_ports()
        _create_synthetic_private(self.private, self.source, ports)
        # Simulate moved folder so installer.json source disagrees initially
        marker_path = self.private / "installer.json"
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
        marker["source"] = str(self.tmp / "old-moved-path")
        marker_path.write_text(json.dumps(marker, indent=2) + "\n", encoding="utf-8")
        # User placed a harmless personal note in the source dir
        (self.source / "我的随手记.txt").write_text("do not delete", encoding="utf-8")

        _build_synthetic_source(self.new_stage, "1.0.9", extra_files={"docs/NEW_FEATURE.md": "new"})
        sha = _zip_directory(self.new_stage, self.zip_path, wrap_dir="StillerBrain-1.0.9")

        pip_calls = []
        check_calls = []
        with self._serve_release(sha, include_digest=True) as srv:
            result = updater.run_update(
                source=self.source, private_dir=self.private, yes=True,
                api_url=f"{srv.base}/releases/latest",
                pip_runner=lambda cmd, cwd, env: (pip_calls.append(cmd) or 0),
                post_check_runner=lambda cmd, cwd: (check_calls.append(cmd) or 0),
            )
        self.assertTrue(result["updated"])
        self.assertEqual("1.0.9", updater.read_local_version(self.source))
        self.assertEqual("github-digest", result["verification"])
        self.assertFalse(result["deps_updated"])
        self.assertEqual([], pip_calls)
        self.assertEqual(1, len(check_calls))
        # Obsolete file removed, new file added, personal note preserved
        self.assertFalse((self.source / "docs/OLD_OBSOLETE.md").exists())
        self.assertTrue((self.source / "docs/NEW_FEATURE.md").is_file())
        self.assertEqual("do not delete", (self.source / "我的随手记.txt").read_text(encoding="utf-8"))
        # installer.json synced to current source path
        updated_marker = json.loads(marker_path.read_text(encoding="utf-8"))
        self.assertEqual(str(self.source.resolve()), updated_marker["source"])
        # DB backup verified by stiller_ops.verify_backup
        db_backup = Path(result["db_backup"])
        self.assertTrue(db_backup.is_dir())
        ops.verify_backup(db_backup, root=self.source)
        # Old source backup exists with old version
        src_backup = Path(result["source_backup"])
        self.assertEqual("1.0.3", updater.read_local_version(src_backup))

    def test_fallback_to_sha256sums_and_manifest_only_without_blocking(self):
        _build_synthetic_source(self.source, "1.0.3")
        _build_synthetic_source(self.new_stage, "1.0.9")
        sha = _zip_directory(self.new_stage, self.zip_path)
        # Fallback 1: no API digest -> uses SHA256SUMS.txt
        with self._serve_release(sha, include_digest=False, include_sums=True) as srv:
            res1 = updater.run_update(source=self.source, no_private=True, yes=True, api_url=f"{srv.base}/releases/latest")
        self.assertEqual("sha256sums", res1["verification"])
        self.assertEqual("1.0.9", updater.read_local_version(self.source))

        # Fallback 2: neither API digest nor SHA256SUMS.txt -> uses built-in manifest and still succeeds
        _build_synthetic_source(self.new_stage, "1.0.10")
        sha2 = _zip_directory(self.new_stage, self.zip_path)
        with self._serve_release(sha2, include_digest=False, include_sums=False, tag="v1.0.10") as srv:
            res2 = updater.run_update(source=self.source, no_private=True, yes=True, api_url=f"{srv.base}/releases/latest")
        self.assertEqual("manifest-only", res2["verification"])
        self.assertEqual("1.0.10", updater.read_local_version(self.source))

    def test_corrupted_zip_rejected_without_touching_source(self):
        _build_synthetic_source(self.source, "1.0.3")
        _build_synthetic_source(self.new_stage, "1.0.9")
        sha = _zip_directory(self.new_stage, self.zip_path)
        with self._serve_release(sha, include_digest=True, zip_bytes=b"corrupted-zip-data") as srv:
            with self.assertRaises(updater.UpdateError) as ctx:
                updater.run_update(source=self.source, no_private=True, yes=True, api_url=f"{srv.base}/releases/latest")
        self.assertIn("校验未通过", str(ctx.exception))
        self.assertEqual("1.0.3", updater.read_local_version(self.source))

    def test_running_port_blocks_update_with_plain_chinese_message(self):
        _build_synthetic_source(self.source, "1.0.3")
        ports = _free_ports()
        _create_synthetic_private(self.private, self.source, ports)
        _build_synthetic_source(self.new_stage, "1.0.9")
        sha = _zip_directory(self.new_stage, self.zip_path)
        # Occupy the gateway port
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", ports[2]))
            listener.listen(1)
            with self._serve_release(sha) as srv:
                with self.assertRaises(updater.UpdateError) as ctx:
                    updater.run_update(
                        source=self.source, private_dir=self.private, yes=True,
                        api_url=f"{srv.base}/releases/latest",
                    )
        self.assertIn("ST 正在运行", str(ctx.exception))
        self.assertEqual("1.0.3", updater.read_local_version(self.source))

    def test_lockfile_change_runs_pip_and_post_check_failure_auto_restores(self):
        _build_synthetic_source(self.source, "1.0.3", extra_files={"docs/KEEP_OLD.md": "keep"})
        ports = _free_ports()
        _create_synthetic_private(self.private, self.source, ports)
        old_marker = (self.private / "installer.json").read_bytes()

        _build_synthetic_source(self.new_stage, "1.0.9", extra_files={"docs/ONLY_NEW.md": "new"}, lock_suffix="bumped-dep")
        sha = _zip_directory(self.new_stage, self.zip_path)

        pip_calls = []
        with self._serve_release(sha) as srv:
            with self.assertRaises(updater.UpdateError):
                updater.run_update(
                    source=self.source, private_dir=self.private, yes=True,
                    api_url=f"{srv.base}/releases/latest",
                    pip_runner=lambda cmd, cwd, env: (pip_calls.append(cmd) or 0),
                    post_check_runner=lambda cmd, cwd: 1,
                )
        # pip was invoked because lockfile changed
        self.assertEqual(1, len(pip_calls))
        # Auto-restore brought back 1.0.3, restored old file, removed newly added file, restored installer.json
        self.assertEqual("1.0.3", updater.read_local_version(self.source))
        self.assertTrue((self.source / "docs/KEEP_OLD.md").is_file())
        self.assertFalse((self.source / "docs/ONLY_NEW.md").exists())
        self.assertEqual(old_marker, (self.private / "installer.json").read_bytes())

    def test_zip_slip_rejected(self):
        bad_zip = self.tmp / "evil.zip"
        with zipfile.ZipFile(bad_zip, "w") as zf:
            zf.writestr("../escape.txt", "boom")
        with self.assertRaises(updater.UpdateError):
            updater.extract_release_zip(bad_zip, self.tmp / "out")

    def test_launcher_python_mismatch_reads_lock_from_installer_json_without_blocking(self):
        _build_synthetic_source(self.source, "1.0.3")
        ports = _free_ports()
        _create_synthetic_private(self.private, self.source, ports)
        _build_synthetic_source(self.new_stage, "1.0.9")
        sha = _zip_directory(self.new_stage, self.zip_path)

        # Even if host python's select_lock() rejects the launcher Python version,
        # _detect_lock_name reads the recorded lock from installer.json and proceeds cleanly.
        real_load = updater._load_script

        def load_with_failing_select_lock(root, name):
            mod = real_load(root, name)
            if name == "install_stiller":
                def boom():
                    raise mod.InstallError("simulated launcher version mismatch")
                mod.select_lock = boom
            return mod

        with self._serve_release(sha) as srv, patch.object(updater, "_load_script", side_effect=load_with_failing_select_lock):
            result = updater.run_update(
                source=self.source, private_dir=self.private, yes=True,
                api_url=f"{srv.base}/releases/latest",
                post_check_runner=lambda cmd, cwd: 0,
            )
        self.assertTrue(result["updated"])
        self.assertEqual("1.0.9", updater.read_local_version(self.source))


class PhoneOneClickUpdateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="st-phone-upd-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.prefix = self.tmp / "usr"
        self.source = self.home / "StillerBrain-1.0.3"
        self.state = self.home / "StillerBrain-phone"
        self.new_stage = self.tmp / "new-phone-src"
        self.zip_path = self.tmp / "StillerBrain-1.0.9-source.zip"
        self.home.mkdir(parents=True)
        self.prefix.mkdir(parents=True)
        self.state.mkdir(parents=True)
        _build_synthetic_source(self.source, "1.0.3")
        _build_synthetic_source(self.new_stage, "1.0.9")

    def test_phone_update_preview_exits_zero(self):
        buf = io.StringIO()
        with patch("sys.stdout", buf):
            rc = phone.main(["update"])
        self.assertEqual(0, rc)
        self.assertIn("update", buf.getvalue())

    def test_phone_one_click_update_downloads_and_hands_off_to_upgrade(self):
        sha = _zip_directory(self.new_stage, self.zip_path)
        srv = _ReleaseServer({})
        srv.routes = {
            "/releases/latest": (200, json.dumps({
                "tag_name": "v1.0.9",
                "name": "StillerBrain v1.0.9",
                "draft": False,
                "prerelease": False,
                "assets": [{
                    "name": "StillerBrain-1.0.9-source.zip",
                    "browser_download_url": f"{srv.base}/dl/zip",
                    "digest": f"sha256:{sha}",
                }],
            }).encode("utf-8"), "application/json"),
            "/dl/zip": (200, self.zip_path.read_bytes(), "application/zip"),
        }
        ctx = {
            "source": self.source, "state": self.state, "home": self.home,
            "prefix": self.prefix, "name": phone.DEFAULT_NAME,
        }
        handoff = {}

        def fake_runner(cmd, cwd, env):
            handoff["cmd"] = cmd
            handoff["cwd"] = cwd
            return 0

        with srv:
            res = phone.one_click_update(ctx, api_url=f"{srv.base}/releases/latest", runner=fake_runner)

        self.assertTrue(res["updated"])
        new_source = Path(res["new_source"])
        self.assertTrue(new_source.is_dir())
        self.assertEqual("1.0.9", updater.read_local_version(new_source))
        self.assertEqual(new_source, handoff["cwd"])
        self.assertIn("upgrade", handoff["cmd"])
        self.assertIn("--from-source", handoff["cmd"])
        self.assertIn(str(self.source), handoff["cmd"])
        self.assertIn("--execute", handoff["cmd"])


if __name__ == "__main__":
    unittest.main()
