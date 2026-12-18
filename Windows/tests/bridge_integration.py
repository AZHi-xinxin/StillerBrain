"""Run with Python 3.12, ST gateway test dependencies, a JDK and ZXing core.
Usage: python -I -B tests/bridge_integration.py StillerBrain-1.0.11-source.zip core-3.5.4.jar
"""
from contextlib import closing, contextmanager
import base64
import hashlib
import json
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile
from unittest.mock import patch
import zipfile

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bridge_smoke as smoke


BACKEND_HASH = "ff1445205f4427d303c1cd90af10e02749f09788f4a0fb480a27e9fbebfafd44"
DECODE = """
import com.google.zxing.*;
import com.google.zxing.common.HybridBinarizer;
import com.google.zxing.qrcode.QRCodeReader;
import javax.imageio.ImageIO;
class Decode {
  public static void main(String[] args) throws Exception {
    var img = ImageIO.read(System.in);
    int w = img.getWidth(), h = img.getHeight();
    var src = new RGBLuminanceSource(w, h, img.getRGB(0, 0, w, h, null, 0, w));
    var qr = new QRCodeReader().decode(new BinaryBitmap(new HybridBinarizer(src)));
    System.out.print(qr.getText());
  }
}"""


def decode(data):
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def digest(text):
    return hashlib.sha256(text.encode("ascii")).digest()


def code(text):
    return f"{int.from_bytes(digest(text)[:4], 'big') % 1000000:06d}"


def phone_reply(case, java, invite, address):
    from stillerbrain_gateway.tests.test_atlas_line_endpoint import proof
    png = base64.b64decode(invite["qr"].split(",", 1)[1], validate=True)
    text = subprocess.run(java, input=png, capture_output=True, check=True, timeout=20).stdout.decode("ascii")
    assert text.startswith("osky1.") and code(text) == invite["code"]
    qr = json.loads(decode(text[6:]))
    assert qr["schema"] == "orbis.st.pair/1" and qr["callbacks"] == []
    assert set(qr) == {"schema", "deviceId", "requestId", "verifier", "publicKey", "expires", "deviceName", "callbacks"}
    grant = case.register({"schema": "orbis.st.atlas-register/1",
                           **{k: qr[k] for k in ("deviceId", "requestId", "verifier")}})
    assert grant["status"] == "active"
    peer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), decode(qr["publicKey"]))
    private = ec.generate_private_key(ec.SECP256R1())
    public = private.public_key().public_bytes(serialization.Encoding.X962,
                                               serialization.PublicFormat.UncompressedPoint)
    secret = private.exchange(ec.ECDH(), peer)
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=digest(text),
               info=b"orbis.st.pair.receipt/1").derive(secret)
    iv = secrets.token_bytes(12)
    payload = dict(root=address, grantId=grant["grantId"],
                   summaryProof=proof(case.config.gateway_token, qr["verifier"]))
    sealed = AESGCM(key).encrypt(iv, json.dumps(payload).encode("ascii"), digest(text))
    return "oskyr1." + base64.urlsafe_b64encode(public + iv + sealed).rstrip(b"=").decode("ascii")


