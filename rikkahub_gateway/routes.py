"""Immutable, operator-owned model routes. No client URL or secret is accepted."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Mapping
from urllib.parse import urlsplit

AUXILIARY_SUFFIX = "--auxiliary-no-memory"
MAX_ROUTES_BYTES = 65536
MAX_EXTRA_ROUTES = 16
MAX_PUBLIC_MODEL_CHARS = 128
MAX_UPSTREAM_MODEL_CHARS = 256
ROUTE_KEY_ENV = re.compile(r"STBRAIN_UPSTREAM_ROUTE_[A-Z][A-Z0-9_]{0,63}_API_KEY\Z")


def valid_model_label(value: str, maximum: int) -> bool:
    """Model IDs are exact JSON strings, not URLs or executable identifiers.

    Keep printable Unicode and internal ASCII spaces verbatim, including provider
    channel prefixes such as [反重力]. Never normalize, trim or strip brackets.
    isprintable excludes controls, bidi/zero-width format characters, surrogates
    and non-ASCII separators, while still accepting an ordinary internal space.
    """
    return (isinstance(value, str) and 1 <= len(value) <= maximum
            and value == value.strip() and value.isprintable())


@dataclass(frozen=True)
class GatewayRoute:
    public_model: str
    upstream_base_url: str = field(repr=False)
    upstream_model: str
    api_key: str = field(repr=False)
    managed: bool = False
    api_mode: str = "chat_completions"
    proxy_url: str = field(default="", repr=False)
    native_self_thought: str = "auto"
    opencode_go_session: bool = False

    @property
    def auxiliary_model(self) -> str:
        return self.public_model + AUXILIARY_SUFFIX

    @property
    def completion_url(self) -> str:
        path = "/responses" if self.api_mode == "responses" else "/chat/completions"
        return self.upstream_base_url.rstrip("/") + path


def valid_route_base(value: str, *, legacy_http: bool = False) -> bool:
    try:
        if not isinstance(value, str) or not 1 <= len(value) <= 2048:
            return False
        if any(char.isspace() or ord(char) < 32 or ord(char) == 127 or char in "\\%" for char in value):
            return False
        url = urlsplit(value)
        return bool(url.hostname and url.username is None and url.password is None
                    and not url.query and not url.fragment and "?" not in value and "#" not in value
                    and (url.port is None or 1 <= url.port <= 65535)
                    and all(part not in {".", ".."} for part in url.path.split("/"))
                    and (url.scheme == "https" or (url.scheme == "http" and
                         (legacy_http or url.hostname in {"127.0.0.1", "::1", "localhost"}))))
    except (TypeError, ValueError):
        return False


def valid_loopback_proxy(value):
    try:
        url = urlsplit(value)
        return (url.scheme == "http" and url.hostname in {"127.0.0.1", "::1"}
                and url.port is not None and not url.username and not url.password
                and not url.path and not url.query and not url.fragment)
    except (TypeError, ValueError):
        return False


def validate_route(route: GatewayRoute, *, legacy_http: bool = False, legacy_labels: bool = False) -> None:
    def valid_label(value: str, maximum: int) -> bool:
        if not isinstance(value, str):
            return False
        if legacy_labels:
            # Preserve already-installed human-facing/Unicode legacy aliases verbatim.
            return bool(value.strip()) and all(ord(char) >= 32 and ord(char) != 127 for char in value)
        return valid_model_label(value, maximum)
    if (not isinstance(route, GatewayRoute)
            or route.api_mode not in {"chat_completions", "responses"}
            or not isinstance(route.native_self_thought, str)
            or route.native_self_thought not in {"auto", "on", "off"}
            or type(route.opencode_go_session) is not bool
            or (route.opencode_go_session and route.api_mode != "chat_completions")
            or (route.proxy_url and not valid_loopback_proxy(route.proxy_url))
            or not valid_label(route.public_model, MAX_PUBLIC_MODEL_CHARS)
            or (not legacy_labels and route.public_model.endswith(AUXILIARY_SUFFIX))
            or not valid_label(route.upstream_model, MAX_UPSTREAM_MODEL_CHARS)
            or not valid_route_base(route.upstream_base_url, legacy_http=legacy_http)
            or not isinstance(route.api_key, str) or not 1 <= len(route.api_key) <= 4096
            or any(not 33 <= ord(char) <= 126 for char in route.api_key)):
        raise ValueError("invalid_gateway_route")


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("invalid_gateway_routes")
        result[key] = value
    return result


AudioRoutes = tuple[tuple[str, str, str], ...]


def validate_audio_routes(routes: AudioRoutes) -> None:
    """Pin each opt-in to an alias, provider URL and model, including managed routes."""
    if not isinstance(routes, tuple) or len(routes) > 128:
        raise ValueError("invalid_audio_routes")
    seen = set()
    for row in routes:
        if not isinstance(row, tuple) or len(row) != 3:
            raise ValueError("invalid_audio_routes")
        alias, base, model = row
        if (not valid_model_label(alias, MAX_PUBLIC_MODEL_CHARS) or alias.endswith(AUXILIARY_SUFFIX)
                or not valid_route_base(base)
                or not valid_model_label(model, MAX_UPSTREAM_MODEL_CHARS)
                or alias in seen):
            raise ValueError("invalid_audio_routes")
        seen.add(alias)


def audio_routes_from_env(env: Mapping[str, str]) -> AudioRoutes:
    raw = env.get("STBRAIN_GATEWAY_AUDIO_ROUTES_JSON", "[]")
    try:
        if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_ROUTES_BYTES:
            raise ValueError()
        records = json.loads(raw, object_pairs_hook=_unique_pairs)
        if not isinstance(records, list) or any(
                not isinstance(row, dict) or set(row) != {"public_model", "upstream_base_url", "upstream_model"}
                for row in records):
            raise ValueError()
        routes = tuple((row["public_model"], row["upstream_base_url"], row["upstream_model"])
                       for row in records)
        validate_audio_routes(routes)
        return routes
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise ValueError("invalid_audio_routes") from None


def routes_from_env(env: Mapping[str, str]) -> tuple[GatewayRoute, ...]:
    """Optional additional routes. Only named dedicated secret variables may resolve keys."""
    raw = env.get("STBRAIN_GATEWAY_ROUTES_JSON")
    if raw is None:
        return ()
    try:
        if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_ROUTES_BYTES:
            raise ValueError()
        records = json.loads(raw, object_pairs_hook=_unique_pairs)
        if not isinstance(records, list) or len(records) > MAX_EXTRA_ROUTES:
            raise ValueError()
        result = []
        for record in records:
            if (not isinstance(record, dict) or set(record) - {
                    "api_mode", "proxy_url", "native_self_thought", "opencode_go_session"} != {
                    "public_model", "upstream_base_url", "upstream_model", "api_key_env"}
                    or any(not isinstance(value, str) for key, value in record.items()
                           if key != "opencode_go_session")
                    or type(record.get("opencode_go_session", False)) is not bool
                    or not ROUTE_KEY_ENV.fullmatch(record["api_key_env"])):
                raise ValueError()
            route = GatewayRoute(record["public_model"], record["upstream_base_url"],
                                 record["upstream_model"], env[record["api_key_env"]],
                                 api_mode=record.get("api_mode", "chat_completions"),
                                 proxy_url=record.get("proxy_url", ""),
                                 native_self_thought=record.get("native_self_thought", "auto"),
                                 opencode_go_session=record.get("opencode_go_session", False))
            validate_route(route)
            if any(route.api_key == env.get(name) for name in (
                    "STBRAIN_MCP_TOKEN", "STBRAIN_WAKE_SECRET", "STBRAIN_WAKE_TOKEN", "STBRAIN_HOST_TOKEN",
                    "STBRAIN_HUMAN_TOKEN", "STBRAIN_GATEWAY_TOKEN")):
                raise ValueError()
            result.append(route)
        protected = {value for name in ("STBRAIN_MCP_TOKEN", "STBRAIN_WAKE_SECRET", "STBRAIN_WAKE_TOKEN",
                     "STBRAIN_HOST_TOKEN", "STBRAIN_HUMAN_TOKEN", "STBRAIN_GATEWAY_TOKEN", "STBRAIN_UPSTREAM_API_KEY")
                     if isinstance(value := env.get(name), str) and value}
        protected.update(route.api_key for route in result)
        if any(secret in value for row in records for value in row.values()
               if isinstance(value, str) for secret in protected):
            raise ValueError()
        return tuple(result)
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        raise ValueError("invalid_gateway_routes") from None
