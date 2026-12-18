"""One serialized desktop device, shared by the panorama and its preview."""
import re
import secrets
from datetime import datetime
from time import monotonic
from urllib.parse import urlsplit

import atlas_client as api
from vault import Vault, VaultError
from pairing import Pairing, PairError


class Session:
    def __init__(self, store=None, client=api):
        self.store = store if store is not None else Vault()
        self.client = client
        self.ids = set()
        self.no_events_until = 0
        self.device = None
        self.last = None
        self.pair = self.candidate = None

    def _status(self):
        item = self.device or {}
        return dict(state=item.get('state', 'empty'), host=urlsplit(item.get('base', '')).netloc,
                    enabled=bool(item.get('proof') and item.get('state') == 'active'), updated=self.last)

    def _save(self, item):
        if item is None:
            self.store.clear()
            self.ids.clear()
            self.no_events_until = 0
            self.last = None
        else:
            self.store.save(item)
        self.device = item

    def _snapshot(self, force):
        dev = self.device
        snapshot = self.client.fetch(dev)
        self.ids = set(snapshot["ids"])
        self.last = datetime.now().strftime('%H:%M:%S')
        event_state, events = 'off', None
        if dev.get('proof'):
            if monotonic() < self.no_events_until and not force:
                event_state = 'legacy'
            else:
                try:
                    events = self.client.orbit(dev, dev['proof'], snapshot['ids'])
                    if events is None:
                        self.no_events_until = monotonic() + 45
                        event_state = 'legacy'
                    else:
                        self.no_events_until = 0
                        event_state = 'ready'
                except api.AtlasError as exc:
                    event_state = 'legacy' if exc.status in (404, 405) else 'delayed'
                    if event_state == 'legacy':
                        self.no_events_until = monotonic()+45
        return dict(snapshot=snapshot, force=force, events=events, eventState=event_state)

    def _change(self, request):
        act = request['action']
        dev = self.device
        state = dev['state'] if dev else 'empty'
        if act == 'confirmPair':
            if self.device or self.candidate is None or not self.pair:
                return dict(error='请重新扫码。')
            if self.pair.expired:
                self.pair = self.candidate = None
                return dict(error='配对码已过期，请重新扫码。')
            self._save(self.candidate)
            self.pair = self.candidate = None
            return self._snapshot(True)
        if act == 'bind':
            self.pair = self.candidate = None
            if state not in ('empty', 'pending'):
                return dict(error='请先解除当前设备绑定。')
            key = request.get('key', '').strip()
            address = request.get('address', '').strip()
            if (not re.fullmatch(r'[!-~]{32,4089}', key) or ',' in key or
                    key in address or key.startswith('orb_atlas_')):
                return dict(error='请填写 ST 模型网关的单个 Key。')
            if dev and address and api.normalize(address) != dev['base']:
                return dict(error='请继续登记上次的网关，或移除本机记录后换用新地址。')
            if dev is None:
                dev = dict(self.client.new_device(address), state='pending')
                self._save(dev)
            self.client.register(dev, key)
            dev = dict(dev, state='active')
            self._save(dev)
            warning = None
            if request.get('enabled') is True:
                try:
                    self._save(dict(dev, proof=self.client.authorize_summary(dev, key)))
                except (api.AtlasError, VaultError) as exc:
                    warning = '星图已连接，一句话授权待确认。'+str(exc)
            result = self._snapshot(True)
            if warning:
                result['notice'] = warning
            return result
        if act == 'forget' and state in ('pending','revoking','active'):
            self._save(None)
            return dict(reset=True)
        if act == 'revoke' and dev:
            if state != 'revoking':
                dev = dict(dev, state='revoking', revokeId=secrets.token_hex(16))
                dev.pop('proof', None)
                self._save(dev)
            self.client.revoke(dev, dev['revokeId'])
            self._save(None)
            return dict(reset=True)
        if state != 'active':
            return {}
        if act == 'summary':
            if request.get('enabled') is True:
                proof = self.client.authorize_summary(dev, request.get('key', '').strip())
                self._save(dict(dev, proof=proof))
                self.no_events_until = 0
            else:
                self._save({k:v for k,v in dev.items() if k!='proof'})
                return dict(events=None,eventState='off')
        if act in ('start','refresh','summary'):
            return self._snapshot(request.get('force') is True)
        return {}

    def handle(self, request):
        act = request['action']
        if act in ('pair','receipt','cancelPair'):
            if act == 'cancelPair':
                self.pair = self.candidate = None
                return None
            try:
                if self.device or self.store.load():
                    raise PairError('请先核对当前设备绑定。')
                self.candidate = None
                if act == 'pair':
                    self.pair = Pairing()
                    return dict(action=act,qr=self.pair.qr,code=self.pair.code)
                if not self.pair:
                    raise PairError('请刷新二维码。')
                self.candidate = self.pair.open(request['receipt'])
                return dict(action=act,confirmCode=self.pair.confirm_code,
                            candidateHost=self.candidate['base'])
            except (VaultError,PairError) as exc:
                return dict(action=act,error=str(exc))
        if act == 'line':
            result = dict(action=act, nonce=request.get('nonce'), line=None)
            if self.device and self.device.get('proof') and request.get('id') in self.ids:
                try:
                    result['line'] = self.client.summary(self.device, self.device['proof'], request['id'])
                except api.AtlasError as exc:
                    result['error'] = str(exc)
            return result
        try:
            if act=='start' or self.device is None:
                self.device=self.store.load()
            result = self._change(request)
        except (api.AtlasError, VaultError) as exc:
            result = dict(error=str(exc))
            if isinstance(exc, VaultError) and self.device is None:
                return dict(action=act,state='locked',error=str(exc))
            if isinstance(exc, api.AtlasError) and exc.status in (401,403) and act=='refresh':
                result.update(reset=True)
                self.ids.clear()
        return dict(action=act,**self._status(),**result)
