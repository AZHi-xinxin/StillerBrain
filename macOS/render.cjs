const {chromium}=require(process.env.PLAY), fs=require('fs'), assert=require('node:assert/strict');
(async()=>{
const browser=await chromium.launch({headless:true,executablePath:process.env.BIN,args:['--use-angle=swiftshader','--enable-unsafe-swiftshader']});
try{
 let errors=[];
 async function create(file){
 const view=await browser.newPage({viewport:{width:1060,height:722}});
 view.setDefaultTimeout(120000);
 view.on('pageerror',e=>{errors.push(e.message);console.error(e.message)});
 view.on('console',m=>{if(m.type()==='error')console.error(m.text().slice(0,200))});
 await view.route('**/*',rt=>rt.abort());
 await view.evaluate(()=>{
  window.messages=[];window.webkit={messageHandlers:Object.fromEntries(['sky','paper','wall','photo','screen'].map(name=>[name,{postMessage(x){
    if(name==='photo')window.photoResult=x;
    else if(name==='paper'&&x.startsWith('jpeg:'))window.stillResult=x;
    else if(name==='paper'&&x.startsWith('sky:'))window.dynamic=JSON.parse(x.slice(4));
    else window.messages.push([name,name==='sky'?JSON.parse(x).action:x])
  }}]))};
 });
 await view.setContent(fs.readFileSync(file,'utf8'));
 return view;
 }
 let v=await create('home.html');
 await v.waitForFunction(()=>window.messages.some(x=>x[1]==='start'));
 console.log('boot OK');
 await v.evaluate(()=>desktopReceive({action:'start',state:'empty'}));
 await v.evaluate(()=>document.querySelector('#connection').click());
 assert.ok(await v.isVisible('#stDialog'));
 await v.evaluate(()=>document.querySelector('#startPair').click());
 assert.ok(await v.evaluate(()=>messages.some(x=>x[1]==='pair')));
 await v.evaluate(()=>{desktopReceive({action:'pair',code:'123456',qr:'data:image/png;base64,iVBORw0KGgo='});document.querySelector('#stClose').click()});
 await v.evaluate(()=>{
   const data={nodes:[{k:'emotion',t:10000000},{k:'learning',t:20000000}],links:[[0,1]],ids:['a'.repeat(64),'b'.repeat(64)],truncated:false};
   window.answer={action:'refresh',force:true,state:'active',snapshot:data,enabled:true,events:{identity:['星海验收专用'],identityMore:false,merges:[],transient:[{line:'secret',t:12345,expires:Date.now()+360000}]},eventState:'ready',updated:'12:00'};
   desktopReceive(answer);
   document.querySelector('#wpOpen').click();
 });
 console.log(await v.textContent('#dksource'));
 assert.ok((await v.textContent('#dksource')).includes('2'));
 await v.evaluate(()=>{
  const state={mode:'ready',ratio:16/9,active:false,playing:false,static:true,restore:false};
  wallState(state);document.querySelector('#wpLive').click();wallState({...state,active:true});
  document.querySelector('#wpClose').click();
  document.querySelector('[data-lens="13"]').click();
  document.querySelector('[data-quality="1"]').click();
 });
 await v.waitForFunction(()=>window.dynamic?.lens===13&&dynamic.quality===1);
 const d=await v.evaluate(()=>dynamic);assert.equal(d.stars.length,2);assert.equal(d.trails.length,1);
 assert.ok(!JSON.stringify(d).includes('secret'));fs.writeFileSync('frame.json',JSON.stringify(d));
 await v.evaluate(()=>{
   Object.defineProperty(document,'hidden',{value:true,configurable:true});
   document.dispatchEvent(new Event('visibilitychange'));
   desktopRefresh(true);
 });
 assert.ok(await v.evaluate(()=>messages.some(x=>x[1]==='refresh')));
 assert.equal((await v.evaluate(()=>dynamic)).trails.length,1);
 await v.evaluate(()=>{
   delete document.hidden;document.dispatchEvent(new Event('visibilitychange'));
   desktopReceive(answer);document.querySelector('#wpOpen').click();
   wallState({mode:'ready',ratio:16/9,active:true,playing:true,static:true,restore:false});
   document.querySelector('#wpStill').click();
 });
 await v.waitForFunction(()=>window.stillResult?.startsWith('jpeg:'));
 fs.writeFileSync('test.jpg',Buffer.from(await v.evaluate(()=>stillResult.slice(5)),'base64'));
 console.log('wall snapshot OK');
 await v.evaluate(()=>{document.querySelector('#wpLive').click();document.querySelector('#wpClose').click();document.querySelector('#dkexplore').click();});
 await v.waitForFunction(()=>document.querySelector('#desk').hidden);
 await v.keyboard.press('p');
 await v.waitForFunction(()=>window.photoResult?.[1]?.startsWith('data:image/png;base64,'));
 fs.writeFileSync('test.png',Buffer.from(await v.evaluate(()=>photoResult[1].split(',')[1]),'base64'));
 await v.evaluate(()=>document.querySelector('#full').click());
 assert.ok(await v.evaluate(()=>messages.some(x=>x[1]==='toggle')));
 console.log('home interactions',await v.evaluate(()=>messages));
 await v.close();
 const w=await create('wall.html');
 await w.waitForFunction(()=>messages.some(x=>x[1]==='ready'));
 await w.evaluate(data=>paperFrame(data),d);
 await w.waitForFunction(()=>messages.some(x=>x[1]==='shown'));
 assert.deepEqual(await w.evaluate(()=>messages),[['wall','ready'],['wall','shown']]);
 console.log('wallpaper render OK');
 assert.deepEqual(errors,[]);
}finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
