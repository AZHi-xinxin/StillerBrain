"""Human-only, read-only people presentation. No token or identity comes from the page."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit


STATIC = Path(__file__).parent / "people_static"
ASSETS = {
    "/": ("home.html", "text/html; charset=utf-8"),
    "/people": ("index.html", "text/html; charset=utf-8"),
    "/people/": ("index.html", "text/html; charset=utf-8"),
    "/people/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/people/style.css": ("style.css", "text/css; charset=utf-8"),
}
READ_PATHS = {"/v1/human/people/list", "/v1/human/people/detail"}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
       "base-uri 'none'; frame-ancestors 'none'; form-action 'none'")


def static_asset(path: str):
    """Only fixed checked-in files. Query strings cannot carry authentication."""
    parts = urlsplit(path)
    if parts.query or parts.fragment or parts.path not in ASSETS:
        return None
    name, content_type = ASSETS[parts.path]
    return content_type, (STATIC / name).read_bytes()


def _integer(value, name, minimum, maximum=None):
    if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
        raise ValueError("people_read_invalid_" + name)
    return value


def read_people(store, route, payload, *, owner_id, model_id):
    """Caller must have authenticated the HUMAN token. Server identity is immutable.

    This intentionally never invokes a write/wake/prepare operation. Atlas grants
    continue to authorize metadata only and cannot authorize this separate API.
    """
    common = {"owner_id": owner_id, "model_id": model_id}
    if route == "/v1/human/people/list":
        if set(payload) - {"query", "pinned", "offset", "limit"}:
            raise ValueError("people_read_unknown_fields")
        query = payload.get("query", "")
        pinned = payload.get("pinned")
        if not isinstance(query, str) or (pinned is not None and type(pinned) is not bool):
            raise ValueError("people_read_invalid_filter")
        return store.search(**common, query=query, pinned=pinned,
            offset=_integer(payload.get("offset", 0), "offset", 0),
            limit=_integer(payload.get("limit", 20), "limit", 1, 100))
    if route == "/v1/human/people/detail":
        if set(payload) - {"person_id", "offset", "limit"} or not isinstance(payload.get("person_id"), str) or not payload["person_id"].strip():
            raise ValueError("people_read_invalid_detail")
        return store.read(**common, person_id=payload["person_id"],
            offset=_integer(payload.get("offset", 0), "offset", 0),
            limit=_integer(payload.get("limit", 4000), "limit", 1, 16000))
    raise ValueError("people_read_unknown_action")
