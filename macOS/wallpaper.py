"""The desktop renderer receives only numerical scene and star data."""
import base64
import json
from math import isfinite
from time import monotonic

from background import Background, Desktop
from compose import page


def frame(raw):
    if len(raw) > 4*1024*1024:
        raise ValueError
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) != {'stars','trails','demo','lens','quality','color','light'}:
        raise ValueError

    def integer(v, limit):
        return type(v) is int and 0 <= v <= limit

    def instant(v):
        return v is None or integer(v, 253402271999999)

    if not (integer(data['demo'], 50000) and integer(data['quality'], 3)
            and type(data['lens']) is int and data['lens'] in (0, 1, 2, 13)
            and all(type(data[k]) in (float, int) and isfinite(data[k]) and 0 <= data[k] <= 5
                    for k in ('color','light'))):
        raise ValueError
    stars = data['stars']
    if stars is not None and not (isinstance(stars, list) and len(stars) <= 50000
            and all(type(row) is list and len(row)==3 and integer(row[0], 3)
                    and instant(row[1]) and integer(row[2], 49999) for row in stars)):
        raise ValueError
    trails = data['trails']
    if not (type(trails) is list and len(trails) <= 50000 and all(
            type(row) is list and len(row)==2 and all(map(instant,row)) for row in trails)):
        raise ValueError
    return json.dumps(data, separators=(',', ':'), allow_nan=False)


def image_data(encoded, png=False):
    import Quartz as q
    from Foundation import NSData
    if len(encoded) > 82*1024*1024:
        raise ValueError
    raw = base64.b64decode(encoded, validate=True)
    if png:
        if not raw.startswith(b'\x89PNG\r\n\x1a\n') or not raw.endswith(b'IEND\xaeB\x60\x82'):
            raise ValueError
    elif not raw.startswith(b'\xff\xd8\xff') or not raw.endswith(b'\xff\xd9'):
        raise ValueError
    source = q.CGImageSourceCreateWithData(NSData.dataWithBytes_length_(raw, len(raw)), None)
    if source is None:
        raise ValueError
    meta = q.CGImageSourceCopyPropertiesAtIndex(source, 0, None)
    if not meta or not all(0 < int(meta[k]) <= 3840 for k in (q.kCGImagePropertyPixelWidth, q.kCGImagePropertyPixelHeight)):
        raise ValueError
    return raw


def primary():
    from AppKit import NSScreen
    return NSScreen.screens()[0]


class Wallpaper:
    def __init__(self, host):
        self.host = host
        self.window = self.view = self.pending = None
        self.playing = self.ready = False

    def report(self, note=''):
        if self.host.closed:
            return
        screen = primary()
        size = screen.frame().size
        can_set, restore = Background(Desktop(screen)).state()
        status = dict(mode='ready', active=self.window is not None, playing=self.playing,
                      static=can_set, restore=restore, ratio=size.width/max(1,size.height), note=note)
        self.host.js('window.wallState?.('+json.dumps(status)+')')

    def command(self, command):
        if command == 'state':
            self.report()
        elif command == 'stop':
            self.stop()
            self.report('动态壁纸已停止。')
        elif command == 'start' and not self.window:
            try:
                self.launch()
                self.report()
            except Exception:
                self.failed()
        elif command.startswith('sky:') and self.view:
            self.pending = frame(command[4:])
            self.flush()
        elif command.startswith('jpeg:'):
            Background(Desktop(primary())).set_image(image_data(command[5:]))
            self.stop()
            self.report('已设为主屏静态壁纸，关闭星海后仍会保留。')
        elif command == 'restore':
            Background(Desktop(primary())).restore()
            self.stop()
            self.report('已恢复原壁纸。')

    def launch(self):
        import AppKit as a
        import Quartz as q
        self.when = monotonic()
        self.window = w = a.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            primary().frame(), a.NSWindowStyleMaskBorderless, a.NSBackingStoreBuffered, False)
        w.setReleasedWhenClosed_(False)
        w.setLevel_(q.CGWindowLevelForKey(q.kCGDesktopWindowLevelKey) + 1)
        w.setCollectionBehavior_(a.NSWindowCollectionBehaviorCanJoinAllSpaces |
                                 a.NSWindowCollectionBehaviorStationary |
                                 a.NSWindowCollectionBehaviorIgnoresCycle)
        w.setIgnoresMouseEvents_(True)
        w.setExcludedFromWindowsMenu_(True)
        w.setHasShadow_(False)
        w.setBackgroundColor_(a.NSColor.blackColor())
        self.view = self.host.make_view(w, ('wall',))
        w.setAlphaValue_(0.01)
        w.orderFrontRegardless()
        self.view.loadHTMLString_baseURL_(page(paper=True), None)

    def display_changed(self):
        if self.window:
            self.window.setFrame_display_(primary().frame(), True)
            self.report()

    def did_receive(self, signal):
        if signal == 'ready':
            self.ready = True
            self.flush()
        elif signal == 'shown' and self.ready:
            self.window.setAlphaValue_(1.0)
            self.playing = True
            self.report('主屏正在播放星海，最小化窗口即可查看。')
        elif signal == 'failed':
            self.failed()

    def check(self):
        if self.window and not self.playing and monotonic()-self.when > 45:
            self.failed()

    def flush(self):
        if self.pending and self.ready:
            self.view.evaluateJavaScript_completionHandler_('window.paperFrame('+self.pending+')', None)
            self.pending = None

    def failed(self):
        self.stop()
        self.report('动态画面已停止，请重新打开动态壁纸。')

    def stop(self):
        if self.window is not None:
            if self.view:
                self.view.stopLoading()
                self.view.configuration().userContentController().removeScriptMessageHandlerForName_('wall')
                self.view.setNavigationDelegate_(None)
            self.window.orderOut_(None)
            self.window.close()
        self.window = self.view = self.pending = None
        self.playing = self.ready = False
