"""Unfocused primary-monitor sky on an Xwayland desktop surface."""
import os
import sys
import gi
gi.require_version('Gtk','3.0')
gi.require_version('Gdk','3.0')
gi.require_version('GdkX11','3.0')
gi.require_version('WebKit2','4.1')
from gi.repository import Gtk, Gdk, GdkX11, Gio, GLib, WebKit2 as Web
from compose import page
from wall_protocol import caption, compact, read_frame, request

IDLE = 'org.gnome.Mutter.IdleMonitor'


class IdleMonitor:
    """Sample elapsed time only while a cruise waits for inactivity."""
    def __init__(self, notify):
        self.notify = notify
        self.timer = 0
        self.bus = None

    def enable(self, watch):
        if watch and not self.timer:
            self.timer = GLib.timeout_add(1000, self.poll)
            self.poll()
        elif not watch and self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0
            self.bus = None

    def poll(self):
        try:
            if not self.bus or self.bus.is_closed():
                self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
            self.bus.call(IDLE, '/org/gnome/Mutter/IdleMonitor/Core', IDLE, 'GetIdletime',
                          None, GLib.VariantType.new('(t)'), Gio.DBusCallFlags.NO_AUTO_START,
                          750, None, self.done, self.timer)
        except GLib.Error:
            self.notify(-1)
        return True

    def done(self, bus, result, timer):
        try:
            seconds = bus.call_finish(result).unpack()[0] // 1000
        except GLib.Error:
            seconds = -1
        if self.timer == timer:
            self.notify(seconds)


class Paper:
    def __init__(self, view):
        self.view = view
        self.idle = IdleMonitor(self.idle_changed)
        self.threshold = self.epoch = self.ticket = self.count = 0
        self.awake = False

    def send(self, hook, value):
        self.view.evaluate_javascript('window.'+hook+'?.('+compact(value)+')',
                                      -1, None, None, None, None, None)

    def idle_changed(self, seconds):
        self.awake = seconds >= self.threshold
        if not self.awake:
            self.ticket = 0
        self.send('paperIdle', seconds)

    def receive(self, raw):
        if raw.startswith(b'caption:'):
            msg = caption(raw[8:])
            if self.awake and self.epoch == msg['epoch'] and self.ticket == msg['ticket']:
                self.ticket = 0
                self.send('paperCaption', msg)
            return
        frame = read_frame(raw)
        cfg = frame.get('cruise', {})
        epoch = cfg['epoch'] if cfg.get('mode') == 2 and cfg['captions'] else 0
        threshold = cfg['idle'] if cfg.get('mode') else 0
        count = len(frame['stars'] or ())
        if (self.epoch, self.threshold, self.count) != (epoch, threshold, count):
            self.ticket = 0
            self.awake = not threshold
        self.epoch, self.threshold, self.count = epoch, threshold, count
        self.send('paperFrame', frame)
        self.idle.enable(threshold)

    def line(self, raw):
        if not self.epoch or not self.awake:
            return
        msg = request(raw)
        if self.epoch == msg['epoch'] and msg['index'] < self.count:
            self.ticket = msg['ticket']
            print('line:'+compact(msg), flush=True)



def run():
    display = Gdk.Display.get_default()
    if not isinstance(display,GdkX11.X11Display):
        return 2
    desk = Gtk.Window()
    desk.set_wmclass('OrbisStarSeaWall','OrbisStarSeaWall')
    desk.set_title('Orbis StarSea Wallpaper')
    desk.set_decorated(False)
    desk.set_type_hint(Gdk.WindowTypeHint.DESKTOP)
    desk.set_skip_taskbar_hint(True)
    desk.set_skip_pager_hint(True)
    desk.set_accept_focus(False)
    desk.set_focus_on_map(False)
    desk.set_keep_below(True)
    desk.stick()

    def position(*_):
        mon = display.get_primary_monitor() or display.get_monitor(0)
        if mon:
            r = mon.get_geometry()
            desk.move(r.x,r.y)
            desk.resize(r.width,r.height)
    position()
    desk.get_screen().connect('monitors-changed',position)
    web = Web.WebView.new_with_context(Web.WebContext.new_ephemeral())
    prefs = web.get_settings()
    prefs.set_enable_webgl(True)
    prefs.set_hardware_acceleration_policy(Web.HardwareAccelerationPolicy.ALWAYS)
    prefs.set_allow_file_access_from_file_urls(False)
    prefs.set_allow_universal_access_from_file_urls(False)
    web.set_is_muted(True)
    web.connect('web-process-terminated',lambda *_: Gtk.main_quit())
    desk.connect('destroy',lambda *_: Gtk.main_quit())
    desk.add(web)
    desk.realize()
    desk.get_window().set_pass_through(True)
    desk.get_window().set_opacity(0.0)
    paper = Paper(web)
    pending = bytearray()
    def read_frame(fd,flags):
        data = os.read(fd, 262144)
        if not data:
            Gtk.main_quit()
            return False
        pending.extend(data)
        while b'\n' in pending:
            idx = pending.index(10)
            try:
                paper.receive(pending[:idx])
            except (ValueError, RecursionError):
                Gtk.main_quit()
                return False
            del pending[:idx+1]
        return True
    def signal(bus,result):
        msg = result.get_js_value().to_string()
        if msg=='ready':
            print('ready',flush=True)
            GLib.io_add_watch(0,GLib.IO_IN|GLib.IO_HUP|GLib.IO_ERR,read_frame)
        elif msg.startswith('line:'):
            try:
                paper.line(msg[5:])
            except (ValueError, RecursionError):
                pass
        elif msg=='failed':
            Gtk.main_quit()
    channel = web.get_user_content_manager()
    channel.connect('script-message-received::wall',signal)
    channel.register_script_message_handler('wall')
    desk.show_all()
    web.load_html(page(paper=True),'about:blank')
    Gtk.main()
    paper.idle.enable(False)
    return 0


if __name__=='__main__':
    sys.exit(run())
