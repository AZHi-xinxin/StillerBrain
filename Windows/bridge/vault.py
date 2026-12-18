"""星海桌面设备授权，使用 Windows 当前用户的 DPAPI。"""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import re
import tempfile
import threading

from atlas_client import AtlasError, normalize


_LOCK = threading.Lock()
_REQUIRED = {"base", "deviceId", "requestId", "token", "state"}
_ALLOWED = _REQUIRED | {"revokeId", "proof"}
_MAX_BLOB = 65536
_CRYPTPROTECT_UI_FORBIDDEN = 1
_LOAD_LIBRARY_SEARCH_SYSTEM32 = 0x800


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
    if (data["state"] == "revoking") != ("revokeId" in data):
        raise VaultError(message)
    if not re.fullmatch(r"orb_atlas_[A-Za-z0-9_-]{43}", data["token"]):
        raise VaultError(message)
    for field in ("deviceId", "requestId", "revokeId"):
        if field in data and not re.fullmatch(r"[0-9a-f]{32}", data[field]):
            raise VaultError(message)
    if "proof" in data and (data["state"] != "active" or not re.fullmatch(r"[0-9a-f]{64}", data["proof"])):
        raise VaultError(message)
    try:
        if normalize(data["base"]) != data["base"]:
            raise VaultError(message)
    except AtlasError:
        raise VaultError(message) from None
    return data


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def _dpapi(raw: bytes, *, decrypt: bool) -> bytes:
    if os.name != "nt" or not 0 < len(raw) <= _MAX_BLOB:
        raise VaultError("请使用绑定时的 Windows 账户读取设备授权。")
    crypt = ctypes.WinDLL("crypt32.dll", use_last_error=True, winmode=_LOAD_LIBRARY_SEARCH_SYSTEM32)
    kernel = ctypes.WinDLL("kernel32.dll", use_last_error=True, winmode=_LOAD_LIBRARY_SEARCH_SYSTEM32)
    blob_ptr = ctypes.POINTER(_Blob)
    fn = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    fn.argtypes = (blob_ptr, ctypes.POINTER(wintypes.LPWSTR) if decrypt else wintypes.LPCWSTR,
                   blob_ptr, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, blob_ptr)
    fn.restype = wintypes.BOOL
    free = kernel.LocalFree
    free.argtypes = (ctypes.c_void_p,)
    free.restype = ctypes.c_void_p

    buf = ctypes.create_string_buffer(raw, len(raw))
    source = _Blob(len(raw), ctypes.addressof(buf))
    out = _Blob()
    try:
        if not fn(ctypes.byref(source), None, None, None, None,
                  _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not out.data or not 0 < out.size <= _MAX_BLOB:
            raise VaultError("Windows 设备授权格式有误。")
        return ctypes.string_at(out.data, out.size)
    finally:
        ctypes.memset(source.data, 0, source.size)
        if out.data:
            ctypes.memset(out.data, 0, out.size)
            free(out.data)


def _path():
    home = Path(os.environ.get("LOCALAPPDATA", ""))
    if not home.is_absolute():
        raise VaultError("请检查 Windows 本地应用数据目录。")
    return home / "StillerBrain" / "Atlas" / "grant.dpapi"


class Vault:
    def load(self) -> dict | None:
        with _LOCK:
            try:
                try:
                    with _path().open("rb") as source:
                        sealed = source.read(_MAX_BLOB + 1)
                except FileNotFoundError:
                    return None
                return _checked(json.loads(_dpapi(sealed, decrypt=True).decode("utf-8")))
            except OSError:
                raise VaultError("读取设备授权失败，请使用绑定时的 Windows 账户重试。") from None
            except (ValueError, RecursionError):
                raise VaultError("星海设备授权格式有误。") from None

    def save(self, data: dict) -> None:
        raw = json.dumps(_checked(data), separators=(",", ":"), sort_keys=True).encode("utf-8")
        with _LOCK:
            try:
                path = _path()
                sealed = _dpapi(raw, decrypt=False)
                path.parent.mkdir(parents=True, exist_ok=True)
                pending = tempfile.NamedTemporaryFile(dir=path.parent, prefix=".grant-", delete=False)
                temp = Path(pending.name)
                try:
                    with pending:
                        pending.write(sealed)
                        pending.flush()
                        os.fsync(pending.fileno())
                    if _dpapi(temp.read_bytes(), decrypt=True) != raw:
                        raise VaultError("Windows 设备授权校验失败。")
                    os.replace(temp, path)
                except BaseException:
                    temp.unlink(missing_ok=True)
                    raise
            except OSError:
                raise VaultError("保存设备授权失败，请检查 Windows 账户和本地存储。") from None

    def clear(self) -> None:
        with _LOCK:
            try:
                _path().unlink(missing_ok=True)
            except OSError:
                raise VaultError("清除设备授权失败，请检查 Windows 账户和本地存储。") from None
