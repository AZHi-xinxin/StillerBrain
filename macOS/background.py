"""Per-image restoration of the main display's macOS desktop picture."""
import json
from pathlib import Path
import re
import tempfile


class Desktop:
    def __init__(self, screen):
        import AppKit
        self.api = AppKit
        self.screen = screen
        self.ws = AppKit.NSWorkspace.sharedWorkspace()

    def current(self):
        url = self.ws.desktopImageURLForScreen_(self.screen)
        if url and url.isFileURL():
            return Path(str(url.path())).resolve()
        return None

    def options(self):
        a = self.api
        fields = self.ws.desktopImageOptionsForScreen_(self.screen) or {}
        saved = {}
        for key in (a.NSWorkspaceDesktopImageScalingKey, a.NSWorkspaceDesktopImageAllowClippingKey):
            if key in fields:
                saved[str(key)] = int(fields[key])
        color = fields.get(a.NSWorkspaceDesktopImageFillColorKey)
        if color is not None:
            rgb = color.colorUsingColorSpace_(a.NSColorSpace.sRGBColorSpace())
            if rgb:
                saved['rgba'] = [rgb.redComponent(), rgb.greenComponent(), rgb.blueComponent(), rgb.alphaComponent()]
        return saved

    def apply(self, path, previous=None):
        a = self.api
        from Foundation import NSURL
        scale, clip = a.NSWorkspaceDesktopImageScalingKey, a.NSWorkspaceDesktopImageAllowClippingKey
        options = {scale: a.NSImageScaleProportionallyUpOrDown, clip: True}
        if previous is not None:
            options = {k: int(previous[k]) for k in (scale, clip) if k in previous}
            if 'rgba' in previous:
                options[a.NSWorkspaceDesktopImageFillColorKey] = a.NSColor.colorWithSRGBRed_green_blue_alpha_(*previous['rgba'])
        ok, _ = self.ws.setDesktopImageURL_forScreen_options_error_(
            NSURL.fileURLWithPath_(str(path)), self.screen, options, None)
        if not ok:
            raise ValueError('更换壁纸失败，请检查图片和桌面设置。')


class Background:
    def __init__(self, desktop, folder=None):
        self.desktop = desktop
        self.folder = (folder or Path.home()/'Library/Application Support/org.orbis.StarSea/Wallpaper').resolve()

    def _owned(self, path):
        return bool(path and path.parent == self.folder and re.fullmatch(r'sky-[a-z0-9_]+\.jpg', path.name))

    def _record(self, picture):
        if not self._owned(picture):
            return None
        saved = json.loads(picture.with_suffix('.json').read_text(encoding='utf-8'))
        previous = Path(saved['picture'])
        if not previous.is_absolute() or not previous.is_file() or not isinstance(saved['options'], dict):
            raise ValueError('请确认原壁纸图片仍在原位置。')
        return saved

    def state(self):
        try:
            current = self.desktop.current()
            if not current or not current.is_file():
                return False, False
            return True, self._record(current) is not None
        except (OSError, KeyError, ValueError, TypeError):
            return False, False

    def restore(self):
        current = self.desktop.current()
        saved = self._record(current)
        if not saved or self.desktop.current() != current:
            raise ValueError('主屏壁纸已变更，请重新打开壁纸设置。')
        self.desktop.apply(Path(saved['picture']), saved['options'])

    def set_image(self, data):
        old = self.desktop.current()
        if not old or not old.is_file():
            raise ValueError('请先在系统设置中选择一张可读取的壁纸图片。')
        saved = self._record(old) or dict(picture=str(old), options=self.desktop.options())
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.NamedTemporaryFile(dir=self.folder, prefix='sky-', suffix='.jpg', delete=False) as f:
            path = Path(f.name)
            f.write(data)
        try:
            path.with_suffix('.json').write_text(json.dumps(saved), encoding='utf-8')
            if self.desktop.current() != old:
                raise ValueError('主屏壁纸已变更，请重新打开壁纸设置。')
            self.desktop.apply(path)
        except Exception:
            path.unlink(missing_ok=True)
            path.with_suffix('.json').unlink(missing_ok=True)
            raise
        # Another Space or display can still be using an earlier image.
