"""Run with python3 -B -m unittest -v test_desktop. All payloads are synthetic."""
import base64
import importlib.util
from contextlib import nullcontext
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import secrets
import tempfile
from threading import Thread
import time
import unittest
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives import hashes,serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import atlas_client as api
from background import Background
import pairing
from session import Session
from vault import Vault,VaultError
from wallpaper import Wallpaper, frame, idle_seconds


class MemoryKeychain:
    kSecClass,kSecClassGenericPassword,kSecAttrAccount,kSecAttrService,kSecReturnData,kSecMatchLimit,\
        kSecMatchLimitOne,kSecValueData,kSecAttrLabel = range(9)
    errSecSuccess = 0
    errSecItemNotFound = -25300
    data = None
    locked = False

    def SecItemCopyMatching(self, query, unused):
        if self.locked:
            return -25308,None
        return (0,self.data) if self.data else (self.errSecItemNotFound,None)

    def SecItemAdd(self, query, unused):
        self.data = query[self.kSecValueData]
        return 0,None

    def SecItemUpdate(self, query, changes):
        if self.locked:
            return -25308
        if not self.data:
            return self.errSecItemNotFound
        self.data = changes[self.kSecValueData]
        return 0

    def SecItemDelete(self, query):
        self.data = None
        return 0


class Backend(BaseHTTPRequestHandler):
    def log_message(self,*args): pass

    def do_GET(self):
        status = 200
        s = self.server
        data = json.loads(self.rfile.read(int(self.headers.get('Content-Length',0))) or b'{}')
        token = self.headers.get('Authorization','').removeprefix('Bearer ')
        s.calls.append(self.path)
        if self.path == '/v1/st/atlas/capabilities':
            obj = dict(schema='orbis.st.atlas-bootstrap/1', service='stillerbrain',scope='atlas.metadata.read',
                       atlasSchema='orbis.st.atlas/1', enabled=True)
        elif self.path == '/v1/st/atlas/grants' and token == s.key:
            s.verifier = data['verifier']
            obj = dict(schema='orbis.st.atlas-register-result/1', requestId=data['requestId'],grantId='b'*32,
                       status='active',scope='atlas.metadata.read',expiresAt=None)
        elif hashlib.sha256(token.encode()).hexdigest()!=s.verifier:
            obj,status = {},401
        elif self.path == '/v1/atlas':
            stamp='2026-12-17T00:00:00Z'
            obj = dict(schema='orbis.st.atlas/1', generatedAt=stamp,truncated=False,
                       stars=[dict(id='d'*64,type='学习',storedAt=stamp)],edges=[])
        elif self.path == '/v1/st/atlas/grants/revoke':
            obj = dict(schema='orbis.st.atlas-revoke-result/1',status='revoked')
        elif self.headers.get('X-Atlas-Summary-Proof') != hmac.new(s.key.encode(),
                ('orbis.st.atlas-summary/1\n'+s.verifier).encode(),hashlib.sha256).hexdigest():
            obj,status = {},403
        elif self.path == '/v1/st/atlas/summary':
            obj = dict(schema='orbis.st.atlas-summary-result/1',id=data['id'],line=None if data['id']=='0'*64 else '合成摘要')
        elif self.path == '/v1/st/atlas/orbit':
            obj = dict(identity=['模拟星海'],identityMore=False,merges=[],transient=[])
        else:
            obj,status = {},404
        raw = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
    do_POST=do_GET


