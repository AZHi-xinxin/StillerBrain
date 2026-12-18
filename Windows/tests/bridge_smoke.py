r"""Run bridge\python.exe -I -B tests\bridge_smoke.py [bridge-directory] in a test copy."""
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile


DEFAULT_BRIDGE = Path(__file__).resolve().parents[1] / "bridge"


def configure(bridge):
    sys.path.insert(0, str(bridge))
    if os.name != "nt":
        # A deterministic emulator only for the disposable cross-platform test fixture.
        import vault
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        cipher = AESGCM(hashlib.sha256(b"temporary bridge test").digest())

        def emulate(raw, *, decrypt):
            if decrypt:
                try:
                    return cipher.decrypt(raw[:12], raw[12:], None)
                except Exception:
                    raise OSError from None
            iv = secrets.token_bytes(12)
            return iv + cipher.encrypt(iv, raw, None)

        vault._dpapi = emulate


@contextmanager
def sandbox():
    old = os.environ.get("LOCALAPPDATA")
    with tempfile.TemporaryDirectory(prefix="星海 测试-") as directory:
        os.environ["LOCALAPPDATA"] = directory
        try:
            yield Path(directory) / "StillerBrain" / "Atlas" / "grant.dpapi"
        finally:
            if old is None:
                os.environ.pop("LOCALAPPDATA", None)
            else:
                os.environ["LOCALAPPDATA"] = old


def command(bridge):
    embedded = bridge / "python.exe"
    if os.name == "nt" and embedded.exists():
        return [str(embedded), "-I", "-B", "-u", "worker.py"]
    return [sys.executable, "-I", "-B", "-u", str(Path(__file__).resolve()), "--worker", str(bridge)]


def run(bridge, requests):
    raw = b"".join((r if isinstance(r, bytes) else json.dumps(r, ensure_ascii=False).encode("utf-8"))
                   + b"\r\n" for r in requests)
    job = subprocess.run(command(bridge), cwd=bridge, input=raw, capture_output=True, timeout=30)
    assert job.returncode == 0 and not job.stderr
    lines = job.stdout.splitlines()
    assert len(lines) == len(requests)
    assert b"orb_atlas_" not in job.stdout
    return [json.loads(line.decode("utf-8")) for line in lines]


def rejected(operation):
    from vault import VaultError
    try:
        operation()
    except VaultError:
        return
    raise AssertionError("Expected VaultError")


def check_stream():
    from worker import serve

    class ShortWriter(io.BytesIO):
        def write(self, data):
            return super().write(data[:3072])

    class Synthetic:
        def handle(self, request):
            if request["action"] == "bind":
                raise ValueError(request["key"])
            return {"action": "refresh", "ids": [f"{i:064x}" for i in range(2000)]}

    sink = ShortWriter()
    source = io.BytesIO(b'{"action":"bind","key":"private-test"}\n{"action":"refresh"}\n')
    serve(Synthetic(), source, sink)
    failure, graph = sink.getvalue().splitlines()
    assert b"private-test" not in failure and json.loads(failure)["state"] == "locked"
    assert len(json.loads(graph)["ids"]) == 2000


def check(bridge):
    configure(bridge)
    from atlas_client import new_device
    import vault

    check_stream()
    with sandbox() as path:
        store = vault.Vault()
        assert vault._path() == path and store.load() is None
        first, = run(bridge, [b'\xef\xbb\xbf{"action":"start"}'])
        assert first["state"] == "empty"
        malformed = [b"", b"\xff", b"{", [], None, {"action": []}, {"action": "exec"},
                     b'{"action":"forget","action":"start"}', b'{"action":"forget","x":NaN}',
                     {"action": "line", "id": "star", "nonce": True},
                     {"action": "line", "id": 0, "nonce": 2},
                     {"action": "start", "x": "星" * 16384}, b"X" * 180000]
        result = run(bridge, malformed + [
            {"action": "start"}, {"action": "pair"}, {"action": "receipt", "receipt": "无效"},
            {"action": "cancelPair"}, {"action": "confirmPair"},
            {"action": "line", "id": "star", "nonce": 4},
            {"action": "line", "id": "star", "nonce": -4},
            {"action": "line", "id": "star", "nonce": 5},
        ])
        assert result[:len(malformed)] == [None] * len(malformed)
        start, pair, receipt, cancel, confirm, *lines = result[len(malformed):]
        assert start["state"] == "empty" and "error" not in start
        assert pair["qr"].startswith("data:image/png;base64,") and len(pair["code"]) == 6
        assert receipt.get("error") and cancel is None and confirm.get("error")
        assert lines == [{"action": "line", "nonce": n, "line": None} for n in (4, -4, 5)]
        assert not path.exists()

        item = dict(new_device("https://example.invalid/v1"), state="pending")
        rejected(lambda: store.save(dict(item, key="never persisted")))
        rejected(lambda: store.save(dict(item, state="revoking")))
        assert not path.exists()
        store.save(item)
        assert vault.Vault().load() == item
        original = path.read_bytes()
        assert all(value.encode("utf-8") not in original for value in item.values())

        def fail_replace(*_):
            raise PermissionError

        replace = os.replace
        try:
            os.replace = fail_replace
            rejected(lambda: store.save(dict(item, state="active")))
        finally:
            os.replace = replace
        assert list(path.parent.iterdir()) == [path] and path.read_bytes() == original
        proof = secrets.token_hex(32)
        active = dict(item, state="active", proof=proof)
        store.save(active)
        assert store.load() == active and proof.encode("ascii") not in path.read_bytes()
        path.write_bytes(b"invalid")
        rejected(store.load)
        locked, = run(bridge, [{"action": "start"}])
        assert locked["state"] == "locked" and path.read_bytes() == b"invalid"
        path.write_bytes(original)
        pending, forget, clean = run(bridge, [{"action": "start"}, {"action": "forget"}, {"action": "start"}])
        assert pending["state"] == "pending" and pending["host"] == "example.invalid"
        assert forget["reset"] and clean["state"] == "empty" and not path.exists()
        store.clear()
    print("PASS | temporary vault, encrypted readback, atomic failure, pairing QR, IPC, EOF |",
          "Windows DPAPI" if os.name == "nt" else "test cipher")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run with Python assertions enabled")
    if sys.argv[1:2] == ["--worker"]:
        configure(Path(sys.argv[2]))
        import runpy
        runpy.run_path(str(Path(sys.argv[2]) / "worker.py"), run_name="__main__")
    else:
        check(Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else DEFAULT_BRIDGE)
