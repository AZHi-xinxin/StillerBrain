"""ST 星图设备协议。所有联网调用为同步调用，交给宿主工作线程。"""
import hashlib
import hmac
import http.client as http
import ipaddress
import json
import os
import re
import secrets
import socket
import ssl
import time
from datetime import datetime, timezone, timedelta
from urllib.parse import urlsplit

_TAILNET = ipaddress.ip_network("100.64.0.0/10")
_LAN = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "::1/128")))
_TOKEN = re.compile(r"orb_atlas_[A-Za-z0-9_-]{43}")
_SCOPE = "atlas.metadata.read"
_SCHEMA = "orbis.st.atlas/1"
_CAP, _GRANT = "/st/atlas/capabilities", "/st/atlas/grants"
_READ, _REVOKE = "/atlas", _GRANT + "/revoke"
_SUMMARY, _ORBIT = "/st/atlas/summary", "/st/atlas/orbit"
_LINE = "orbis.st.atlas-summary/1"
_PROBE = "0" * 64
_KINDS = {"情感": "emotion", "学习": "learning", "规划": "planning", "工具": "tool-card"}


class AtlasError(Exception):
    def __init__(self, message, status=None):
        self.status = status
        super().__init__(message)


def _ip(host):
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def normalize(address):
    """接受网关根地址或 /v1，保留反向代理的路径前缀。"""
    try:
        if not isinstance(address, str) or not re.fullmatch(r"[ -~]{1,2048}", address):
            raise ValueError
        if any(c in address for c in "%\\?#"):
            raise ValueError
        u = urlsplit(address.strip())
        host, port = u.hostname, u.port
        if not host or port == 0:
            raise ValueError
        ip = _ip(host)
        if not ip and (len(host) > 253 or re.fullmatch(r"[0-9.]+", host) or not all(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", s) for s in host.split("."))):
            raise ValueError
        name = f"[{host}]" if ":" in host else host
        authority = name if port is None else f"{name}:{port}"
        if u.netloc.lower() != authority:
            raise ValueError
        local = host == "localhost" or ip and any(ip in net for net in (*_LAN, _TAILNET))
        if u.scheme != "https" and not (u.scheme == "http" and local):
            raise AtlasError("请使用 HTTPS，本机、局域网和 Tailscale IP 也可使用 HTTP。")
        path = u.path.removesuffix("/")
        if path and any(not re.fullmatch(r"[a-zA-Z0-9._~-]+", s) or s in (".", "..")
                        for s in path[1:].split("/")):
            raise ValueError
        while path.endswith("/v1"):
            path = path[:-3]
        if "/v1/" in path.lower() or path.lower().endswith(("/mcp", "/chat/completions", "/responses", "/models", "/atlas")):
            raise ValueError
        if port == (443 if u.scheme == "https" else 80):
            authority = name
        base = f"{u.scheme}://{authority}{path}/v1"
        if len(base) > 2048:
            raise ValueError
        return base
    except ValueError:
        raise AtlasError("请填写 ST 模型网关基础地址，例如 https://st.example.com/v1。") from None


def new_device(address):
    return dict(base=normalize(address), token="orb_atlas_" + secrets.token_urlsafe(32),
                deviceId=secrets.token_hex(16), requestId=secrets.token_hex(16))


def _socks5(host, port, proxy):
    """让本地 Tailscale 解析主机名。"""
    sock = socket.create_connection(proxy, timeout=8)
    try:
        with sock.makefile("rb", buffering=0) as stream:
            def read(n):
                data = bytearray()
                while len(data) < n:
                    part = stream.read(n - len(data))
                    if not part:
                        raise OSError
                    data.extend(part)
                return bytes(data)
            sock.sendall(b"\x05\x01\x00")
            if read(2) != b"\x05\x00":
                raise OSError
            ip = _ip(host)
            addr = ((b"\x01" if ip.version == 4 else b"\x04") + ip.packed if ip else
                    bytes((3, len(host))) + host.encode("ascii"))
            sock.sendall(b"\x05\x01\x00" + addr + port.to_bytes(2, "big"))
            reply = read(4)
            if reply[:3] != b"\x05\x00\x00" or reply[3] not in (1, 3, 4):
                raise OSError
            read(({1: 4, 4: 16}.get(reply[3]) or read(1)[0]) + 2)
        return sock
    except Exception:
        sock.close()
        raise


def _connect(u):
    secure = u.scheme == "https"
    host, port = u.hostname, u.port or (443 if secure else 80)
    cls = http.HTTPSConnection if secure else http.HTTPConnection
    ip = _ip(host)
    # Tailscale normally uses the system route. A userspace proxy is opt-in.
    setting = os.environ.get("ST_ATLAS_TAILNET_PROXY", "")
    if not setting or not (host.endswith(".ts.net") or ip and ip in _TAILNET):
        conn = cls(host, port, timeout=8)
        conn.connect()
        return conn
    m = re.fullmatch(r"(http|socks5):([1-9][0-9]{0,4})", setting)
    if not m or int(m[2]) > 65535:
        raise AtlasError("请将 ST_ATLAS_TAILNET_PROXY 设为 http:端口 或 socks5:端口。")
    proxy = ("127.0.0.1", int(m[2]))
    if m[1] == "http":
        conn = cls(*proxy, timeout=8)
        conn.set_tunnel(host, port)
        try:
            conn.connect()
        except Exception:
            conn.close()
            raise
    else:
        conn = cls(host, port, timeout=8)
        sock = _socks5(host, port, proxy)
        try:
            conn.sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host) if secure else sock
        except Exception:
            sock.close()
            raise
    return conn


def _http_error(route, status):
    if route in (_SUMMARY, _ORBIT) and status in (401, 403):
        return AtlasError("一句话授权未通过，请核对网关密钥和摘要开关。", status)
    if route == _SUMMARY and status in (404, 405):
        return AtlasError("请更新 ST 以使用一句话摘要。", status)
    messages = {
        401: "请核对 ST 网关密钥。" if route == _GRANT else "本机星图授权已失效，请重新绑定。",
        403: "请检查 ST 服务器的星图授权开关。",
        404: "未找到星图接口，请检查 ST 网关地址和版本。",
        409: "本次登记与已有授权冲突，请核对设备授权。",
        429: "ST 授权已达上限或请求过于频繁，请稍后再试。",
        503: "ST 星图服务暂不可用，请稍后再试。",
    }
    return AtlasError("请直接填写跳转后的 ST 网关地址。" if 300 <= status < 400 else
                      messages.get(status, f"ST 网关请求失败（HTTP {status}）。"), status)


def _require(ok):
    if not ok:
        raise AtlasError("ST 返回的星图数据格式异常，请核对网关和版本。")


def _object(pairs):
    data = dict(pairs)
    _require(len(data) == len(pairs))
    return data


def _token(device):
    token = device.get("token") if isinstance(device, dict) else None
    if not isinstance(token, str) or not _TOKEN.fullmatch(token):
        raise AtlasError("请检查本机星图授权。")
    return token


def _is_hex(value, size=64):
    return isinstance(value, str) and len(value) == size and bool(re.fullmatch("[a-f0-9]+", value))


def _request(device, route, body=None, *, key=None, proof=None):
    token = _token(device)
    base = normalize(device.get("base"))
    if token in base or (key and key in base) or (proof and isinstance(proof, str) and proof in base):
        raise AtlasError("请将网关地址和凭据分开填写。")
    headers = {"Accept": "application/json", "Accept-Encoding": "identity", "Cache-Control": "no-store", "Connection": "close"}
    if route != _CAP:
        headers["Authorization"] = "Bearer " + (key if route == _GRANT else token)
    if route in (_SUMMARY, _ORBIT):
        if not _is_hex(proof):
            raise AtlasError("请重新开启一句话授权。")
        headers["X-Atlas-Summary-Proof"] = proof
    payload = None
    if body is not None:
        payload = json.dumps(body, separators=(",", ":")).encode("ascii")
        headers["Content-Type"] = "application/json; charset=utf-8"
    u = urlsplit(base)
    conn = None
    try:
        deadline = time.monotonic() + 22
        conn = _connect(u)
        conn.sock.settimeout(12)
        conn.request("GET" if payload is None else "POST", u.path + route, payload, headers)
        with conn.getresponse() as res:
            if res.status != 200:
                # Legacy gateways route unknown paths through model authentication
                # before a 404. Its 401 envelope differs from Atlas proof errors.
                if route == _ORBIT and res.status == 401:
                    try:
                        error = json.loads(res.read(4097).decode("utf-8"))
                    except (ValueError, RecursionError):
                        error = None
                    if error == {"error": {"type": "stiller_gateway_error",
                                           "message": "unauthorized", "code": "unauthorized"}}:
                        return None
                raise _http_error(route, res.status)
            limit = 1024 * 1024 if route in (_READ, _ORBIT) else 4096
            _require(res.headers.get_content_type() == "application/json" and
                     res.getheader("Content-Encoding", "identity").lower() == "identity")
            length = res.getheader("Content-Length")
            _require(length is None or (not res.chunked and length.isdecimal() and int(length) <= limit))
            data = bytearray()
            while chunk := res.read1(min(limit + 1 - len(data), 16384)):
                data.extend(chunk)
                _require(len(data) <= limit)
                if time.monotonic() >= deadline:
                    raise TimeoutError
            _require(length is None or len(data) == int(length))
            value = json.loads(data.decode("utf-8"), object_pairs_hook=_object)
            _require(isinstance(value, dict))
            return value
    except ssl.SSLError:
        raise AtlasError("HTTPS 验证失败，请检查 ST 域名和证书。") from None
    except TimeoutError:
        raise AtlasError("ST 网关响应超时，请稍后重试。") from None
    except (OSError, http.HTTPException):
        raise AtlasError("连接 ST 失败，请检查网关地址和网络。") from None
    except (ValueError, RecursionError, OverflowError):
        raise AtlasError("ST 返回的星图数据格式异常，请核对网关和版本。") from None
    finally:
        if conn:
            conn.close()


def _verifier(device, key):
    token = _token(device)
    if not isinstance(key, str) or not re.fullmatch(r"[!-~]{32,4089}", key) or "," in key or (
            key.startswith("orb_atlas_") or key in normalize(device.get("base"))):
        raise AtlasError("请填写单个 ST 模型网关密钥。")
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def register(device, key):
    verifier = _verifier(device, key)
    _require(_is_hex(device.get("requestId"), 32) and _is_hex(device.get("deviceId"), 32))
    cap = _request(device, _CAP)
    _require(type(cap.get("enabled")) is bool and cap == {
        "schema": "orbis.st.atlas-bootstrap/1", "service": "stillerbrain", "scope": _SCOPE,
        "atlasSchema": _SCHEMA, "enabled": cap["enabled"]})
    if not cap["enabled"]:
        raise AtlasError("请先在 ST 服务器开启星图设备授权。", 403)
    result = _request(device, _GRANT, {"schema": "orbis.st.atlas-register/1",
                      "deviceId": device["deviceId"], "requestId": device["requestId"],
                      "verifier": verifier}, key=key)
    _require(_is_hex(result.get("grantId"), 32) and result.get("status") in ("active", "revoked") and
             result == {"schema": "orbis.st.atlas-register-result/1", "requestId": device["requestId"],
                        "grantId": result["grantId"], "status": result["status"],
                        "scope": _SCOPE, "expiresAt": None})
    if result["status"] == "revoked":
        raise AtlasError("该次授权已撤销，请重新绑定。", 200)


def revoke(device, request_id):
    _require(_is_hex(request_id, 32))
    result = _request(device, _REVOKE, {"schema": "orbis.st.atlas-revoke/1", "requestId": request_id})
    _require(result == {"schema": "orbis.st.atlas-revoke-result/1", "status": "revoked"})


def _millis(value):
    _require(isinstance(value, str) and len(value) <= 40)
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return (stamp - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(milliseconds=1)
    except (TypeError, ValueError, OverflowError):
        raise AtlasError("星图时间格式异常，请核对 ST 版本。") from None


def _fields(value, *keys):
    _require(isinstance(value, dict) and value.keys() == set(keys))


def fetch(device):
    graph = _request(device, _READ)
    _fields(graph, "schema", "generatedAt", "truncated", "stars", "edges")
    _require(graph["schema"] == _SCHEMA and type(graph["truncated"]) is bool and
             isinstance(graph["stars"], list) and len(graph["stars"]) <= 2000 and
             isinstance(graph["edges"], list) and len(graph["edges"]) <= 5000)
    _millis(graph["generatedAt"])
    nodes, links, index, seen = [], [], {}, set()
    for star in graph["stars"]:
        _fields(star, "id", "type", "storedAt")
        sid, category = star["id"], star["type"]
        _require(_is_hex(sid) and sid not in index and isinstance(category, str) and category in _KINDS)
        stamp = _millis(star["storedAt"])
        index[sid] = len(nodes)
        nodes.append({"k": _KINDS[category], "t": stamp if 0 <= stamp <= 253402271999999 else None})
    for edge in graph["edges"]:
        _fields(edge, "a", "b")
        a, b = edge["a"], edge["b"]
        _require(_is_hex(a) and _is_hex(b) and a in index and b in index and a != b)
        pair = (min(a, b), max(a, b))
        _require(pair not in seen)
        seen.add(pair)
        links.append([index[a], index[b]])
    return dict(nodes=nodes, links=links, truncated=graph["truncated"], ids=list(index))


def _line(text):
    _require(isinstance(text, str))
    return text


def authorize_summary(device, key):
    data = (_LINE + "\n" + _verifier(device, key)).encode("ascii")
    proof = hmac.new(key.encode("ascii"), data, hashlib.sha256).hexdigest()
    _require(summary(device, proof, _PROBE) is None)
    return proof


def summary(device, proof, id):
    _require(_is_hex(id))
    result = _request(device, _SUMMARY, {"schema": _LINE, "id": id}, proof=proof)
    _fields(result, "schema", "id", "line")
    _require(result["schema"] == "orbis.st.atlas-summary-result/1" and result["id"] == id)
    if result["line"] is None:
        return None
    _require(id != _PROBE)
    return _line(result["line"])


def _epoch(value):
    _require(type(value) is int and 0 <= value < 253402271999999)
    return value


def orbit(device, proof, ids):
    try:
        data = _request(device, _ORBIT, proof=proof)
    except AtlasError as exc:
        if exc.status in (404, 405):
            return None
        raise
    if data is None:
        return None
    _fields(data, "identity", "identityMore", "merges", "transient")
    _require(isinstance(data["identity"], list) and type(data["identityMore"]) is bool and
             isinstance(data["merges"], list) and len(data["merges"]) <= 2000 and
             isinstance(data["transient"], list) and len(data["transient"]) <= 3)
    indexes = {sid: i for i, sid in enumerate(ids)}
    merges, transient = [], []
    for event in data["merges"]:
        _fields(event, "id", "count", "t")
        _require(_is_hex(event["id"]) and type(event["count"]) is int and 1 <= event["count"] < 2**53)
        if event["id"] in indexes:
            merges.append({"into": indexes[event["id"]], "count": event["count"],
                           "t": None if event["t"] is None else _epoch(event["t"])})
    for star in data["transient"]:
        _fields(star, "line", "t", "expires")
        transient.append(dict(line=_line(star["line"]), t=_epoch(star["t"]), expires=_epoch(star["expires"])))
    return dict(identity=[_line(text) for text in data["identity"][:5]],
                identityMore=data["identityMore"] or len(data["identity"]) > 5,
                merges=merges, transient=transient)
