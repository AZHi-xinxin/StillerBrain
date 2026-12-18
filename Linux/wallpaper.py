"""GNOME desktop controls. The host owns ST, the renderer receives star positions and optional single captions."""
import base64
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
from gi.repository import Gio, GLib, Gdk
from background import Background
from compose import HERE
from wall_protocol import caption, compact, read_frame, request

UUID = 'starsea-wallpaper@orbis.local'
EXT = 'org.gnome.Shell.Extensions'
API = 'org.orbis.StarSea.Wallpaper'
ROOT = '/org/gnome/Shell'


def shell(method, args=None, iface=EXT, path=ROOT):
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    return bus.call_sync('org.gnome.Shell', path, iface, method, args, None,
                         Gio.DBusCallFlags.NO_AUTO_START, 1800, None).unpack()[0]


def visible():
    return shell('ListVisible', None, API, '/org/orbis/StarSea/Wallpaper')


def extension_dir():
    return Path(GLib.get_user_data_dir())/'gnome-shell'/'extensions'/UUID


def same_files(folder):
    return all((folder/name).is_file() and
               (folder/name).read_bytes() == (HERE/'extension'/name).read_bytes()
               for name in ('metadata.json', 'extension.js'))


def detect():
    if not os.environ.get('DISPLAY'):
        return 'unavailable'
    try:
        version = shell('Get', GLib.Variant('(ss)', (EXT, 'ShellVersion')),
                        'org.freedesktop.DBus.Properties')
        if version.split('.')[0] != '50':
            return 'unavailable'
        info = shell('GetExtensionInfo', GLib.Variant('(s)', (UUID,)))
        folder = extension_dir()
        if info and Path(info.get('path','')) != folder:
            return 'different'
        if not folder.exists():
            return 'install'
        if not same_files(folder):
            return 'different'
        if not info:
            return 'login'
        if int(info.get('state',0)) == 1:
            visible()
            return 'ready'
        if not info.get('canChange', True):
            return 'disabled'
        return 'enable'
    except (OSError, GLib.Error, ValueError):
        return 'unavailable'


def install():
    folder = extension_dir()
    folder.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder.parent) as td:
        package = Path(td)/UUID
        package.mkdir()
        for name in ('metadata.json','extension.js'):
            shutil.copyfile(HERE/'extension'/name, package/name)
        if folder.exists() or not same_files(package):
            raise ValueError('请重新打开壁纸设置，检查组件版本。')
        package.rename(folder)