class Device(unittest.TestCase):
    def setUp(self):
        self.keys=MemoryKeychain()
        self.vault=Vault(self.keys)
        self.session=Session(self.vault)
        self.server=s=HTTPServer(('127.0.0.1',0),Backend)
        s.key=secrets.token_hex(30)
        s.calls=[]
        s.verifier=None
        self.base='http://127.0.0.1:'+str(s.server_port)
        self.thread=Thread(target=s.serve_forever,args=(0.02,),daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def test_grant_reload_summary_revoke(self):
        send=self.session.handle
        self.assertEqual('empty',send(dict(action='start'))['state'])
        ans=send(dict(action='bind',address=self.base,key=self.server.key,enabled=True))
        self.assertEqual('active',ans['state'])
        self.assertEqual(['模拟星海'],ans['events']['identity'])
        self.assertEqual(['d'*64],ans['snapshot']['ids'])
        self.assertNotIn(self.server.key.encode(),self.keys.data)
        self.assertNotIn(self.vault.load()['token'],json.dumps(ans))
        send=Session(self.vault).handle
        self.assertEqual('active',send(dict(action='start'))['state'])
        self.assertEqual('合成摘要',send(dict(action='line',id='d'*64,nonce=1))['line'])
        self.assertIsNone(send(dict(action='line',id='c'*64,nonce=2))['line'])
        self.assertFalse(send(dict(action='summary',enabled=False))['enabled'])
        self.assertIsNone(send(dict(action='line',id='d'*64,nonce=3))['line'])
        self.assertTrue(send(dict(action='summary',enabled=True,key=self.server.key))['enabled'])
        self.assertTrue(send(dict(action='revoke'))['reset'])
        self.assertIsNone(self.vault.load())

    def test_pending_retries_same_device(self):
        send=self.session.handle
        result=send(dict(action='bind',address=self.base,key=secrets.token_hex(28)))
        self.assertEqual('pending',result['state'])
        device=self.vault.load()
        self.assertEqual('active',send(dict(action='bind',key=self.server.key))['state'])
        self.assertEqual(device['deviceId'],self.vault.load()['deviceId'])
        self.assertTrue(send(dict(action='forget'))['reset'])
        self.assertNotIn('/v1/st/atlas/grants/revoke',self.server.calls)

    def test_locked_keychain(self):
        self.keys.locked=True
        self.assertEqual('locked',self.session.handle(dict(action='start'))['state'])
        self.assertFalse(self.server.calls)

    def test_reject_bad_keychain(self):
        self.keys.data=b'{"state":"active"}'
        with self.assertRaises(VaultError): self.vault.load()

    def test_pair_expiry(self):
        p=pairing.Pairing()
        p.expires=time.time()-1
        with self.assertRaises(pairing.PairError): p.open('oskyr1.invalid')

    def test_scan_and_confirm(self):
        captured=[]
        encode=pairing._qr_uri
        with patch('pairing._qr_uri',lambda raw: captured.append(raw) or encode(raw)):
            qr=self.session.handle(dict(action='pair'))
        self.assertTrue(qr['qr'].startswith('data:image/png;base64,'))
        text=captured[0]
        decode=lambda value:base64.urlsafe_b64decode(value+'='*(-len(value)%4))
        invitation=json.loads(decode(text[6:]))
        self.assertNotIn('token',invitation)
        self.server.verifier=invitation['verifier']
        context=hashlib.sha256(text.encode()).digest()
        private=ec.generate_private_key(ec.SECP256R1())
        pub=private.public_key().public_bytes(serialization.Encoding.X962,serialization.PublicFormat.UncompressedPoint)
        peer=ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(),decode(invitation['publicKey']))
        secret=private.exchange(ec.ECDH(),peer)
        key=HKDF(algorithm=hashes.SHA256(),length=32,salt=context,info=b'orbis.st.pair.receipt/1').derive(secret)
        plain=json.dumps(dict(root=self.base,grantId='1'*32)).encode()
        nonce=secrets.token_bytes(12)
        obj=pub+nonce+AESGCM(key).encrypt(nonce,plain,context)
        receipt='oskyr1.'+pairing._b64(obj)
        altered='oskyr1.'+pairing._b64(obj[:-1]+bytes([obj[-1]^1]))
        self.assertIn('error',self.session.handle(dict(action='receipt',receipt=altered)))
        ans=self.session.handle(dict(action='receipt',receipt=receipt))
        self.assertEqual(ans['confirmCode'],pairing._code(hashlib.sha256(receipt.encode()).digest()))
        self.assertIsNone(self.vault.load())
        self.assertFalse(self.server.calls)
        result=self.session.handle(dict(action='confirmPair'))
        self.assertEqual('active',result['state'])
        self.assertEqual(['d'*64],result['snapshot']['ids'])

    def test_address_rules(self):
        self.assertEqual('https://example.com/path/v1',api.normalize('https://EXAMPLE.COM/path/v1/'))
        for address in ('https://user@example.com','http://example.com','https://example.com/v1/chat/completions'):
            with self.assertRaises(api.AtlasError):api.normalize(address)


class Pictures:
    def __init__(self,path):
        self.path=path
        self.opts={'scale':1,'rgba':[0.3,0.4,0.5,1]}
    def current(self):return self.path
    def options(self):return self.opts
    def apply(self,path,options=None):self.path=path;self.opts=options