@contextmanager
def process(bridge, key):
    with subprocess.Popen(smoke.command(bridge), cwd=bridge, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as job:
        def ask(action, **args):
            job.stdin.write(json.dumps(dict(action=action, **args)).encode("utf-8") + b"\n")
            job.stdin.flush()
            line = job.stdout.readline()
            assert line.endswith(b"\n") and b"orb_atlas_" not in line and key.encode("ascii") not in line
            reply = json.loads(line.decode("utf-8"))
            assert reply is None or (reply["action"] == action and "proof" not in reply)
            return reply

        try:
            yield ask
        finally:
            job.stdin.close()
            job.wait(timeout=15)
            assert job.returncode == 0 and not job.stderr.read() and not job.stdout.read()


def populate(case):
    from stillerbrain_gateway.tests.test_atlas_orbit_endpoint import (
        OWNER, MODEL, STAMP, MERGES, ALIASES, InjectionControlStore, ShortTermMemory)
    from stillerbrain_gateway.tests.test_atlas_line_endpoint import LINE
    case.identity({"active_identity_capsule": ["我是小星。下一句。"]})
    InjectionControlStore(case.database)
    case.app.short_term = ShortTermMemory(ttl_seconds=600)
    case.reply("晚风。夜归。")
    with closing(sqlite3.connect(case.database)) as db, db:
        db.execute("""UPDATE emotion_memories SET summary=?, sensitivity='internal',
                      context_policy='normal', recall_mode='summary_only',
                      default_decision='background_reference', disclosure='summary_only',
                      explicit_request_override='allow_after_confirmation',
                      allow_contexts_json='[]', deny_contexts_json='[]'
                      WHERE memory_id='synthetic-emotion'""", (LINE,))
        db.execute(MERGES)
        db.execute(ALIASES)
        db.execute("INSERT INTO memory_consolidations VALUES(?,?,?,?,?,?,?)",
                   (OWNER, MODEL, "plan", "synthetic-plan", "private-source", STAMP, "private-parent"))
        for n in range(3):
            db.execute("INSERT INTO memory_consolidation_sources VALUES(?,?,?,?,?,?,?)",
                       (OWNER, MODEL, "plan", "study" + str(n), "plan", "synthetic-plan", STAMP))


def exercise(case, bridge, java, path):
    import atlas_client as api
    from vault import Vault
    from runtime.atlas_device_grants import AtlasGrantError
    from stillerbrain_gateway.tests.test_atlas_line_endpoint import LINE

    def offline():
        return patch.object(case.app.atlas, "request", side_effect=AtlasGrantError(503, "atlas_unavailable"))

    def dump():
        with closing(sqlite3.connect(case.database)) as db:
            return list(db.iterdump())

    def check_events(reply):
        assert reply["enabled"] and reply["eventState"] == "ready"
        assert reply["events"]["identity"] == ["我是小星。"]
        assert reply["events"]["transient"][0]["line"] == "晚风。"
        assert reply["events"]["merges"][0]["count"] == 3

    populate(case)
    address = "http://127.0.0.1:" + str(case.server.server_address[1]) + "/v1"
    key = case.config.gateway_token
    store = Vault()
    with process(bridge, key) as ask:
        assert ask("start")["state"] == "empty"
        failed = ask("bind", key="x" * 48, address=address)
        assert failed["state"] == "pending" and failed["error"]
        pending = store.load()
    with process(bridge, key) as ask:
        assert ask("start")["state"] == "pending"
        reply = ask("bind", key=key, address="", enabled=False)
        assert reply["state"] == "active" and reply["eventState"] == "off"
        graph = reply["snapshot"]
        assert len(graph["ids"]) == 3 and LINE not in json.dumps(reply, ensure_ascii=False)
        assert store.load() == dict(pending, state="active")
        baseline = dump()
        i = graph["ids"][next(n for n, s in enumerate(graph["nodes"]) if s["k"] == "emotion")]
        assert ask("line", id=i, nonce=1)["line"] is None
        check_events(ask("summary", key=key, enabled=True))
        assert ask("line", id=i, nonce=2) == {"action": "line", "nonce": 2, "line": LINE}
        assert ask("line", id="c" * 64, nonce=3)["line"] is None
        assert not ask("summary", enabled=False)["enabled"]
        assert "proof" not in store.load() and ask("line", id=i, nonce=4)["line"] is None
        check_events(ask("summary", key=key, enabled=True))
        device = store.load()
        assert key not in device.values() and key.encode("ascii") not in path.read_bytes()
    with process(bridge, key) as ask:
        check_events(ask("start"))
        with offline():
            failed = ask("refresh")
            assert failed["error"] and failed["state"] == "active" and store.load() == device
        check_events(ask("refresh", force=True))
        assert dump() == baseline
        with offline():
            failed = ask("revoke")
            assert failed["error"] and failed["state"] == "revoking"
            assert "proof" not in store.load()
    with process(bridge, key) as ask:
        assert ask("start")["state"] == "revoking"
        assert ask("revoke")["reset"] and not path.exists()
        for operation in (lambda: api.fetch(device), lambda: api.summary(device, device["proof"], i),
                          lambda: api.orbit(device, device["proof"], graph["ids"])):
            try:
                operation()
            except api.AtlasError as e:
                assert e.status == 401
            else:
                raise AssertionError("revocation")
        invitation = ask("pair")
        receipt = phone_reply(case, java, invitation, address)
        assert ask("receipt", receipt=receipt[:-10] + "AAAAAAAAAA")["error"]
        assert not path.exists()
        candidate = ask("receipt", receipt=receipt)
        assert candidate["candidateHost"] == address and candidate["confirmCode"] == code(receipt)
        assert not path.exists()
        check_events(ask("confirmPair"))
        assert ask("line", id=i, nonce=5)["line"] == LINE and path.exists()
        assert ask("pair")["error"]
    with process(bridge, key) as ask:
        check_events(ask("start"))
        api.revoke(store.load(), secrets.token_hex(16))
        failed = ask("refresh")
        assert failed["error"] and failed["reset"]
        assert ask("line", id=i, nonce=6)["line"] is None
        assert ask("forget")["reset"] and not path.exists()


def run(backend, zxing):
    assert hashlib.sha256(backend.read_bytes()).hexdigest() == BACKEND_HASH
    bridge = smoke.DEFAULT_BRIDGE
    smoke.configure(bridge)
    with tempfile.TemporaryDirectory() as directory, smoke.sandbox() as path:
        tmp = Path(directory)
        java_src = tmp / "Decode.java"
        java_src.write_text(DECODE)
        java = ["java", "-Xmx64m", "-Djava.awt.headless=true", "-cp", str(zxing), str(java_src)]
        with zipfile.ZipFile(backend) as archive:
            archive.extractall(tmp)
        sys.path.insert(0, str(tmp / "StillerBrain-1.0.11"))
        from stillerbrain_gateway.tests.test_atlas_orbit_endpoint import OrbitTests
        case = OrbitTests("test_identity_field_order")
        try:
            case.setUp()
            exercise(case, bridge, java, path)
            case.tearDown()
        finally:
            case.doCleanups()
    print("PASS | ST 1.0.11 loopback, manual+QR, 3 stars, line and orbit, unchanged database on reads,"
          " reconnect, resume revoke, 3 revoked routes HTTP 401, forget, no model calls")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run with Python assertions enabled")
    run(*map(Path, sys.argv[1:]))