class Wallpaper:
    def __init__(self, window):
        self.host = window
        self.bg = Background()
        self.proc = None
        self.timer = 0
        self.ready = self.visible = False
        self.sending = self.pending = None
        self.mode = None
        self._clear_captions()

    def _clear_captions(self):
        self.line_epoch = self.line_ticket = self.queued_line = None
        self.star_count = 0

    def _can_read(self):
        device = self.host.session.device
        return bool(device and device.get('state') == 'active' and device.get('proof'))

    def _frame(self, raw):
        try:
            data = read_frame(raw)
        except (ValueError, RecursionError):
            self.stop()
            self.report('星图数据有变，请重新开启动态壁纸。')
            return
        cfg = data.get('cruise', {})
        count = len(data['stars'] or ())
        allowed = cfg.get('mode') == 2 and cfg.get('captions') and count and self._can_read()
        epoch = cfg['epoch'] if allowed else None
        if not allowed and cfg:
            cfg['captions'] = False
        if epoch != self.line_epoch or count != self.star_count:
            self._clear_captions()
        self.line_epoch, self.star_count = epoch, count
        self.pending = (compact(data)+'\n').encode()
        self.flush()

    def _request(self, raw):
        if not self.line_epoch or not self._can_read():
            return
        msg = request(raw)
        if msg['epoch'] == self.line_epoch and msg['index'] < self.star_count:
            self.queued_line = None
            self.line_ticket = msg['ticket']
            self.host.js('window.paperRequest?.('+compact(msg)+')')

    def _caption(self, raw):
        if not self.line_ticket or not self._can_read():
            return
        msg = caption(raw)
        if msg['epoch'] == self.line_epoch and msg['ticket'] == self.line_ticket:
            self.line_ticket = None
            self.queued_line = ('caption:'+compact(msg)+'\n').encode()
            self.flush()

    def report(self, note='', probe=False):
        if self.host.closed:
            return
        if probe or not self.mode:
            self.mode = detect()
        monitor = self.host.window.get_display().get_primary_monitor()
        if not monitor:
            monitor = self.host.window.get_display().get_monitor(0)
        r = monitor.get_geometry()
        state = dict(mode=self.mode, active=bool(self.proc), playing=self.visible,
                     static=self.bg.available(), restore=self.bg.can_restore(),
                     ratio=r.width/max(1,r.height), note=note)
        self.host.js('window.wallState?.('+json.dumps(state)+')')

    def command(self, command):
        try:
            if command == 'stop':
                self.stop()
                self.report('动态壁纸已停止。', True)
            elif command == 'install' and detect() == 'install':
                install()
                self.report('组件已放好。下次登录电脑后，在这里点「设为动态壁纸」。', True)
            elif command == 'start' and not self.proc and detect() in ('enable','ready'):
                if detect() == 'enable':
                    if not shell('EnableExtension',GLib.Variant('(s)',(UUID,))):
                        raise ValueError('请在系统「扩展」中启用星海壁纸。')
                self.mode = 'ready'
                self.launch()
                self.report()
            elif command == 'restore':
                self.stop()
                self.bg.restore()
                self.report('已恢复原壁纸。')
            elif command.startswith('jpeg:'):
                raw = base64.b64decode(command[5:], validate=True)
                self.bg.set_image(raw)
                self.stop()
                self.report('已设为静态壁纸，关闭星海后仍会保留。')
            elif command.startswith('sky:') and self.proc:
                self._frame(command[4:])
            elif command.startswith('caption:'):
                if self.proc:
                    try:
                        self._caption(command[8:])
                    except (ValueError, RecursionError):
                        pass
            elif command == 'state':
                self.report(probe=True)
            elif not command.startswith('sky:'):
                self.report('请按当前组件状态重试。',True)
        except (GLib.Error, OSError, ValueError) as e:
            self.report(str(e) if isinstance(e,ValueError) else '未能应用壁纸，请检查桌面组件和文件权限。')

    def launch(self):
        launcher = Gio.SubprocessLauncher.new(Gio.SubprocessFlags.STDIN_PIPE|Gio.SubprocessFlags.STDOUT_PIPE)
        launcher.setenv('GDK_BACKEND','x11',True)
        launcher.unsetenv('DESKTOP_STARTUP_ID')
        launcher.unsetenv('XDG_ACTIVATION_TOKEN')
        p = launcher.spawnv([sys.executable,'-B',str(HERE/'wall_render.py')])
        self.proc = p
        self.started = time.monotonic()
        self.stdout = Gio.DataInputStream.new(p.get_stdout_pipe())
        self.stdout.read_line_async(GLib.PRIORITY_DEFAULT,None,self.hello,p)
        p.wait_async(None,self.exited)
        self.timer = GLib.timeout_add(700,self.check)

    def hello(self, stream, res, p):
        if p != self.proc:return
        try:
            data,_ = stream.read_line_finish(res)
            self.ready = data == b'ready'
        except GLib.Error:
            self.ready = False
        if not self.ready:
            self.stop()
            self.report('动态画面启动失败，请检查图形加速。')
            return
        self.flush()
        stream.read_line_async(GLib.PRIORITY_DEFAULT, None, self.receive, p)

    def receive(self, stream, res, p):
        if p != self.proc:
            return
        try:
            data, _ = stream.read_line_finish(res)
        except GLib.Error:
            data = None
        if not data:
            self.stop()
            self.report('壁纸连接已关闭，请重新启动动态壁纸。')
            return
        if data.startswith(b'line:'):
            try:
                self._request(data[5:])
            except (ValueError, RecursionError):
                pass
        stream.read_line_async(GLib.PRIORITY_DEFAULT, None, self.receive, p)

    def check(self):
        p = self.proc
        if not p:return False
        if self.ready:
            try:
                found = int(p.get_identifier()) in visible()
            except (GLib.Error,ValueError,TypeError):
                found = False
            if found and not self.visible:
                self.visible = True
                self.report('星海已在桌面播放，最小化窗口即可查看。')
            if found:
                return True
        if self.visible or time.monotonic()-self.started>45:
            self.timer = 0
            self.stop()
            self.report('桌面组件未接收到星海画面，已停止播放。',True)
            return False
        return True

    def flush(self):
        if not self.ready or self.sending:return
        # Coalesce scene updates without letting a late caption replace a frame.
        if self.pending:
            self.sending, self.pending = self.pending, None
        elif self.queued_line and self._can_read():
            self.sending, self.queued_line = self.queued_line, None
        else:
            self.queued_line = None
            return
        self.proc.get_stdin_pipe().write_all_async(self.sending, GLib.PRIORITY_DEFAULT,None,self.sent,self.proc)

    def sent(self,stream,res,p):
        if self.proc != p:return
        self.sending = None
        try:
            stream.write_all_finish(res)
            self.flush()
        except GLib.Error:
            self.stop()
            self.report('壁纸连接中断，请重新启动动态壁纸。')

    def exited(self, p, result):
        p.wait_finish(result)
        if p == self.proc:
            self.stop(kill=False)
            self.report('动态画面已退出，可重新启动。')

    def stop(self,kill=True):
        p,self.proc=self.proc,None
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer=0
        self.ready=self.visible=False
        self.pending=self.sending=None
        self._clear_captions()
        if p and kill:p.force_exit()
