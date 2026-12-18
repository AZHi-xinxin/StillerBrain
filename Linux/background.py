"""把本次星海画面设成 GNOME 壁纸，按浅色、深色分别保留原设置。"""
import json
import os
import re
import tempfile
from pathlib import Path

import gi

gi.require_version('GdkPixbuf', '2.0')
from gi.repository import GdkPixbuf, Gio, GLib

_URIS = ('picture-uri', 'picture-uri-dark')
_OPTIONS = 'picture-options'
_KEYS = (*_URIS, _OPTIONS)


def _check_jpeg(raw):
    error = '请重新截取长边不超过 3840 像素的星海画面。'
    if not isinstance(raw, bytes) or not raw.startswith(b'\xff\xd8') or not raw.endswith(b'\xff\xd9'):
        raise ValueError(error)
    loader = GdkPixbuf.PixbufLoader.new_with_type('jpeg')
    oversized = False
    def check_size(source, w, h):
        nonlocal oversized
        if max(w, h) > 3840:
            oversized = True
            source.set_size(1, 1)
    loader.connect('size-prepared', check_size)
    try:
        try:
            loader.write(raw)
        finally:
            loader.close()
    except GLib.Error:
        raise ValueError(error) from None
    if oversized or loader.get_pixbuf() is None:
        raise ValueError(error)


class Background:
    def __init__(self, *, backend=None):
        base = Path(os.getenv('XDG_DATA_HOME', ''))
        if not base.is_absolute():
            base = Path.home() / '.local/share'
        self.folder = base / 'orbis-starsea/wallpaper'
        self.record = self.folder / 'previous.json'
        source = Gio.SettingsSchemaSource.get_default()
        schema = source and source.lookup('org.gnome.desktop.background', True)
        self.settings = None
        if schema and all(schema.has_key(k) for k in _KEYS):
            self.settings = Gio.Settings.new_full(schema, backend, None)
            self.settings.delay()

    def available(self):
        return self.settings is not None and all(self.settings.is_writable(k) for k in _KEYS)

    def _load(self):
        try:
            data = json.loads(self.record.read_text(encoding='utf-8'))
            if isinstance(data, dict) and all(
                re.fullmatch(r'sky-[a-z0-9_]+\.jpg', name) and isinstance(old, dict)
                and old.keys() == set(_KEYS) and all(v is None or type(v) is str for v in old.values())
                for name, old in data.items()
            ):
                return data
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            pass
        raise ValueError('读取原壁纸记录失败，请检查星海壁纸目录。')

    def _save(self, data):
        if not data:
            self.record.unlink(missing_ok=True)
            return
        with tempfile.NamedTemporaryFile(dir=self.folder, delete=False) as temp:
            try:
                temp.write(json.dumps(data).encode())
                temp.flush()
                os.fsync(temp.fileno())
                os.replace(temp.name, self.record)
            finally:
                Path(temp.name).unlink(missing_ok=True)

    def _current(self):
        return {k: self.settings.get_string(k) for k in _KEYS}

    def can_restore(self):
        if not self.available():
            return False
        try:
            current = self._current()
            return any((self.folder / name).as_uri() in (current[k] for k in _URIS)
                       for name in self._load())
        except (GLib.Error, ValueError):
            return False

    def set_image(self, raw: bytes):
        _check_jpeg(raw)
        self._change(raw)

    def restore(self):
        self._change(None)

    def _change(self, raw):
        if not self.available():
            raise ValueError('请检查 GNOME 桌面的壁纸设置权限。')
        try:
            self._update(raw)
        except (OSError, GLib.Error):
            raise ValueError('保存壁纸失败，请检查磁盘空间和桌面设置。') from None

    def _update(self, raw):
        data = self._load()
        records = {(self.folder / name).as_uri(): old for name, old in data.items()}
        current = self._current()
        # 只恢复仍在使用星海的项目，保留用户在系统设置里的其他更改。
        owned = {k: records[current[k]][k] for k in _URIS if current[k] in records}
        if owned and current[_OPTIONS] == 'zoom':
            owned[_OPTIONS] = next(records[current[k]][_OPTIONS] for k in owned)
        changes = owned
        if raw is not None:
            self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            old = {k: v.unpack() if (v := self.settings.get_user_value(k)) is not None else None for k in _KEYS}
            old.update(owned)
            with tempfile.NamedTemporaryFile(dir=self.folder, prefix='sky-', suffix='.jpg', delete=False) as temp:
                image = Path(temp.name)
                try:
                    temp.write(raw)
                    temp.flush()
                    os.fsync(temp.fileno())
                    data[image.name] = old
                    self._save(data)
                except OSError:
                    image.unlink(missing_ok=True)
                    raise
            changes = {**dict.fromkeys(_URIS, image.as_uri()), _OPTIONS: 'zoom'}
        try:
            if not changes or self._current() != current:
                raise ValueError('系统壁纸已经变更，请重新确认。')
            for key, value in changes.items():
                if value is None:
                    self.settings.reset(key)
                elif not self.settings.set_string(key, value):
                    raise ValueError('请检查 GNOME 桌面的壁纸设置权限。')
            self.settings.apply()
            Gio.Settings.sync()
            for key, value in changes.items():
                actual = self.settings.get_user_value(key)
                if (actual.unpack() if actual is not None else None) != value:
                    raise ValueError('壁纸设置已变更，请重新确认。')
        finally:
            # 以实际生效的 URI 为准，只清理本应用登记且已停用的图。
            self.settings.revert()
            active = self._current()
            count = len(data)
            for name in list(data):
                path = self.folder / name
                if path.as_uri() not in active.values():
                    path.unlink(missing_ok=True)
                    del data[name]
            if len(data) != count:
                self._save(data)
