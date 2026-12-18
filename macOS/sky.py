"""星海桌面 · AppKit shell and isolated WKWebView bridges."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
from time import monotonic

import AppKit as a
from Foundation import NSObject, NSTimer, NSData
import objc
from PyObjCTools.AppHelper import callAfter
import WebKit as web
import truststore

from compose import page
from session import Session
from wallpaper import Wallpaper, image_data

ACTIONS = {'start','refresh','bind','line','summary','forget','revoke','pair','receipt','confirmPair','cancelPair'}
CHANNELS = ('sky','screen','paper','photo')


def menu(app):
    main = a.NSMenu.alloc().init()
    for heading, items in (
        ('星海桌面', [('关于星海桌面','orderFrontStandardAboutPanel:',''), ('隐藏星海桌面','hide:','h'),
                  ('退出星海桌面','terminate:','q')]),
        ('编辑', [('撤销','undo:','z'), ('重做','redo:','Z'), ('剪切','cut:','x'),
                 ('复制','copy:','c'), ('粘贴','paste:','v'), ('全选','selectAll:','a')]),
        ('窗口', [('最小化','performMiniaturize:','m'), ('切换全屏','toggleFullScreen:',''),
                 ('关闭','performClose:','w')]),
    ):
        top = main.addItemWithTitle_action_keyEquivalent_(heading, None, '')
        group = a.NSMenu.alloc().initWithTitle_(heading)
        for caption, action, key in items:
            group.addItemWithTitle_action_keyEquivalent_(caption, action, key)
        top.setSubmenu_(group)
    app.setMainMenu_(main)


def photo(body):
    name, url = map(str,body)
    prefix = 'data:image/png;base64,'
    if not url.startswith(prefix):
        raise ValueError
    raw = image_data(url[len(prefix):], png=True)
    panel = a.NSSavePanel.savePanel()
    panel.setTitle_('保存星海画面')
    panel.setAllowedFileTypes_(['png'])
    panel.setCanCreateDirectories_(True)
    stem = re.sub(r'[/\\:\x00-\x1f]', '-', Path(name).stem).strip(' .')[:60]
    panel.setNameFieldStringValue_((stem or '星海')+'.png')
    if panel.runModal() == a.NSModalResponseOK:
        data = NSData.dataWithBytes_length_(raw, len(raw))
        if not data.writeToURL_atomically_(panel.URL(), True):
            raise OSError


def alert(title, note, retry=False):
    box = a.NSAlert.alloc().init()
    box.setMessageText_(title)
    box.setInformativeText_(note)
    box.addButtonWithTitle_('重新打开' if retry else '好')
    if retry:
        box.addButtonWithTitle_('退出')
    return box.runModal() == a.NSAlertFirstButtonReturn


class StarSeaDelegate(NSObject, protocols=[objc.protocolNamed(name) for name in (
        'NSApplicationDelegate', 'NSWindowDelegate', 'WKScriptMessageHandler', 'WKNavigationDelegate', 'WKUIDelegate')]):
    closed = False
    loaded = False
    epoch = 0

    def applicationDidFinishLaunching_(self, notice):
        self.jobs = ThreadPoolExecutor(max_workers=1, thread_name_prefix='atlas')
        self.session = Session()
        self.wall = Wallpaper(self)
        self.last_request = self.last_tick = monotonic()
        style = (a.NSWindowStyleMaskTitled | a.NSWindowStyleMaskClosable |
                 a.NSWindowStyleMaskResizable | a.NSWindowStyleMaskMiniaturizable)
        screen = a.NSScreen.mainScreen().visibleFrame().size
        rect = ((0,0), (min(1320,screen.width-50),min(830,screen.height-70)))
        self.window = w = a.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            rect, style, a.NSBackingStoreBuffered, False)
        w.setTitle_('星海桌面 · Orbis')
        w.setContentMinSize_((670,460))
        w.setReleasedWhenClosed_(False)
        w.setBackgroundColor_(a.NSColor.blackColor())
        w.setDelegate_(self)
        self.view = self.make_view(w, CHANNELS)
        self.view.setUIDelegate_(self)
        self.timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            1.0, self, 'tick:', None, True)
        self.open_scene()
        w.center()
        w.makeKeyAndOrderFront_(None)
        w.makeFirstResponder_(self.view)
        a.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)

    @objc.python_method
    def make_view(self, window, channels):
        config = web.WKWebViewConfiguration.alloc().init()
        config.setWebsiteDataStore_(web.WKWebsiteDataStore.nonPersistentDataStore())
        prefs = config.preferences()
        if hasattr(prefs, 'setInactiveSchedulingPolicy_'):
            prefs.setInactiveSchedulingPolicy_(web.WKInactiveSchedulingPolicyNone)
        for name in channels:
            config.userContentController().addScriptMessageHandler_name_(self, name)
        view = web.WKWebView.alloc().initWithFrame_configuration_(window.contentView().bounds(), config)
        view.setNavigationDelegate_(self)
        view.setAutoresizingMask_(a.NSViewWidthSizable | a.NSViewHeightSizable)
        window.setContentView_(view)
        return view

    @objc.python_method
    def open_scene(self):
        self.wall.stop()
        self.epoch += 1
        self.loaded = False
        # Negative nonces are for wallpaper captions, positive ones for the active viewer.
        self.newest_line = {}
        self.view.loadHTMLString_baseURL_(page(), None)

    def webView_decidePolicyForNavigationAction_decisionHandler_(self, view, action, decide):
        url = action.request().URL()
        allow = (not self.closed and view in (self.view, self.wall.view)
                 and action.targetFrame() is not None and action.targetFrame().isMainFrame()
                 and url is not None and str(url.absoluteString()) == 'about:blank')
        decide(web.WKNavigationActionPolicyAllow if allow else web.WKNavigationActionPolicyCancel)

    def webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_(self, view, params, frame, done):
        result = None
        try:
            if not self.closed and view == self.view and frame.isMainFrame():
                panel = a.NSOpenPanel.openPanel()
                panel.setTitle_('载入 ST 星图快照')
                panel.setAllowedFileTypes_(['json'])
                panel.setAllowsMultipleSelection_(False)
                panel.setCanChooseDirectories_(False)
                if panel.runModal() == a.NSModalResponseOK:
                    result = panel.URLs()
        finally:
            done(result)

    def webViewWebContentProcessDidTerminate_(self, view):
        if self.closed:
            return
        if view == self.wall.view:
            self.wall.failed()
        elif view == self.view:
            self.wall.stop()
            if alert('要重新打开星海吗？', '图形进程已停止。重开后会从 ST 读取最新星图。', True):
                self.open_scene()
            else:
                self.window.close()

    def userContentController_didReceiveScriptMessage_(self, controller, message):
        if self.closed or not message.frameInfo().isMainFrame():
            return
        source = message.webView()
        name = str(message.name())
        body = message.body()
        if source is not None and source == self.wall.view and name == 'wall':
            self.wall.did_receive(str(body))
        elif source == self.view:
            if name == 'sky':
                self.incoming(str(body))
            elif name == 'screen' and body == 'toggle':
                self.window.toggleFullScreen_(None)
            elif name == 'photo':
                try:
                    photo(body)
                except Exception:
                    alert('画面保存失败', '请重新取景并选择可写入的位置。')
            elif name == 'paper':
                try:
                    self.wall.command(str(body))
                except Exception:
                    self.wall.report('壁纸设置失败，请检查原图片和桌面设置后重试。')

    @objc.python_method
    def incoming(self, raw):
        if len(raw)>16384:
            return
        try:
            req = json.loads(raw)
            if not isinstance(req,dict) or req.get('action') not in ACTIONS:
                return
            action = req['action']
            if action=='line':
                if type(req.get('nonce')) is not int or not isinstance(req.get('id'),str):
                    return
                self.newest_line[req['nonce'] < 0] = req['nonce']
            elif action=='start':
                self.loaded = True
            if action in ('start','bind','refresh','confirmPair'):
                self.last_request = monotonic()
        except (ValueError, TypeError, RecursionError):
            return
        self.jobs.submit(self.work,req,self.epoch)

    @objc.python_method
    def work(self, request, epoch):
        with objc.autorelease_pool():
            if self.closed or self.epoch!=epoch:
                return
            act = request['action']
            if act=='line' and self.newest_line.get(request['nonce'] < 0) != request['nonce']:
                return
            try:
                result = self.session.handle(request)
            except Exception:
                result = dict(action=act,error='未完成本次请求，请在连接设置里重试。',state='locked',
                              nonce=request.get('nonce'))
            finally:
                request.clear()
            if result is not None and not self.closed:
                callAfter(self.send, result, epoch)

    @objc.python_method
    def send(self, reply, epoch):
        if not self.closed and self.epoch==epoch:
            self.js('window.desktopReceive?.('+json.dumps(reply,ensure_ascii=True,separators=(',',':'))+')')

    @objc.python_method
    def js(self, code):
        if not self.closed:
            self.view.evaluateJavaScript_completionHandler_(code, None)

    @objc.python_method
    def refresh(self):
        if self.loaded and not self.closed and (self.wall.window is not None or
                self.window.isVisible() and not self.window.isMiniaturized()):
            self.js('window.desktopRefresh?.()')

    @objc.typedSelector(b'v@:@')
    def tick_(self, timer):
        if self.closed:
            return
        self.wall.check()
        if monotonic()-self.last_tick >= 59:
            self.last_tick = monotonic()
            self.refresh()

    def windowDidDeminiaturize_(self, notice):
        self.refresh()

    def windowDidBecomeKey_(self, notice):
        if monotonic()-self.last_request>15:
            self.refresh()

    def windowDidEnterFullScreen_(self, notice):
        self.js('window.screenChanged?.(true)')

    def windowDidExitFullScreen_(self, notice):
        self.js('window.screenChanged?.(false)')

    def applicationDidChangeScreenParameters_(self, notice):
        if not self.closed and hasattr(self, 'wall') and a.NSScreen.screens():
            self.wall.display_changed()

    def applicationShouldHandleReopen_hasVisibleWindows_(self, app, visible):
        if not self.closed and hasattr(self, 'window'):
            self.window.deminiaturize_(None)
            self.window.makeKeyAndOrderFront_(None)
        return True

    def windowWillClose_(self, notice):
        self.shutdown()
        a.NSApplication.sharedApplication().terminate_(None)

    def applicationWillTerminate_(self, notice):
        self.shutdown()

    @objc.python_method
    def shutdown(self):
        if self.closed:
            return
        self.closed = True
        self.wall.stop()
        self.timer.invalidate()
        self.jobs.shutdown(wait=False,cancel_futures=True)
        for name in CHANNELS:
            self.view.configuration().userContentController().removeScriptMessageHandlerForName_(name)


def run():
    with objc.autorelease_pool():
        truststore.inject_into_ssl()
        app = a.NSApplication.sharedApplication()
        app.setActivationPolicy_(a.NSApplicationActivationPolicyRegular)
        menu(app)
        delegate = StarSeaDelegate.alloc().init()
        app.setDelegate_(delegate)
        app.run()
