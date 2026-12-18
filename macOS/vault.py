"""每个星海桌面实例只保存一份 ST 设备授权，使用 macOS 登录钥匙串。"""
import json
import re
import threading
from urllib.parse import urlsplit

_APP = "org.orbis.StarSea"
_LOCK = threading.Lock()
_REQUIRED = {"base", "deviceId", "requestId", "token", "state"}
_ALLOWED = _REQUIRED | {"revokeId", "proof"}


class VaultError(Exception):
    """适合在连接设置页展示的错误。"""


def _checked(data):
    message = "星海设备授权格式有误，请检查 ST 连接。"
    if type(data) is not dict or not _REQUIRED <= data.keys() <= _ALLOWED:
        raise VaultError(message)
    if any(type(value) is not str for value in data.values()):
        raise VaultError(message)
    if data["state"] not in ("pending", "active", "revoking"):
        raise VaultError(message)
    if not re.fullmatch(r"orb_atlas_[A-Za-z0-9_-]{43}", data["token"]):
        raise VaultError(message)
    for field in ("deviceId", "requestId", "revokeId"):
        if field in data and not re.fullmatch(r"[0-9a-f]{32}", data[field]):
            raise VaultError(message)
    if "proof" in data and not re.fullmatch(r"[0-9a-f]{64}", data["proof"]):
        raise VaultError(message)
    base = data["base"]
    try:
        url = urlsplit(base)
        if not (url.scheme in ("https", "http") and url.hostname and url.port != 0
                and re.fullmatch(r"[!-~]{1,2048}", base)
                and not any(x in base for x in ("@", "?", "#", "%", "\\"))
                and url.path.endswith("/v1")):
            raise VaultError(message)
    except ValueError:
        raise VaultError(message) from None
    return data


class Vault:
    """Save one device grant in the login Keychain on the session worker."""
    def __init__(self, backend=None):
        if backend is None:
            import Security as backend
            from Foundation import NSData
            self._data = lambda raw: NSData.dataWithBytes_length_(raw, len(raw))
        else:
            self._data = bytes
        self.sec = backend
        self.query = {
            backend.kSecClass: backend.kSecClassGenericPassword,
            backend.kSecAttrService: _APP + '.atlas.device.v1',
            backend.kSecAttrAccount: 'ST',
        }

    def _read(self):
        sec = self.sec
        status, value = sec.SecItemCopyMatching({
            **self.query, sec.kSecReturnData: True, sec.kSecMatchLimit: sec.kSecMatchLimitOne,
        }, None)
        if status == sec.errSecItemNotFound:
            return None
        if status != sec.errSecSuccess or value is None:
            raise VaultError('请解锁登录钥匙串，允许星海读取设备授权后重试。')
        return bytes(value)

    def load(self):
        with _LOCK:
            raw = self._read()
        if raw is None:
            return None
        try:
            return _checked(json.loads(raw))
        except (ValueError, RecursionError):
            raise VaultError('钥匙串中的星海授权格式有误。') from None

    def save(self, data):
        raw = json.dumps(_checked(data), separators=(',', ':'), sort_keys=True).encode('utf-8')
        sec = self.sec
        update = {sec.kSecValueData: self._data(raw), sec.kSecAttrLabel: '星海桌面 · ST 设备授权'}
        with _LOCK:
            status = sec.SecItemUpdate(self.query, update)
            if status == sec.errSecItemNotFound:
                status, _ = sec.SecItemAdd({**self.query, **update}, None)
            if status != sec.errSecSuccess or self._read() != raw:
                raise VaultError('请解锁登录钥匙串，允许星海保存设备授权后重试。')

    def clear(self):
        sec = self.sec
        with _LOCK:
            status = sec.SecItemDelete(self.query)
            if status not in (sec.errSecSuccess, sec.errSecItemNotFound) or self._read() is not None:
                raise VaultError('请允许星海从登录钥匙串中移除设备授权后重试。')
