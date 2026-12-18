"""星海桌面离线配对。电脑生成邀请，手机返回加密回执，宿主完成人工确认。"""
import base64
import hashlib
import json
import re
import secrets
import struct
import time
import zlib

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from atlas_client import AtlasError, normalize
from vendor.qrcodegen import QrCode


class PairError(Exception):
    """界面可显示的配对错误。"""


def _b64(blob):
    return base64.urlsafe_b64encode(blob).rstrip(b"=").decode("ascii")


def _code(digest):
    return f"{int.from_bytes(digest[:4], 'big') % 1000000:06d}"


def _qr_uri(text):
    # Generate an integer-scaled monochrome PNG including the quiet zone.
    qr = QrCode.encode_binary(text.encode("ascii"), QrCode.Ecc.MEDIUM)
    n, margin, scale = qr.get_size(), 4, 6
    width = (n + 2 * margin) * scale
    blank = b"\xff" * (margin * scale)
    pad = (b"\0" + b"\xff" * width) * (margin * scale)
    rows = [pad]
    for y in range(n):
        row = b"".join((b"\0" if qr.get_module(x, y) else b"\xff") * scale for x in range(n))
        rows.append((b"\0" + blank + row + blank) * scale)
    rows.append(pad)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, width, 8, 0, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def _no_duplicates(items):
    obj = dict(items)
    if len(items) != len(obj):
        raise ValueError
    return obj


class Pairing:
    def __init__(self):
        self._private = ec.generate_private_key(ec.SECP256R1())
        public = self._private.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        self._device = dict(token="orb_atlas_" + secrets.token_urlsafe(32),
                            requestId=secrets.token_hex(16), deviceId=secrets.token_hex(16))
        self.expires = int(time.time()) + 300
        self._deadline = time.monotonic() + 300
        invitation = dict(schema="orbis.st.pair/1", requestId=self._device["requestId"],
                          deviceId=self._device["deviceId"],
                          verifier=hashlib.sha256(self._device["token"].encode("ascii")).hexdigest(),
                          publicKey=_b64(public), expires=self.expires, deviceName="星海桌面", callbacks=[])
        payload = json.dumps(invitation, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        text = "osky1." + _b64(payload)
        self._context = hashlib.sha256(text.encode("ascii")).digest()
        self.code = _code(self._context)
        self.confirm_code = None
        self.qr = _qr_uri(text)

    @property
    def expired(self):
        return time.time() >= self.expires or time.monotonic() >= self._deadline

    def open(self, receipt: str) -> dict:
        self.confirm_code = None
        if self.expired:
            raise PairError("配对码已到期，请刷新二维码。")
        if not isinstance(receipt, str) or not re.fullmatch(r"oskyr1\.[A-Za-z0-9_-]{124,4096}", receipt):
            raise PairError("请粘贴手机生成的完整配对回执。")
        encoded = receipt[7:]
        try:
            raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
            if _b64(raw) != encoded or raw[0] != 4:
                raise ValueError
            peer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw[:65])
            shared = self._private.exchange(ec.ECDH(), peer)
            key = HKDF(algorithm=hashes.SHA256(), length=32, salt=self._context,
                       info=b"orbis.st.pair.receipt/1").derive(shared)
            plain = AESGCM(key).decrypt(raw[65:77], raw[77:], self._context)
            obj = json.loads(plain.decode("utf-8"), object_pairs_hook=_no_duplicates)
            if (type(obj) is not dict or not {"root", "grantId"} <= obj.keys() <= {"root", "grantId", "summaryProof"}
                    or not all(type(v) is str for v in obj.values())
                    or not re.fullmatch("[0-9a-f]{32}", obj["grantId"])):
                raise ValueError
            item = dict(self._device, base=normalize(obj["root"]), state="active")
            if "summaryProof" in obj:
                if not re.fullmatch("[0-9a-f]{64}", obj["summaryProof"]):
                    raise ValueError
                item["proof"] = obj["summaryProof"]
        except (ValueError, InvalidTag, AtlasError, RecursionError):
            raise PairError("回执与当前二维码不匹配，请核对后重试。") from None
        self.confirm_code = _code(hashlib.sha256(receipt.encode("ascii")).digest())
        return item