class Paper(unittest.TestCase):
    def setUp(self):
        td=tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root=Path(td.name).resolve()
        self.old=self.root/'原图.jpg'
        self.old.write_bytes(b'original')
        self.desktop=Pictures(self.old)
        self.bg=Background(self.desktop,self.root/'wallpaper')

    def test_replace_twice_restore(self):
        options=self.desktop.opts.copy()
        self.assertEqual((True,False),self.bg.state())
        self.bg.set_image(b'1')
        self.bg.set_image(b'2')
        self.assertEqual((True,True),self.bg.state())
        self.bg.restore()
        self.assertEqual(self.old,self.desktop.path)
        self.assertEqual(options,self.desktop.opts)

    def test_manual_picture_retained(self):
        self.bg.set_image(b'1')
        other=self.root/'新图.jpg'
        other.write_bytes(b'other')
        self.desktop.path=other
        with self.assertRaises(ValueError):self.bg.restore()
        self.assertEqual(other,self.desktop.path)

    def test_inaccessible_original(self):
        self.old.unlink()
        self.assertEqual((False,False),self.bg.state())
        with self.assertRaises(ValueError):self.bg.set_image(b'x')

    def test_failed_change_keeps_original(self):
        with patch.object(self.desktop,'apply',side_effect=ValueError):
            with self.assertRaises(ValueError):self.bg.set_image(b'x')
        self.assertEqual([],list(self.bg.folder.iterdir()))
        self.assertEqual(self.old,self.desktop.path)

    def test_numeric_only(self):
        payload=dict(stars=[[0,None,1]],trails=[[10,20]],demo=10000,lens=13,quality=3,color=1,light=0.5)
        self.assertEqual(payload,json.loads(frame(json.dumps(payload))))
        for change in (dict(stars=[['secret',None,0]]),dict(trails=[['summary',20]]),dict(identity=['test']),
                       dict(light=float('nan')),dict(lens=48),dict(quality=-1),dict(stars=[[0,None,50000]])):
            with self.assertRaises(ValueError): frame(json.dumps(dict(payload,**change)))



