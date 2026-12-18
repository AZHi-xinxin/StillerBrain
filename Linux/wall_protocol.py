"""Minimal messages exchanged between the GNOME controller and the wallpaper."""
import json

FIELDS = {'stars', 'trails', 'demo', 'lens', 'quality', 'color', 'light'}
MAX_SAFE = (1 << 53) - 1


def uint(value, maximum):
    return type(value) is int and 0 <= value <= maximum


def token(value):
    return uint(value, MAX_SAFE) and value > 0


def instant(value):
    return value is None or uint(value, 253402271999999)


def compact(value):
    return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(',', ':'))


def read_frame(raw):
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError
    data = json.loads(raw)
    if type(data) is not dict or set(data) - {'cruise'} != FIELDS:
        raise ValueError
    if not (uint(data['demo'], 50000) and uint(data['quality'], 3)
            and type(data['lens']) is int and data['lens'] in (0, 1, 2, 13)
            and all(type(data[key]) in (int, float) and 0 <= data[key] <= 5
                    for key in ('color', 'light'))):
        raise ValueError
    stars, trails = data['stars'], data['trails']
    if stars is not None and not (type(stars) is list and len(stars) <= 50000 and all(
            type(row) is list and len(row) == 3 and uint(row[0], 3)
            and instant(row[1]) and uint(row[2], 49999) for row in stars)):
        raise ValueError
    if not (type(trails) is list and len(trails) <= 50000 and all(
            type(row) is list and len(row) == 2 and all(map(instant, row)) for row in trails)):
        raise ValueError
    if 'cruise' in data:
        cfg = data['cruise']
        if not (type(cfg) is dict and set(cfg) == {'mode', 'idle', 'captions', 'epoch'}
                and uint(cfg['mode'], 2) and token(cfg['epoch'])
                and type(cfg['idle']) is int and cfg['idle'] in (0, 60, 180, 300, 600)
                and type(cfg['captions']) is bool):
            raise ValueError
    return data


def request(raw):
    if len(raw) > 256:
        raise ValueError
    msg = json.loads(raw)
    if not (type(msg) is dict and set(msg) == {'epoch', 'ticket', 'index'}
            and token(msg['epoch']) and token(msg['ticket']) and uint(msg['index'], 49999)):
        raise ValueError
    return msg


def caption(raw):
    if len(raw) > 2048:
        raise ValueError
    msg = json.loads(raw)
    if not (type(msg) is dict and set(msg) == {'epoch', 'ticket', 'text'}
            and token(msg['epoch']) and token(msg['ticket'])
            and type(msg['text']) is str and len(msg['text']) <= 128):
        raise ValueError
    msg['text'].encode('utf-8')  # Reject incomplete Unicode scalars before WebKit.
    return msg
