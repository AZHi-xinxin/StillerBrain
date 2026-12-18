// The wallpaper has no device or connection channel.
(()=>{
 const bus=window.chrome.webview;
 const paper=document.documentElement.dataset.wall==='1';
 const channel=key=>({postMessage:text=>bus.postMessage(key+':'+text)});
 const handlers=paper?{wall:channel('wall')}:{sky:channel('st'),paper:channel('paper'),photo:channel('png')};
 Object.defineProperty(window,'webkit',{value:{messageHandlers:handlers}});
 bus.addEventListener('message',event=>{
  const wire=event.data;
  if(typeof wire!=='string')return;
  const at=wire.indexOf(':');
  const verb=wire.slice(0,at),body=wire.slice(at+1);
  if(paper){
   if(verb==='frame')window.paperFrame?.(JSON.parse(body));
   else if(verb==='idle')window.paperIdle?.(Number(body));
   else if(verb==='caption')window.paperCaption?.(JSON.parse(body));
  }else if(verb==='request')window.paperRequest?.(JSON.parse(body));
  else if(verb==='reply')window.desktopReceive?.(JSON.parse(body));
  else if(verb==='wall')window.wallState?.(JSON.parse(body));
  else if(verb==='refresh')window.desktopRefresh?.();
 });
})();
