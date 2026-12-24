"""Separate human-only routes. Atlas grants and model tokens remain read-only here."""
from __future__ import annotations

from urllib.parse import urlsplit
from pathlib import Path

from migration_ui.atlas_import import describe
from migration_ui.chat_preview import CAPABILITIES
from migration_ui.core import MAX_SOURCE, MigrationError
from migration_ui.organizer import DEFAULT_PROMPT, DEFAULT_PROMPTS

_PREFIX = "/v1/st/migration/"
_MAX_BODY = MAX_SOURCE * 4 // 3 + 128 * 1024


_PAGES = {
    "": ("atlas.html", "text/html"),
    "atlas.js": ("atlas.js", "text/javascript"),
    "atlas.css": ("atlas.css", "text/css"),
}


def _serve_static(handler, route):
    filename, media = _PAGES[route]
    try:
        body = (Path(__file__).resolve().parents[1] / "migration_ui" / "static" / filename).read_bytes()
    except OSError:
        handler._json(503, {"error": "请检查星图迁移页面文件。"})
        return
    handler.send_response(200)
    handler.send_header("Content-Type", media + "; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Referrer-Policy", "no-referrer")
    handler.send_header("Content-Security-Policy",
                        "default-src 'none'; script-src 'self'; style-src 'self'; "
                        "connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; "
                        "base-uri 'none'; form-action 'none'")
    handler.send_header("Connection", "close")
    handler.end_headers()
    handler.wfile.write(body)


def handle_migration(handler, method, gateway_error):
    path = urlsplit(handler.path).path
    if not path.startswith(_PREFIX):
        return False
    handler.close_connection = True
    headers = handler.headers
    auth = headers.get_all("Authorization", [])
    route = path[len(_PREFIX):]
    if method == "GET" and route in _PAGES and handler.path == path:
        _serve_static(handler, route)
        return True
    if (len(auth) != 1 or not auth[0].isascii()
            or not handler.app.authorized_human({"authorization": auth[0]})):
        handler._json(401, {"error":"请使用 ST 人类令牌。"})
        return True
    jobs = handler.app.migration
    try:
        origins = headers.get_all("Origin", [])
        sites = headers.get_all("Sec-Fetch-Site", [])
        # A reverse proxy can rewrite Host. Browsers set same-origin on local fetches.
        if (handler.path != path or headers.get_all("Transfer-Encoding")
                or headers.get_all("Content-Encoding") or len(origins) > 1
                or (sites and sites != ["same-origin"])
                or (origins and (urlsplit(origins[0]).scheme not in {"https", "http"}
                                 or (not sites and urlsplit(origins[0]).netloc != headers.get("Host"))))):
            raise MigrationError("invalid_request")
        lengths = headers.get_all("Content-Length", [])
        if method == "GET" and lengths in ([], ["0"]):
            if route == "options":
                result = {"default_prompts": DEFAULT_PROMPTS, "default_prompt": DEFAULT_PROMPT,
                          "max_bytes": MAX_SOURCE, "chat_preview": CAPABILITIES}
            elif route == "status":
                result = jobs.snapshot()
            else:
                raise MigrationError("invalid_request")
        elif method == "POST" and route.startswith("preview/"):
            if (headers.get_all("Content-Type", []) != ["application/octet-stream"]
                    or len(lengths) != 1 or not lengths[0].isascii()
                    or not lengths[0].isdigit() or len(lengths[0]) > 10):
                raise MigrationError("invalid_request")
            handler.connection.settimeout(120)
            result = jobs.previews.receive(handler.rfile, int(lengths[0]), route[len("preview/"):],
                                           (*jobs.protected(), jobs.token))
        elif (method == "POST" and route in ("start", "cancel", "discard")
              and len(lengths) == 1 and len(headers.get_all("Content-Type", [])) == 1):
            handler.connection.settimeout(45)
            data = handler._read_json(max_body_bytes=_MAX_BODY if route == "start" else 1024,
                                      reject_duplicate_keys=True)
            if not isinstance(data, dict):
                raise MigrationError("invalid_request")
            if route == "discard":
                result = jobs.previews.discard(data.get("upload_id"))
            else:
                result = jobs.start(data) if route == "start" else jobs.cancel(data.get("request_id"))
        else:
            raise MigrationError("invalid_request")
    except MigrationError as exc:
        status = 409 if str(exc) in ("busy", "expired") else 413 if str(exc) == "chat_size_limit" else 400
        handler._json(status, {"error":describe(str(exc))})
    except gateway_error as exc:
        handler._json(exc.status, {"error":describe("source_size_limit" if exc.status == 413 else "invalid_request")})
    except (UnicodeError, ValueError, RecursionError, TypeError):
        handler._json(400, {"error":describe("invalid_request")})
    except Exception:
        handler._json(503, {"error":describe("storage")})
    else:
        handler._json(200, result)
    return True
