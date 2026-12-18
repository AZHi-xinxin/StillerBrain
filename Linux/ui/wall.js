const pv=$('#wpPanel'),pvOpen=$('#wpOpen'),pvLive=$('#wpLive'),pvNote=$('#wpStatus');
const wpWords=$('#wpWords'),wpDelay=$('#wpDelay');
let wallState=null,wallSent='',scheduledSky=false;
let wallEpoch=1,wallNonce=0,wallPending=null,wallSource=null,wallKey='';
const wallSend=command=>window.webkit.messageHandlers.paper.postMessage(command);
function mayReadPaper(){
 return live&&allowLine&&online.state==='active'&&!online.error&&online.enabled===true&&!!atlas?.length
}
function selectedCourse(){
 return Number($('#wpModes input[type=radio]:checked').value)
}
function optionsForPaper(){
 const mode=selectedCourse();
 return {mode,idle:mode?Number(wpDelay.value):0,captions:mode===2&&wpWords.checked&&mayReadPaper(),epoch:wallEpoch}
}
function syncCourse(){
 const type=selectedCourse(),enabled=mayReadPaper();
 if(!enabled||type!==2)wpWords.checked=false;
 wpWords.disabled=!enabled;
 $('#wpWhen').hidden=!type;
 $('#wpIdleTip').hidden=!Number(wpDelay.value);
 $('#wpTextBox').hidden=type!==2;
 $('#wpExplain').textContent=[
  '保持选定的取景，让星系缓缓转动。',
  '从远景飞近亮星，穿过银心与星云，再回到远景。',
  atlas&&!amount?'星图还是空的，等第一颗记忆星出现后再出发。':
  atlas?'随机飞近不同的记忆星，停留片刻，再去下一站。':'先用示例星球体验航线。绑定 ST 后可巡游自己的记忆星。'
 ][type];
 $('#wpPrivacy').textContent=enabled?'共享屏幕时他人也能看见。停止壁纸后自动关闭。':
   !live?'绑定 ST 并开启「一句话」后可用。':
   !allowLine?'在星图连接设置中选择「开启一句话」后可用。':'等待同步可用的记忆星。';
 const cfg=optionsForPaper();
 const key=[cfg.mode,cfg.idle,cfg.captions,live,deskLens,!!wallState?.active].join('/');
 if(key!==wallKey||wallSource!==atlas){
   wallKey=key;wallSource=atlas;wallPending=null;wallEpoch=wallEpoch%2147483646+1;
   if(wall&&!isPaper)configurePreview()
 }
}
function configurePreview(){
 cruise.configure(optionsForPaper(),q=>paperQuery(q,true),true)
}
function paperQuery(q,preview){
 const cfg=optionsForPaper();
 if(!cfg.captions||!q||q.epoch!==wallEpoch||!Number.isSafeInteger(q.ticket)||q.ticket<=0||
    !Number.isInteger(q.index)||q.index<0||q.index>=amount||waiting||
    (preview?!wall:!wallState?.active))return;
 const star=atlas?.[q.index];
 if(!star?.uid)return;
 wallNonce=wallNonce%2147483646+1;
 wallPending={ticket:q.ticket,epoch:wallEpoch,star,preview,nonce:-wallNonce};
 nativePost({action:'line',id:star.uid,nonce:-wallNonce})
}
function replyToPaper(msg){
 const p=wallPending;
 if(!p||msg.nonce!==p.nonce)return;
 wallPending=null;
 if(!optionsForPaper().captions||p.epoch!==wallEpoch||p.star!==atlas?.[p.star.i]||
    msg.error||typeof msg.line!=='string'||!msg.line.trim())return;
 const packet={epoch:p.epoch,ticket:p.ticket,text:Array.from(msg.line.trim()).slice(0,128).join('')};
 if(p.preview){if(wall)cruise.show(packet)}
 else if(wallState?.active)wallSend('caption:'+JSON.stringify(packet))
}
function updatePaper(){
 if(scheduledSky)return;
 scheduledSky=true;
 queueMicrotask(()=>{
   scheduledSky=false;
   syncCourse();
   if(!wallState?.active)return;
   const stars=atlas?.map(s=>[s.type,s.t,s.slot??s.i])??null;
   const trails=atlas?.extras?.transient?.map(x=>[x.t,x.expires])||[];
   const cfg=optionsForPaper();
   const next=JSON.stringify({stars,trails,demo:demoCount,lens:deskLens,quality,color:colorMix,light:shine,cruise:cfg.mode?cfg:undefined});
   if(next!==wallSent){wallSent=next;wallSend('sky:'+next)}
 })
}
function paperStill(){
 if(!started||gl.isContextLost()){pvNote.textContent='请等星图载入后再试。';return}
 const last=cam,pw=w,ph=h;
 try{
   const a=wallState.ratio,len=min(3840,maxTex);
   const W=round(len*min(1,a)),H=round(len*min(1,1/a));
   cam=targetView(deskLens,W,H);size(W,H);draw(1.6);
   const frame=cv.toDataURL('image/jpeg',.96);
   if(!frame.startsWith('data:image/jpeg;base64,'))throw Error();
   pvNote.textContent='正在设置桌面背景…';
   wallSend('jpeg:'+frame.split(',')[1])
 }catch{pvNote.textContent='取景失败，请重新选择星海视角。'}
 finally{cam=last;size(pw,ph);draw(1.2);invalidate()}
}
function setupPaper(){
 window.paperRequest=q=>paperQuery(q,false);
 $('#wpModes').addEventListener('change',()=>{syncCourse();updatePaper()});
 $('#wpTry').onclick=()=>{pv.close();stage('wall')};
 syncCourse();
 pvOpen.onclick=()=>{
   if(!window.webkit?.messageHandlers?.paper)return label('请从「星海桌面」打开壁纸设置');
   $('#wpView').textContent=placeName(deskLens)+'　·　'+$('.dkgrades [aria-pressed=true]').textContent+'画质　·　'+$('#dksource').textContent;
   pvNote.textContent='正在检查桌面环境…';
   pvLive.disabled=$('#wpStill').disabled=true;
   syncCourse();pv.showModal();wallSend('state')
 };
 $('#wpClose').onclick=()=>pv.close();
 window.addEventListener('keydown',e=>{
   if(!pv.open)return;
   e.stopImmediatePropagation();
   if(e.key==='Escape'){e.preventDefault();pv.close()}
 },true);
 window.wallState=s=>{
   if(wallState?.active&&!s.active){wpWords.checked=false;wallPending=null}
   wallState=s;
   const mode=s.active?'stop':s.mode;
   const hint={
     install:'动态壁纸需要星海的 GNOME 50 组件。安装到当前用户后，请注销并重新登录电脑，再回到这里开启。',
     login:'组件已安装。请在方便时注销并重新登录电脑，再打开星海桌面。',
     enable:'开启时将启用星海的 GNOME 组件，在主屏图标下播放。最小化后继续同步，关闭应用时停止。',
     ready:'星海将在主屏图标下播放。最小化后继续同步，关闭应用时停止。',
     stop:s.playing?'桌面图标可正常使用。切换取景和画质会同步到壁纸，点星请进入漫游。':'正在点亮桌面上的星海…',
     unavailable:'动态模式适用于带 XWayland 的 GNOME 50 桌面。',
     disabled:'请在系统「扩展」中启用星海壁纸后重新打开此页。',
     different:'本机组件版本不同，请核对星海桌面与组件版本。'
   };
   pvOpen.setAttribute('aria-pressed',String(s.active));
   pvOpen.textContent=s.active?'管理动态壁纸':'设置桌面壁纸';
   pvLive.textContent=({install:'安装动态壁纸组件',login:'等待重新登录',stop:'停止动态壁纸'})[mode]||'设为动态壁纸';
   pvLive.disabled=!['enable','ready','install','stop'].includes(mode);
   $('#wpDesc').textContent=hint[mode];
   $('#wpStill').disabled=!s.static;
   $('#wpRestore').hidden=!s.restore;
   pvNote.textContent=s.note||'';
   if(!s.active)wallSent='';
   updatePaper()
 };
 pvLive.onclick=()=>{
   pvLive.disabled=true;
   if(wallState?.active){wpWords.checked=false;wallPending=null}
   wallSend(wallState.active?'stop':wallState.mode==='install'?'install':'start')
 };
 $('#wpStill').onclick=paperStill;
 $('#wpRestore').onclick=()=>wallSend('restore');
}
