#!/usr/bin/python3 -B
"""星海桌面。WebKitGTK 负责渲染，原生端负责 ST 设备授权与同步。"""
import os
import sys
import json
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from time import monotonic

import gi
gi.require_version('Gtk','3.0')
gi.require_version('WebKit2','4.1')
from gi.repository import Gtk, WebKit2 as Web, GLib, Gio, Gdk, GdkPixbuf
from session import Session
from wallpaper import Wallpaper
from compose import page, HERE

APP_ID='org.orbis.StarSea'
ACTIONS={'start','refresh','bind','line','summary','forget','revoke','pair','receipt','confirmPair','cancelPair'}


class Window:
    def __init__(self, app, session=None):
        self.window = Gtk.ApplicationWindow(application=app)
        self.window.set_title('星海桌面 · Orbis')
        self.window.set_default_size(1320,830)
        self.window.set_size_request(670,460)
        self.window.set_icon(GdkPixbuf.Pixbuf.new_from_file_at_size(str(HERE/'orbis.svg'),128,128))
        self.window.connect('destroy', self.close)
        self.window.connect('window-state-event', self.window_state)
        self.window.connect('focus-in-event', self.on_focus)
        self.closed = self.minimized = False
        self.loaded = False
        self.wall = Wallpaper(self)
        self.jobs = ThreadPoolExecutor(max_workers=1, thread_name_prefix='atlas')
        self.session = session or Session()
        self.newest_line = {}
        self.epoch = 0
        self.last_request = monotonic()
        context=Web.WebContext.new_ephemeral()
        context.connect('download-started',self.download)
        self.view=Web.WebView.new_with_context(context)
        settings=self.view.get_settings()
        settings.set_enable_webgl(True)
        settings.set_enable_fullscreen(True)
        settings.set_hardware_acceleration_policy(Web.HardwareAccelerationPolicy.ALWAYS)
        settings.set_enable_developer_extras(False)
        settings.set_enable_write_console_messages_to_stdout(False)
        settings.set_allow_file_access_from_file_urls(False)
        settings.set_allow_universal_access_from_file_urls(False)
        bus=self.view.get_user_content_manager()
        bus.connect('script-message-received::sky',self.incoming)
        bus.register_script_message_handler('sky')
        bus.connect('script-message-received::paper',self.paper_request)
        bus.register_script_message_handler('paper')
        self.view.connect('decide-policy',self.policy)
        self.view.connect('context-menu',lambda *_:True)
        self.view.connect('web-process-terminated',self.terminated)
        self.view.connect('enter-fullscreen',self.fullscreen,True)
        self.view.connect('leave-fullscreen',self.fullscreen,False)
        self.window.add(self.view)
        self.tid=GLib.timeout_add_seconds(60,self.refresh)
        self.open_scene()

    def paper_request(self, bus, result):
        if not self.closed:
            self.wall.command(result.get_js_value().to_string())

    def open_scene(self):
        self.wall.stop()
        self.epoch+=1
        self.loaded=False
        self.newest_line.clear()
        self.view.load_html(page(), 'about:blank')

    def policy(self,view,decision,kind):
        if kind in (Web.PolicyDecisionType.NAVIGATION_ACTION, Web.PolicyDecisionType.NEW_WINDOW_ACTION):
            uri=decision.get_navigation_action().get_request().get_uri()
            # The camera creates a local PNG blob. Keep the scene in place.
            if kind == Web.PolicyDecisionType.NAVIGATION_ACTION and uri.startswith('blob:null/'):
                decision.download()
                return True
            if uri!='about:blank' or kind==Web.PolicyDecisionType.NEW_WINDOW_ACTION:
                decision.ignore()
                return True
        return False

    def fullscreen(self,web,enabled):
        if enabled:self.window.fullscreen()
        else:self.window.unfullscreen()
        return False

    def download(self,context,task):
        def choose(download, name):
            response = download.get_response()
            if not (response and response.get_mime_type() == 'image/png'
                    and response.get_uri().startswith('blob:null/') and name and name.lower().endswith('.png')):
                download.cancel()
                return True
            dlg=Gtk.FileChooserNative.new('保存星海画面',self.window,Gtk.FileChooserAction.SAVE,'保存','取消')
            dlg.set_do_overwrite_confirmation(True)
            dlg.set_current_name(Path(name).name)
            if dlg.run()==Gtk.ResponseType.ACCEPT:
                download.set_allow_overwrite(True)
                download.set_destination(Path(dlg.get_filename()).as_uri())
            else:download.cancel()
            dlg.destroy()
            return True
        task.connect('decide-destination',choose)

    def terminated(self,view,reason):
        if self.closed:return
        alert=Gtk.MessageDialog(transient_for=self.window,modal=True,buttons=Gtk.ButtonsType.OK_CANCEL,text='重新打开星海？')
        alert.format_secondary_text('图形进程已停止。重新打开会从 ST 读取最新星图。')
        resp=alert.run();alert.destroy()
        if resp==Gtk.ResponseType.OK:self.open_scene()
        else:self.window.destroy()

    def close(self,*_):
        self.closed=True
        self.wall.stop()
        GLib.source_remove(self.tid)
        self.jobs.shutdown(wait=False,cancel_futures=True)

    def js(self,code):
        if not self.closed:
            self.view.evaluate_javascript(code,-1,None,None,None,None,None)

    def window_state(self,window,event):
        prior=self.minimized
        self.minimized=bool(event.new_window_state & (Gdk.WindowState.ICONIFIED | Gdk.WindowState.WITHDRAWN))
        if prior and not self.minimized:self.refresh()
        return False

    def on_focus(self,*_):
        if monotonic()-self.last_request>15:self.refresh()
        return False

    def refresh(self):
        if self.loaded and (not self.minimized or self.wall.proc) and self.window.get_visible() and not self.closed:
            self.js('window.desktopRefresh?.()')
        return not self.closed

    def incoming(self,bus,result):
        if self.closed:return
        try:
            raw=result.get_js_value().to_string()
            if len(raw)>16384:return
            req=json.loads(raw)
            if not isinstance(req,dict) or req.get('action') not in ACTIONS:return
            action=req['action']
            if action=='line':
                if type(req.get('nonce')) is not int or not isinstance(req.get('id'),str):return
                # Negative nonces belong to the wallpaper. An unrelated click
                # in the foreground keeps its own request and vice versa.
                self.newest_line[req['nonce'] < 0]=req['nonce']
            elif action=='start':self.loaded=True
            if action in ('start','bind','refresh','confirmPair'):self.last_request=monotonic()
        except (ValueError, TypeError,GLib.Error):return
        self.jobs.submit(self.work,req,self.epoch)

    def work(self,request,epoch):
        if self.closed or self.epoch!=epoch:return
        act=request['action']
        if act=='line' and self.newest_line.get(request['nonce'] < 0)!=request['nonce']:return
        try:
            result=self.session.handle(request)
        except Exception:
            result=dict(action=act,error='未完成本次请求，请在连接设置里重试。',state='locked',nonce=request.get('nonce'))
        finally:
            request.clear()
        if result is not None and not self.closed:
            GLib.idle_add(self.send,result,epoch)

    def send(self,reply,epoch):
        if not self.closed and self.epoch==epoch:
            self.js('window.desktopReceive?.('+json.dumps(reply,ensure_ascii=True,separators=(',',':'))+')')
        return False


class Galaxy(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID,flags=Gio.ApplicationFlags.FLAGS_NONE)
        self.main=None
    def do_activate(self):
        if self.main is None or self.main.closed:
            self.main=Window(self)
            self.main.window.show_all()
        self.main.window.present()

if __name__=='__main__':
    os.umask(0o077)
    GLib.set_application_name('星海桌面')
    GLib.set_prgname(APP_ID)
    sys.exit(Galaxy().run([sys.argv[0]]))