class Cruise(unittest.TestCase):
    def setUp(self):
        self.host = Mock(closed=False)
        self.paper = Wallpaper(self.host)
        self.paper.window = Mock()
        self.paper.view = Mock()
        self.paper.playing = self.paper.ready = True
        self.sent = self.paper.view.evaluateJavaScript_completionHandler_
        self.scene = dict(stars=[[0,None,3]], trails=[], demo=10000, lens=13, quality=0, color=1, light=.3)
        self.settings = dict(mode=2, idle=0, captions=True, epoch=41)

    def configure(self, **kwargs):
        self.paper.command('sky:'+json.dumps(dict(self.scene, cruise=dict(self.settings, **kwargs))))

    def ask(self, **kwargs):
        self.paper.did_receive('line:'+json.dumps(dict(dict(epoch=41, index=0, ticket=1), **kwargs)))

    def reply(self, **kwargs):
        self.paper.command('caption:'+json.dumps(dict(dict(epoch=41, text='合成摘要', ticket=1), **kwargs)))

    def test_validate_cruise(self):
        for mode in (0, 1, 2):
            for idle in (0, 60, 180, 300, 600):
                sample = dict(self.scene, cruise=dict(self.settings, mode=mode, idle=idle))
                self.assertEqual(sample, json.loads(frame(json.dumps(sample))))
        for change in (dict(mode=3),dict(mode=True),dict(idle=-1),dict(idle=60.0),
                       dict(idle=120),dict(epoch=0),dict(epoch=1<<53),dict(epoch=False),
                       dict(captions=1),dict(token='blocked')):
            with self.assertRaises(ValueError):
                frame(json.dumps(dict(self.scene, cruise=dict(self.settings, **change))))

    def test_no_caption_without_active_authorization(self):
        for settings in (dict(mode=0), dict(mode=1), dict(captions=False)):
            self.configure(**settings)
            self.ask()
            self.reply()
        self.paper.command('sky:'+json.dumps(self.scene))
        self.ask()
        self.reply()
        self.scene.update(stars=None)
        self.configure()
        self.ask()
        self.reply()
        self.host.js.assert_not_called()
        self.assertEqual(self.sent.call_count, 5)
        self.assertTrue(all(c.args[0].startswith('window.paperFrame(') for c in self.sent.call_args_list))

    def test_reject_invalid_and_old_tickets(self):
        self.configure()
        self.sent.reset_mock()
        for change in (dict(epoch=42),dict(index=1),dict(index=-1),dict(index=True),
                       dict(ticket=True),dict(ticket=1<<53),dict(another='blocked')):
            self.ask(**change)
        for text in ('not JSON','[]','{}','[]'*2048,'['*1200):
            self.paper.did_receive('line:'+text)
            self.paper.command('caption:'+text)
        self.host.js.assert_not_called()
        self.reply()
        self.ask()
        self.ask(ticket=2)
        self.reply()
        for change in (dict(epoch=42),dict(text='🦦'*129),dict(text=None),dict(ticket=2.0),dict(proof='blocked')):
            self.reply(**dict(dict(ticket=2), **change))
        self.sent.assert_not_called()
        text='🦦'*118+'");\n\u2028\u2029'
        self.reply(ticket=2,text=text)
        self.reply(ticket=2,text=text)
        self.sent.assert_called_once()
        raw = self.sent.call_args.args[0]
        self.assertTrue(raw.startswith('window.paperCaption?.('))
        self.assertEqual(json.loads(raw[len('window.paperCaption?.('):-1])['text'], text)
        self.assertIsNone(self.paper.request_ticket)

    def test_change_or_stop_expires_caption(self):
        self.configure()
        self.ask()
        self.configure(epoch=42)
        self.sent.reset_mock()
        self.reply()
        self.sent.assert_not_called()
        self.ask(epoch=42)
        self.configure(epoch=42, captions=False)
        self.sent.reset_mock()
        self.reply(epoch=42)
        self.sent.assert_not_called()
        self.configure()
        self.ask()
        self.sent.reset_mock()
        self.paper.stop()
        self.reply()
        self.sent.assert_not_called()
        self.assertIsNone(self.paper.caption_epoch)

    @patch('wallpaper.idle_seconds', return_value=59)
    def test_idle_and_input_cancel_pending_text(self, idle):
        self.configure(idle=60)
        self.sent.assert_called_with('window.paperIdle?.(59)', None)
        self.ask()
        self.host.js.assert_not_called()
        idle.return_value = 60
        self.paper.check()
        self.ask()
        self.host.js.assert_called_once()
        idle.return_value = 0
        self.paper.check()
        self.sent.assert_called_with('window.paperIdle?.(0)', None)
        idle.return_value = 61
        self.sent.reset_mock()
        self.reply()
        self.sent.assert_not_called()
        self.ask(ticket=2)
        idle.return_value = 0
        self.reply(ticket=2)
        self.sent.assert_not_called()
        idle.return_value = -1
        self.paper.check()
        self.sent.assert_called_with('window.paperIdle?.(-1)', None)
        idle.reset_mock()
        self.configure(mode=0, idle=60, captions=False)
        self.paper.check()
        idle.assert_not_called()

    def test_independent_line_queues(self):
        # Drive the actual delegate on Linux with only the AppKit plumbing mocked out.
        class Object:
            def __init_subclass__(cls, protocols):
                pass

        objc = Mock(python_method=lambda f:f, typedSelector=lambda sig:lambda f:f,
                    autorelease_pool=nullcontext)
        spec = importlib.util.spec_from_file_location('sky', Path(__file__).with_name('sky.py'))
        sky = importlib.util.module_from_spec(spec)
        modules = {'objc':objc, 'AppKit':Mock(), 'Foundation':Mock(NSObject=Object),
                   'PyObjCTools.AppHelper':Mock(), 'WebKit':Mock(), 'truststore':Mock()}
        with patch.dict('sys.modules', modules):
            spec.loader.exec_module(sky)
        host=sky.StarSeaDelegate()
        host.wall=Mock()
        host.view=Mock()
        host.jobs=Mock()
        host.session=Mock()
        host.session.handle.side_effect=lambda req:dict(nonce=req['nonce'])
        with patch.object(sky, 'page', return_value='html'):
            host.open_scene()
        for nonce in (13, -63, -64):
            host.incoming(json.dumps(dict(action='line',id='d'*64,nonce=nonce)))
        for submitted in host.jobs.submit.call_args_list:
            target,req,epoch=submitted.args
            target(req,epoch)
        self.assertEqual([c.args[1]['nonce'] for c in sky.callAfter.call_args_list], [13, -64])

    def test_quartz_availability(self):
        q = Mock(kCGEventSourceStateCombinedSessionState=0, kCGAnyInputEventType=0xffffffff)
        with patch.dict('sys.modules', Quartz=q):
            fn = q.CGEventSourceSecondsSinceLastEventType
            fn.return_value = 180.7
            self.assertEqual(idle_seconds(), 180)
            fn.assert_called_once_with(0, 0xffffffff)
            for invalid in [float('inf'), float('nan'), -2, 1e40]:
                fn.return_value = invalid
                self.assertEqual(idle_seconds(), -1)
            fn.side_effect = RuntimeError
            self.assertEqual(idle_seconds(), -1)


if __name__=='__main__':unittest.main()
