"""星海宿主的串行 ST 会话。每行 UTF-8 JSON 请求对应一行 JSON 回执。"""
import json
import sys

from session import Session


ACTIONS = {"start", "refresh", "bind", "line", "summary", "forget", "revoke",
           "pair", "receipt", "confirmPair", "cancelPair"}
_MAX_CHARS = 16384
_MAX_BYTES = 4 * _MAX_CHARS + 2


def _object(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError
    return obj


def _reject_number(_):
    raise ValueError


def dispatch(session, raw):
    try:
        text = raw.decode("utf-8-sig").rstrip("\r\n")
        if len(text) > _MAX_CHARS:
            return None
        req = json.loads(text, object_pairs_hook=_object, parse_constant=_reject_number)
        if not isinstance(req, dict) or req.get("action") not in ACTIONS:
            return None
        action = req["action"]
        if action == "line" and (type(req.get("nonce")) is not int or not isinstance(req.get("id"), str)):
            return None
    except (ValueError, RecursionError, TypeError):
        return None

    try:
        return session.handle(req)
    except Exception:
        reply = dict(action=action, state="locked", error="未完成本次请求，请在连接设置里重试。")
        if action == "line":
            reply["nonce"] = req["nonce"]
        return reply
    finally:
        req.clear()


def serve(session, source, sink):
    while raw := source.readline(_MAX_BYTES + 1):
        if len(raw) > _MAX_BYTES:
            while raw and not raw.endswith(b"\n"):
                raw = source.readline(_MAX_BYTES + 1)
            reply = None
        else:
            reply = dispatch(session, raw)
        del raw
        line = json.dumps(reply, ensure_ascii=True, separators=(",", ":")).encode("ascii") + b"\n"
        del reply
        view = memoryview(line)
        while view:
            sent = sink.write(view)
            if not sent:
                raise BrokenPipeError
            view = view[sent:]
        sink.flush()
        del line, view


if __name__ == "__main__":
    try:
        serve(Session(), sys.stdin.buffer, sys.stdout.buffer)
    except OSError:
        pass
