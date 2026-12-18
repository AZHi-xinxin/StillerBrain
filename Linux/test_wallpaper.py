"""GNOME host tests with synthetic messages, no desktop or ST changes."""
import io
import json
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import Mock, patch

import wall_render
import wallpaper
from sky import Window
from wall_protocol import caption, compact, read_frame, request


SCENE = dict(stars=[[0, 100, 0], [3, None, 1]], trails=[[1000, 2000]],
             demo=10000, lens=13, quality=2, color=1.2, light=1)
OPTIONS = dict(mode=2, idle=0, captions=True, epoch=42)
ASK = dict(epoch=42, index=0, ticket=7)
REPLY = dict(epoch=42, ticket=7, text='星河 🌌\n「\u2028」\\"</script>')


def scene(**options):
    return compact(dict(SCENE, cruise={**OPTIONS, **options}))


class WireTests(unittest.TestCase):
    def test_basic_and_allowed_options(self):
        self.assertEqual(read_frame(compact(SCENE)), SCENE)
        for mode in range(3):
            for idle in (0, 60, 180, 300, 600):
                data = read_frame(scene(mode=mode, idle=idle, captions=mode == 2))
                self.assertEqual(data['cruise']['idle'], idle)
        self.assertEqual(caption(compact(dict(REPLY, text='🌠'*128)))['text'], '🌠'*128)

    def test_frame_contract(self):
        for options in (dict(mode=3), dict(mode=True), dict(idle=1), dict(idle=60.0),
                        dict(captions='yes'), dict(epoch=0), dict(epoch=1<<53), dict(id='extra')):
            with self.assertRaises(ValueError):
                read_frame(scene(**options))
        for fields in (dict(stars=[['x', 123, 0]]), dict(stars=[[0, -1, 0]]),
                       dict(trails=[[None, 'x']]), dict(token='x'), dict(cruise=None)):
            with self.assertRaises(ValueError):
                read_frame(compact(dict(SCENE, **fields)))

    def test_message_contract(self):
        for k in ('ticket', 'epoch'):
            for v in (False, 0, -1, 1.0, 1<<53):
                with self.assertRaises(ValueError):
                    request(compact({**ASK, k:v}))
                with self.assertRaises(ValueError):
                    caption(compact({**REPLY, k:v}))
        for fields in (dict(index=True), dict(index=50000), dict(index=-1), dict(url='x')):
            with self.assertRaises(ValueError):
                request(compact(dict(ASK, **fields)))
        for fields in (dict(text='🌠'*129), dict(text=None), dict(text='\ud800'), dict(id='x')):
            with self.assertRaises(ValueError):
                caption(compact(dict(REPLY, **fields)))


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.host = SimpleNamespace(closed=False, js=Mock(),
                                    session=SimpleNamespace(device={'state':'active','proof':True}))
        with patch.object(wallpaper, 'Background'):
            self.wall = wallpaper.Wallpaper(self.host)
        self.wall.proc = Mock()
        self.wall.report = Mock()
        self.wall.command('sky:'+scene())

    def test_ticket_single_use_and_order(self):
        w = self.wall
        w._request(compact(ASK))
        self.host.js.assert_called_once_with('window.paperRequest?.('+compact(ASK)+')')
        for msg in (dict(REPLY, ticket=1), dict(REPLY, epoch=41), dict(REPLY, text='a'*129)):
            w.command('caption:'+compact(msg))
            self.assertIsNone(w.queued_line)
        w.command('caption:'+compact(REPLY))
        w.ready = True
        stream = w.proc.get_stdin_pipe()
        w.flush()
        self.assertEqual(w.sending, (scene()+'\n').encode())
        w.sent(stream, None, w.proc)
        self.assertEqual(w.sending, ('caption:'+compact(REPLY)+'\n').encode())
        w.sent(stream, None, w.proc)
        w.command('caption:'+compact(REPLY))
        self.assertIsNone(w.sending)

    def test_disallowed_requests(self):
        w = self.wall
        for fields in (dict(epoch=43), dict(index=2)):
            w._request(compact(dict(ASK, **fields)))
        for frame in (scene(mode=0), scene(mode=1), scene(captions=False),
                      compact(SCENE), compact(dict(SCENE, stars=None, cruise=OPTIONS))):
            w.command('sky:'+frame)
            w._request(compact(ASK))
        self.host.session.device = None
        w.command('sky:'+scene())
        w._request(compact(ASK))
        self.host.js.assert_not_called()
        self.assertFalse(json.loads(w.pending)['cruise']['captions'])

    def test_epoch_stop_revoke_and_queue(self):
        w = self.wall
        w._request(compact(ASK))
        w.command('caption:'+compact(REPLY))
        self.assertIsNotNone(w.queued_line)
        w.command('sky:'+scene(epoch=43))
        self.assertIsNone(w.queued_line)
        w.command('sky:'+scene())
        w._request(compact(ASK))
        self.host.session.device = None
        w.command('caption:'+compact(REPLY))
        self.assertIsNone(w.queued_line)
        w.stop()
        self.assertIsNone(w.line_ticket)
        self.assertIsNone(w.line_epoch)
        self.assertIsNone(w.pending)

    def test_bad_frame_closes(self):
        self.wall.command('sky:{}')
        self.assertIsNone(self.wall.proc)
        self.assertIsNone(self.wall.line_epoch)

    def test_distinct_nonce_channels(self):
        window = Window.__new__(Window)
        window.newest_line = {}
        window.closed = False
        window.jobs, window.session = Mock(), Mock()
        window.session.handle.return_value = None
        window.epoch = 1
        for nonce in (1, -1, -2):
            data = Mock()
            data.get_js_value().to_string.return_value = compact(dict(action='line',nonce=nonce,id='demo'))
            window.incoming(None, data)
        for call in window.jobs.submit.call_args_list:
            call.args[0](*call.args[1:])
        self.assertEqual(window.session.handle.call_count, 2)


