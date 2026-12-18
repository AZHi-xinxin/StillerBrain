"""每个星海桌面实例只保存一份 ST 设备授权，使用系统 Secret Service。"""
import json
import re
import threading
from urllib.parse import urlsplit

import gi

gi.require_version("Secret", "1")
from gi.repository import GLib, Secret


_APP = "org.orbis.atlas.desktop"
_SCHEMA = Secret.Schema.new(
    _APP + ".grant.v1", Secret.SchemaFlags.NONE,
    {"application": Secret.SchemaAttributeType.STRING},
)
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
    """同步操作，请在桌面应用的 ST 工作线程调用。"""

    def __init__(self, *, app_id=_APP):
        if not re.fullmatch(re.escape(_APP) + r"(?:\.test\.[0-9a-f]{32})?", app_id):
            raise VaultError("星海应用标识有误。")
        self._attrs = {"application": app_id}
        self._label = "记忆星海 · ST 桌面设备授权" + ("（测试）" if app_id != _APP else "")

    def load(self) -> dict | None:
        with _LOCK:
            try:
                raw = Secret.password_lookup_sync(_SCHEMA, self._attrs, None)
                if raw is None:
                    # A locked item must not be mistaken for a new installation.
                    if self._exists():
                        raise VaultError("请解锁系统密钥环后重试。")
                    return None
                return _checked(json.loads(raw))
            except GLib.Error:
                raise VaultError("读取星海设备授权失败，请检查系统密钥环。") from None
            except (ValueError, RecursionError):
                raise VaultError("密钥环中的星海设备授权格式有误。") from None

    def _exists(self):
        return bool(Secret.password_search_sync(
            _SCHEMA, self._attrs, Secret.SearchFlags.ALL, None))

    def save(self, data: dict) -> None:
        if type(data) is not dict:
            raise VaultError("星海设备授权格式有误。")
        raw = json.dumps(_checked(data.copy()), separators=(",", ":"), sort_keys=True)
        with _LOCK:
            try:
                ok = Secret.password_store_sync(
                    _SCHEMA, self._attrs, Secret.COLLECTION_DEFAULT, self._label, raw, None)
                if not ok or Secret.password_lookup_sync(_SCHEMA, self._attrs, None) != raw:
                    raise VaultError("请解锁系统密钥环后重新保存。")
            except GLib.Error:
                raise VaultError("保存星海设备授权失败，请检查系统密钥环。") from None

    def clear(self) -> None:
        with _LOCK:
            try:
                Secret.password_clear_sync(_SCHEMA, self._attrs, None)
                if self._exists():
                    raise VaultError("请解锁系统密钥环后重新解除绑定。")
            except GLib.Error:
                raise VaultError("清除星海设备授权失败，请检查系统密钥环。") from None
