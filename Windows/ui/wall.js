const pv=$('#wpPanel'),pvOpen=$('#wpOpen'),pvLive=$('#wpLive'),pvNote=$('#wpStatus');
let wallState=null,wallSent='',scheduledSky=false;
const wallSend=command=>window.webkit.messageHandlers.paper.postMessage(command);
function updatePaper(){
 if(!wallState?.active||scheduledSky)return;
 scheduledSky=true;
 queueMicrotask(()=>{
   scheduledSky=false;
   if(!wallState?.active)return;
   const stars=atlas?.map(s=>[s.type,s.t,s.slot??s.i])??null;
   const trails=atlas?.extras?.transient?.map(x=>[x.t,x.expires])||[];
   const next=JSON.stringify({stars,trails,demo:demoCount,lens:deskLens,quality,color:colorMix,light:shine});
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
 pvOpen.onclick=()=>{
   if(!window.webkit?.messageHandlers?.paper)return label('请从「星海桌面」打开壁纸设置');
   $('#wpView').textContent=placeName(deskLens)+'　·　'+$('.dkgrades [aria-pressed=true]').textContent+'画质　·　'+$('#dksource').textContent;
   pvNote.textContent='正在检查桌面环境…';
   pvLive.disabled=$('#wpStill').disabled=true;
   pv.showModal();wallSend('state')
 };
 $('#wpClose').onclick=()=>pv.close();
 window.addEventListener('keydown',e=>{
   if(!pv.open)return;
   e.stopImmediatePropagation();
   if(e.key==='Escape'){e.preventDefault();pv.close()}
 },true);
 window.wallState=s=>{
   wallState=s;
   const mode=s.active?'stop':s.mode;
   const hint={
     ready:'星海会在主屏图标下播放。最小化后继续同步，退出应用时停止。静态壁纸可在 Windows 使用单张图片背景时设置。',
     stop:s.playing?'桌面图标可正常使用。取景和画质会同步到壁纸，点星请进入漫游。':'正在点亮桌面上的星海…',
     unavailable:'当前桌面不支持动态模式，可以选择静态壁纸。'
   };
   pvOpen.setAttribute('aria-pressed',String(s.active));
   pvOpen.textContent=s.active?'管理动态壁纸':'设置桌面壁纸';
   pvLive.textContent=s.active?'停止动态壁纸':'设为动态壁纸';
   pvLive.disabled=!['ready','stop'].includes(mode);
   $('#wpDesc').textContent=hint[mode];
   $('#wpStill').disabled=!s.static;
   $('#wpRestore').hidden=!s.restore;
   pvNote.textContent=s.note||'';
   if(!s.active)wallSent='';
   updatePaper()
 };
 pvLive.onclick=()=>{
   pvLive.disabled=true;
   wallSend(wallState.active?'stop':'start')
 };
 $('#wpStill').onclick=paperStill;
 $('#wpRestore').onclick=()=>wallSend('restore');
}
