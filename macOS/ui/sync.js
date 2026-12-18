// Desktop host adapter. The wire catalogue uses ST order, the library uses
// chronological order, and the renderer uses persistent spatial slots.
function desktopPlace(data, previous) {
 const byId=new Map(),used=new Set();
 for(const star of data) {
   byId.set(star.uid,star.i);
   const old=previous.get(star.uid);
   if(!old)continue;
   star.slot=old.slot;used.add(star.slot);
   // Undated stars otherwise change surface every time their rank changes.
   if(old.type===star.type&&old.t===star.t) {
     for(const key of ['s','phase','angle','tint'])star[key]=old[key];
   }
 }
 let next=0;
 for(const star of data) {
   if(star.slot!=null)continue;
   while(used.has(next))next++;
   star.slot=next++;
 }
 return byId
}

function desktopUpload() {
 // Feed the existing upload path one position per chronological index.
 // This keeps WebGL, hit testing, links and targetView on the same floats.
 const base=companionLayer;
 applied='';
 if(atlas.every(s=>s.i===s.slot)){syncLight();return}
 const positions=base.home.slice();
 for(const s of atlas) {
   const source=s.type===3?base.satellite:base.home;
   for(let a=0;a<3;a++)positions[s.i*3+a]=source[s.slot*3+a];
 }
 companionLayer={...base,home:positions,satellite:positions};
 try{syncLight()}finally{companionLayer=base}
}

function desktopRemap(old,byId) {
 const translate=i=>i<0?-1:byId.get(old[i]?.uid)??-1;
 const selected=current,target=recordAt(mode);
 current=translate(current);
 looseStar=translate(looseStar);
 if(homeFrame)homeFrame.star=translate(homeFrame.star);
 if(target>=0) {
   const i=translate(target);
   mode=i<0?0:visitId(i);
 }
 if(flight) {
   const lost=flight.steps.some(step=>step.star>=0&&translate(step.star)<0);
   if(lost) {
     clearTrack();flight=null;guide.inert=false;
     document.body.classList.remove('seeking');
     mode=current>=0?visitId(current):0;freeLook=true;
   }else{
     for(const step of flight.steps)step.star=translate(step.star);
     flight.id=mode;
     if(!track)$('#destination').textContent=placeName(mode);
   }
 }
 if(selected>=0&&current<0) {
   starStart=null;cam.resolve=0;freeLook=true;
 }
}

function desktopSource(data) {
 // The desktop panel uses an off-centre composition. An initial connection
 // or disconnect should not move the galaxy underneath the settings.
 const heart=data&&mode===12&&!inDesk&&!wall&&!roaming&&!touring;
 const approach=heart&&flight;
 const keep=(inDesk||wall||heart)&&!flight&&current<0&&!roaming;
 const pose=cam,lens=mode;
 showMap(data);
 if(approach){
   cam=pose;
   // Preserve an in-progress approach, including the elapsed animation time.
   // A former demo target has no identity in the connected star catalogue.
   if(approach.steps.some(step=>step.star>=0)){startTrip(12);return}
   mode=12;flight=approach;
   document.body.classList.add('seeking');guide.inert=true;
   $('#destination').textContent=placeName(12);viewKey='';invalidate();
   return
 }
 if(keep){cam=pose;mode=lens;viewKey='';showPanel();invalidate()}
}

function desktopMap(input,force=false) {
 if(manualSource&&!force)return true;
 if(!started||!input||!Array.isArray(input.nodes)||!Array.isArray(input.ids)||
    input.ids.length!==input.nodes.length||input.ids.length>LIMIT||
    !input.ids.every(id=>typeof id==='string'&&id.length>0)||
    new Set(input.ids).size!==input.ids.length||typeof input.truncated!=='boolean')return false;
 let signature,data;
 try{
   const {nodes,links,ids,truncated}=input;
   signature=JSON.stringify([nodes,links,ids,truncated]);
   if(live&&liveSignature===signature)return true;
   data=readMap({nodes,links});
   for(const s of data)s.uid=ids[s.ix];
 }catch{return false}
 const old=live?atlas:null;
 const byId=desktopPlace(data,new Map(old?.map(s=>[s.uid,s])));
 live=true;manualSource=false;partial=input.truncated;liveSignature=signature;
 if(!old){desktopSource(data);return true}

 // Update the active flight, detached target and search grid by identity.
 // A removed target cannot be reassigned to its neighbour at the old rank.
 clearFocus();leaveOrbit();resetLine();
 atlas=data;amount=data.length;
 desktopUpload();
 desktopRemap(old,byId);
 reflectAmount();
 const before=pageNo;
 clearTimeout(filterTimer);
 if(finder.value.trim()){queryLibrary();pageNo=before}else matches=null;
 showRows();
 if(!flight){showPanel();if(mode===-2&&!touring&&!inDesk&&index.hidden)satelliteNotes()}
 else panel.hidden=true;
 invalidate();
 return true
}

// The regular browser has no Android prompt bridge. Reuse the same transient
// line slot and cancel pending responses on every navigation with resetLine.
loadLine=function(){
 if(wall||!live||!allowLine||!started||flight||current<0||panel.hidden)return;
 const m=atlas?.[current];
 if(!m?.uid)return;
 const nonce=++lineNonce;
 pendingLine={m,nonce};
 nativePost({action:'line',id:m.uid,nonce})
};

function desktopLineState(enabled) {
 const on=enabled===true;
 if(on===allowLine)return;
 allowLine=on;
 if(!live)return;
 resetLine();
 if(on)loadLine();else desktopOrbit(null)
}

function desktopLine(nonce,line) {
 if(!pendingLine||nonce!==pendingLine.nonce||!allowLine||!live||flight||
    panel.hidden||current<0||atlas?.[current]!==pendingLine.m)return false;
 resetLine();
 if(typeof line!=='string'||!line.trim())return false;
 const el=$('#line');el.textContent=line;el.hidden=false;
 return true
}

function desktopOrbit(input) {
 if(!live||!atlas||(input!=null&&!allowLine))return false;
 let extras;
 try{
   const source=input??{};
   if(typeof source!=='object'||Array.isArray(source)||'nodes' in source||'links' in source)return false;
   extras=readOrbitExtras({...source,nodes:atlas});
   if(extras.merges.length){
     const order=new Uint32Array(atlas.length);
     for(const s of atlas)order[s.ix]=s.i;
     for(const event of extras.merges)event.into=order[event.into];
   }
 }catch{return false}
 if(JSON.stringify(extras)===JSON.stringify(atlas.extras))return true;
 const showing=!orbitNote.hidden&&orbitNote.dataset.kind;
 atlas.extras=extras;
 if(showing&&showing!=='tools')hideOrbitNote();
 requestedMerge=null;
 if(!extras.merges.length)stopConfluence();
 refreshOrbit();
 if(!flight&&!inDesk&&!touring&&index.hidden&&mode===12&&extras.identity.length)silverHeart();
 if(!flight&&showing==='merges'&&unions.length)mergeList();
 invalidate();
 return true
}

function desktopDisconnect() {
 const online=live;
 live=false;partial=false;allowLine=false;liveSignature='';queuedMap=null;
 if(online)desktopSource(null)
}
