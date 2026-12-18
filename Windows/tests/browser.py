"""Exercise the composed pages with a local WebView2 message double. No network."""
import base64,io,json,sys,time
from pathlib import Path
from playwright.sync_api import sync_playwright
from PIL import Image
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import compose
setup="""
window.chrome=window.chrome||{};
window.sent=[];
window.chrome.webview={
 addEventListener:(name,f)=>{if(name==='message')window.toPage=(data)=>f({data})},
 postMessage:(data)=>{sent.push(data)}
};
"""
def until(page,condition,arg=None,timeout=30):
 # Poll from Playwright without evaluating strings inside the restricted page.
 deadline=time.monotonic()+timeout
 while not page.evaluate(condition,arg):
  if errors or time.monotonic()>deadline:
   raise AssertionError((condition,errors))
  page.wait_for_timeout(50)
def render(c,layer=False):
 p=c.new_page()
 p.on('pageerror',lambda e:errors.append(str(e)))
 p.add_init_script(setup)
 url='https://atlas.orbis.invalid/'+('wall.html' if layer else 'sky.html')
 content=compose.page(layer).encode()
 p.route('**/*',lambda req:req.fulfill(status=200,content_type='text/html; charset=utf-8',body=content) if req.request.url==url else req.abort())
 p.goto(url,wait_until='domcontentloaded')
 until(p,'()=>sent.length>0',timeout=65)
 return p
def send(page,key,data):
 page.evaluate("data=>window.toPage(data)",key+':'+json.dumps(data,ensure_ascii=False,separators=(',',':')))
def take(page,key):
 until(page,"k=>sent.some(t=>t.startsWith(k))",key)
 return page.evaluate("k=>sent.splice(sent.findIndex(t=>t.startsWith(k)),1)[0].slice(k.length)",key)
def image(raw,fmt):
 b=base64.b64decode(raw,validate=True)
 im=Image.open(io.BytesIO(b))
 assert im.format==fmt
 im.load()
 assert max(im.size)>=1920 and max(im.convert('L').getextrema())>50
 print(fmt,im.size,len(b))
def data(n):
 return dict(action='refresh',state='active',host='example.org',updated='20:11:09',enabled=True,
     snapshot=dict(nodes=[dict(k='emotion',t=1720000000000+i*60000) for i in range(n)],
     ids=['private-id-%d'%i for i in range(n)],truncated=False,links=[]))
def status(active,playing=False):
 send(p,'wall',dict(active=active,mode='ready',playing=playing,ratio=16/9,static=not active,restore=not active))
def shot(name):
 if len(sys.argv)>1:p.screenshot(path=str(Path(sys.argv[1])/(name+'.png')))
def click(sel):
 p.locator(sel).click(timeout=25000)
errors=[]
with sync_playwright() as player:
 browser=player.chromium.launch(headless=True,args=['--enable-unsafe-swiftshader','--use-angle=swiftshader'])
 c=browser.new_context(viewport={'width':1240,'height':780},device_scale_factor=1)
 p=render(c)
 assert json.loads(take(p,'st:'))['action']=='start'
 send(p,'reply',dict(state='empty',action='start'))
 until(p,"()=>document.querySelector('#connection').textContent.includes('绑定 ST')")
 shot('home')
 click('#connection');click('#startPair')
 assert json.loads(take(p,'st:'))['action']=='pair'
 send(p,'reply',dict(action='pair',state='empty',qr='data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=',code='310724'))
 assert p.locator('#pairBlock').is_visible()
 click('#abortST'); take(p,'st:')
 p.fill('#addressEntry','https://example.org/v1')
 p.fill('#keyEntry','synthetic-临时')
 click('#applyST')
 r=json.loads(take(p,'st:')); assert r['action']=='bind' and r['key']=='synthetic-临时'
 send(p,'reply',dict(data(3),action='bind'))
 until(p,"()=>document.querySelector('#dksource').textContent.includes('ST 星图')")
 assert p.locator('#keyEntry').input_value()==''
 click('#wpOpen');take(p,'paper:state');status(False);shot('setting')
 click('#wpLive');take(p,'paper:start');status(True)
 frame=json.loads(take(p,'paper:sky:'));assert len(frame['stars'])==3 and 'private-id' not in str(frame)
 wall=render(c,True)
 assert take(wall,'wall:')=='ready'
 send(wall,'frame',frame);status(True,True)
 send(p,'reply',data(5))
 frame=json.loads(take(p,'paper:sky:'));assert len(frame['stars'])==5
 send(wall,'frame',frame)
 assert wall.evaluate('sent.length')==0
 click('#wpLive');take(p,'paper:stop');status(False)
 click('#wpStill');image(take(p,'paper:jpeg:'),'JPEG')
 click('#wpRestore');take(p,'paper:restore')
 click('#wpClose');click('#dkexplore');click('#shot');image(take(p,'png:'),'PNG')
 click('#deskOpen');click('#connection');click('#unbindST');click('#applyST')
 assert json.loads(take(p,'st:'))['action']=='revoke'
 send(p,'reply',dict(action='revoke',state='empty'))
 assert '绑定 ST' in p.locator('#connection').text_content()
 print('errors',errors); assert not errors
 browser.close()