class RendererTests(unittest.TestCase):
    def setUp(self):
        self.view = Mock()
        self.paper = wall_render.Paper(self.view)
        self.paper.idle = Mock()

    def test_caption_once_and_json(self):
        p = self.paper
        p.receive(scene().encode())
        with redirect_stdout(io.StringIO()) as lines:
            p.line(compact(ASK))
        self.assertEqual(lines.getvalue(), 'line:'+compact(ASK)+'\n')
        msg = ('caption:'+compact(REPLY)).encode()
        p.receive(msg)
        p.receive(msg)
        self.assertEqual(self.view.evaluate_javascript.call_count, 2)
        self.assertEqual(self.view.evaluate_javascript.call_args.args[0],
                         'window.paperCaption?.('+compact(REPLY)+')')

    def test_activity_cancels_late_caption(self):
        p = self.paper
        p.receive(scene(idle=60).encode())
        with redirect_stdout(io.StringIO()) as lines:
            p.line(compact(ASK))
            p.idle_changed(60)
            p.line(compact(ASK))
            p.idle_changed(0)
            p.receive(('caption:'+compact(REPLY)).encode())
            p.idle_changed(-1)
            p.line(compact(ASK))
            p.receive(compact(SCENE).encode())
            p.line(compact(ASK))
        self.assertEqual(lines.getvalue().count('line:'), 1)
        p.idle.enable.assert_called_with(0)
        self.assertFalse(any('paperCaption' in c.args[0] for c in self.view.evaluate_javascript.call_args_list))

    def test_idle_failure_and_stale_callback(self):
        seen = []
        m = wall_render.IdleMonitor(seen.append)
        bus = Mock()
        bus.call_finish.side_effect = wall_render.GLib.Error('offline')
        m.timer = 7
        m.done(bus, None, 7)
        bus.call_finish.side_effect = None
        bus.call_finish.return_value.unpack.return_value = (61234,)
        m.done(bus, None, 7)
        m.timer = 8
        m.done(bus, None, 7)
        self.assertEqual(seen, [-1, 61])


if __name__ == '__main__':
    unittest.main()
