// Use the regular 3D camera and the current catalogue. The desktop never
// receives ST identifiers. One numeric ticket refers to one arrival only.
const cruise=(()=>{
 let policy=0,delay=0,caption=false,epoch=0,playing=false,heartbeat=0;
 let route=0,previous=-1,position=0,starCount=0,cycle=[],landing=false;
 let nextAt=0,deadline=0,ticket=0,waitingFor=null,send=null,pausedAt=0;
 const band=document.createElement('div');
 band.id='paperLine';band.hidden=true;
 Object.assign(band.style,{
  position:'fixed',zIndex:'11',bottom:'12%',left:'50%',transform:'translateX(-50%)',
  width:'max-content',maxWidth:'min(72vw,34em)',pointerEvents:'none',textAlign:'center',
  overflowWrap:'anywhere',font:'400 clamp(15px,1.35vw,25px)/1.85 var(--serif)',
  letterSpacing:'.08em',color:'#fff2d6',textShadow:'0 1px 6px #000,0 0 16px #000',
  background:'radial-gradient(ellipse, #040812ab, transparent 72%)',padding:'15px 34px'
 });
 document.body.appendChild(band);
 function erase(){
  waitingFor=null;deadline=0;
  band.hidden=true;band.textContent=''
 }
 function clear(){
  clearTimeout(heartbeat);heartbeat=0;
  erase();policy=delay=0;playing=caption=landing=false;pausedAt=0;send=null
 }
 function play(on){
  if(playing===on)return;
  playing=on;landing=false;erase();route=0;nextAt=performance.now()+1500;
  if(!on && wall && (flight||current>=0||mode!==deskLens))startTrip(deskLens,true);
  invalidate()
 }
 function idleUpdate(seconds){
  if(!isPaper||!delay||!policy)return;
  clearTimeout(heartbeat);
  play(Number.isFinite(seconds)&&seconds>=delay);
  if(playing)heartbeat=setTimeout(()=>play(false),3600)
 }
 function configure(cfg,request,reset=false){
  const next=cfg?.mode||0,after=isPaper?(cfg?.idle||0):0;
  const changed=policy!==next||delay!==after||epoch!==cfg?.epoch;
  if(!reset&&!changed)return;
  if(reset){previous=-1;position=starCount=0;cycle=[]}
  const wasPlaying=playing;
  clear();
  policy=next;delay=after;caption=next===2&&!!cfg?.captions;epoch=cfg?.epoch||0;send=request;
  if(wasPlaying&&!reset&&wall&&(flight||current>=0||mode!==deskLens))startTrip(deskLens,true);
  if(policy&&!delay)play(true)
 }
 function show(data){
  if(!waitingFor||data?.epoch!==epoch||data.ticket!==waitingFor.ticket||
     !playing||!caption||!wall||flight||still||current!==waitingFor.index||
     performance.now()>=deadline||typeof data.text!=='string')return;
  waitingFor=null;
  const text=Array.from(data.text.trim()).slice(0,128).join('');
  if(!text)return;
  band.textContent=text;band.hidden=false;
  if(!reduced&&band.animate)band.animate([{opacity:0},{opacity:1}],{duration:700})
 }
 function randomStar(){
  // Shuffle without replacement. Rebuild on catalogue changes.
  if(amount!==starCount||position>=cycle.length){
   starCount=amount;position=0;
   cycle=Array.from({length:amount},(_,i)=>i);
   for(let n=cycle.length-1;n>0;n--){
    const j=Math.floor(Math.random()*(n+1));
    [cycle[n],cycle[j]]=[cycle[j],cycle[n]]
   }
   if(amount>1&&previous===cycle[0])[cycle[0],cycle[1]]=[cycle[1],cycle[0]]
  }
  previous=cycle[position++];
  return visitId(previous)
 }
 function destination(){
  if(policy===2){
   if(!amount)return deskLens;
   if(current>=0&&(amount===1||position%3===0))return deskLens;
   return randomStar()
  }
  // A loop of close encounters, a galactic core crossing and a wide vista.
  for(let n=0;n<path.length;n++){
   const target=path[(1+route++)%path.length];
   if(target!==mode&&recordAt(target)<amount)return target
  }
  return deskLens
 }
 function tick(dt,now){
  if(!playing)return false;
  if(deadline&&now>=deadline)erase();
  if(landing){
   landing=false;
   nextAt=now+(current<0?5700:policy===2?11200:7400);
   if(caption&&current>=0&&send&&atlas?.[current]){
    ticket=ticket%2147483646+1;
    waitingFor={epoch,index:current,ticket};deadline=nextAt-600;
    send(waitingFor)
   }
  }
  if(now>=nextAt){
   erase();
   const id=destination();
   if(id!==mode||current>=0){
    startTrip(id,true);landing=!!flight
   }else nextAt=now+4000
  }else cam.a+=dt*(current<0?.017:.023);
  return true
 }
 function pause(on){
  const now=performance.now();
  if(on){pausedAt=now;erase()}
  else if(pausedAt){
   if(flight)flight.start+=now-pausedAt;
   nextAt+=now-pausedAt;pausedAt=0
  }
 }
 function manualView(){
  if(!wall||isPaper||!playing)return;
  erase();landing=false;nextAt=performance.now()+18500
 }
 window.paperIdle=idleUpdate;
 window.paperCaption=show;
 return {configure,tick,clear,pause,manualView,show}
})();
