"""Single-attempt HTTPS transport for user-selected external data services."""
from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import time
from urllib.parse import urlsplit

from .core import MigrationError, MAX_RESPONSE, canonical, endpoint


def _public_addresses(host, port):
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    for family, _, _, _, target in addresses:
        ip = ipaddress.ip_address(target[0])
        if not ip.is_global or ip.is_multicast or getattr(ip, "ipv4_mapped", None):
            raise MigrationError("public_https_required")
    if not addresses:
        raise MigrationError("connection_result_unknown")
    return addresses


class _PublicTLS(http.client.HTTPSConnection):
    def connect(self):
        # Connect to the inspected address, retaining the original TLS hostname.
        for family, kind, proto, _, address in _public_addresses(self.host, self.port):
            with socket.socket(family, kind, proto) as sock:
                sock.settimeout(12)
                try:
                    sock.connect(address)
                except OSError:
                    continue
                self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
                self.sock.settimeout(90)
                return
        raise MigrationError("connection_result_unknown")


class ExternalTransport:
    def __init__(self, cancelled):
        self.cancelled = cancelled
        self.context = ssl.create_default_context()

    def request(self, url, *, method="POST", headers=None, payload=None,
                limit=MAX_RESPONSE, response_headers=None):
        parts = urlsplit(endpoint(url, source=True))
        if parts.scheme != "https" or "%" in parts.hostname or "\\" in parts.netloc:
            raise MigrationError("public_https_required")
        if self.cancelled.is_set() and not parts.path.endswith("/auth/logout"):
            raise MigrationError("cancelled")
        path = parts.path + ("?" + parts.query if parts.query else "")
        conn = _PublicTLS(parts.hostname, parts.port, context=self.context)
        body = canonical(payload).encode() if payload is not None else None
        common = {"Accept": "application/json, text/plain", "Accept-Encoding": "identity"}
        if body is not None:
            common["Content-Type"] = "application/json"
        try:
            deadline = time.monotonic() + 120
            conn.request(method, path, body, {**common, **(headers or {})})
            with conn.getresponse() as response:
                if not 200 <= response.status < 300:
                    raise MigrationError("external_auth" if response.status in (401, 403) else
                                         "external_quota" if response.status in (402, 429) else
                                         "http_response_error")
                if response_headers is not None:
                    response_headers["Set-Cookie"] = response.getheader("Set-Cookie", "")
                data = bytearray()
                while True:
                    if time.monotonic() > deadline:
                        raise MigrationError("response_deadline")
                    part = response.read1(min(65536, limit + 1 - len(data)))
                    if not part:
                        if response.length:
                            raise MigrationError("connection_result_unknown")
                        return bytes(data)
                    data.extend(part)
                    if len(data) > limit:
                        raise MigrationError("response_size_limit")
        except (OSError, ValueError, http.client.HTTPException) as exc:
            raise MigrationError("connection_result_unknown") from exc
        finally:
            conn.close()
