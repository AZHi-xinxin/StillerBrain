const linkDialog=$('#stDialog'),conn=$('#connection'),refreshBtn=$('#syncNow'),keyEntry=$('#keyEntry');
let online={state:'loading'}, waiting=false, pageMode='status', lastAttempt=0;
const promptUI=(id,show)=>$(id).hidden=!show;
function nativePost(message){
 const channel=window.webkit?.messageHandlers?.sky;
 if(!channel){if(message.action!=='line')label('请从「星海桌面」应用打开在线星图');return}
 channel.postMessage(JSON.stringify(message))
}
function sourceName(){
 $('#dksource').textContent=(live?(partial?'ST 部分星图':'ST 星图'):atlas?'本地快照':'示例星图')+' · '+withCommas(amount);
}
function renderLink(){
 const s=online.state,active=s==='active',t=online.updated;
 sourceName();
 const status=({empty:'绑定 ST',loading:'正在连接 ST',pending:'继续绑定',locked:'解锁设备授权',revoking:'继续解除绑定'})[s];
 conn.querySelector('span').textContent=active?(online.error?'ST · 等待重连':live?'已连接　'+(t||'')+' 更新':'返回在线星海'):status||'连接设置';
 conn.classList.toggle('online',active&&!online.error);
 refreshBtn.hidden=!active;refreshBtn.disabled=waiting;
 conn.setAttribute('aria-label',conn.querySelector('span').textContent+'，连接设置')
}
function linkNote(text){
 $('#connectError').textContent=text||'';promptUI('#connectError',!!text)
}
function busy(value){
 waiting=value;refreshBtn.disabled=value;
 for(const el of linkDialog.querySelectorAll('button:not(#stClose),input'))el.disabled=value;
}
function postST(action,params={}){
 if(waiting)return;
 busy(true);lastAttempt=Date.now();
 nativePost({action,...params});
}
function clearInvitation(){
 $('#pairReceipt').value='';$('#pairImage').removeAttribute('src');
 nativePost({action:'cancelPair'});
 for(const k of ['qr','code','candidateHost','confirmCode'])delete online[k]
}
function showConnection(which='status'){
 pageMode=which;
 const st=online.state,active=st==='active',fresh=st==='empty',pending=st==='pending',revoking=st==='revoking',locked=st==='locked';
 const edit=which==='enable',remove=which==='revoke',forget=which==='forget',start=fresh||pending;
 const pair=which==='pair',accept=which==='accept';
 const normal=which==='status';
 $('#stTitle').textContent=pair?'用 Orbis 扫码':accept?'核对这次配对':forget?'移除本机记录':remove?'解除绑定':edit?'开启一句话':active?'星图连接':locked?'设备授权':revoking?'继续解除绑定':'连接 ST';
 $('#hostName').textContent=accept?online.candidateHost:online.host||'';
 $('#stSummary').textContent=pair?'二维码 5 分钟内有效。用 Orbis 扫码，核对配对码。确认后，将手机生成的回执粘贴到下方。':accept?'核对上方网关地址，并确认下面的六位数字与手机上的回执校验码一致。':forget?'清除电脑保存的授权。ST 上的登记仍会保留。':remove?'从 ST 撤销这台电脑的星图授权，保留记忆和手机连接。':edit?'输入此连接的 ST 网关 Key，为本机启用一句话。':pending?'上次登记尚待确认，输入同一网关的 Key 后继续。':revoking?'请在能访问 ST 时完成撤销。':locked?'使用绑定时的 Windows 账户重新读取设备授权。':active?
   (online.updated?'上次更新 '+online.updated+'。':'')+'窗口可见时约每分钟同步一次。'+(online.enabled?'已开启单星一句话。':'点星可查看时间、类别与关联。')+(online.eventState==='legacy'?'银心自我定义等扩展等待 ST 更新，更新后可立即刷新。':online.eventState==='delayed'?'扩展事件稍后重试。':''):
   '填写 ST 连接中的模型网关地址和网关 Key。密钥只用于本次授权，电脑保存独立的设备凭据。';
 promptUI('#addressLine',fresh&&normal);promptUI('#keyLine',start&&normal||edit);
 promptUI('#optLine',start&&normal);promptUI('#scopeLine',normal&&(start||active)||edit||pair||accept);
 promptUI('#startPair',fresh&&normal);promptUI('#pairBlock',pair);promptUI('#checkPair',pair||accept);
 $('#checkPair').textContent=pair?'配对码　'+(online.code||''):accept?'回执校验码　'+online.confirmCode:'';
 if(pair)$('#pairImage').src=online.qr;
 promptUI('#summaryST',active&&normal);promptUI('#unbindST',active&&normal);
 promptUI('#clearST',(pending||revoking||active&&online.error)&&normal);
 promptUI('#abortST',!normal);
 $('#applyST').textContent=pair?'核对回执':accept?'确认绑定':forget?'移除本机记录':remove?'确认解除':edit?'确认开启':revoking?'完成解除':active?(live?'立即刷新':'返回在线星海'):locked?'重新读取':pending?'继续登记':'连接星海';
 $('#summaryST').textContent=online.enabled?'关闭一句话':'开启一句话';
 keyEntry.value='';linkNote(online.error||online.notice);busy(waiting);
 if(!linkDialog.open)linkDialog.showModal()
}
function acceptReply(msg){
 if(msg.action==='line'){
   if(msg.nonce<0){replyToPaper(msg);return}
   if(msg.error&&pendingLine?.nonce===msg.nonce)label(msg.error,3000);
   desktopLine(msg.nonce,msg.line);return
 }
 busy(false);
 if(msg.action==='pair'||msg.action==='receipt'){
   if(msg.error){linkNote(msg.error);return}
   if(!linkDialog.open){clearInvitation();return}
   Object.assign(online,msg);online.error=null;
   if(linkDialog.open)showConnection(msg.action==='pair'?'pair':'accept');return
 }
 if(msg.state==='empty'||msg.reset||msg.state==='revoking'||msg.state==='locked')desktopDisconnect();
 if(msg.action==='start'||msg.state!=='active')online={};
 online={...online,...msg,error:msg.error||'',notice:msg.notice||''};
 if(msg.snapshot){
   if(!desktopMap(msg.snapshot,msg.force))online.error='星图读取失败，请重新刷新。';
   delete online.snapshot
 }
 desktopLineState(msg.enabled===true);
 if('events' in msg&&live)desktopOrbit(msg.events);
 delete online.events;
 renderLink();
 if(linkDialog.open){
   if(msg.error||msg.notice||msg.action==='summary')showConnection();
   else linkDialog.close()
 }
 if(msg.notice||msg.error){
   if(!linkDialog.open&&msg.action!=='refresh')label(msg.notice||msg.error,3800)
 }else if(msg.action==='bind'||msg.action==='confirmPair'||msg.action==='refresh'&&msg.force)label('已同步 '+withCommas(amount)+' 颗记忆星');
 else if(msg.action==='revoke'||msg.action==='forget')label('本机已断开')
}
function bindUI(){
 conn.onclick=()=>showConnection();
 refreshBtn.onclick=()=>postST('refresh',{force:true});
 $('#stClose').onclick=()=>linkDialog.close();
 $('#startPair').onclick=()=>postST('pair');
 $('#abortST').onclick=()=>{
   if(pageMode==='pair'||pageMode==='accept')clearInvitation();
   showConnection()
 };
 $('#summaryST').onclick=()=>online.enabled?postST('summary',{enabled:false}):showConnection('enable');
 $('#unbindST').onclick=()=>showConnection('revoke');
 $('#clearST').onclick=()=>showConnection('forget');
 $('#applyST').onclick=()=>{
   const key=keyEntry.value.trim();keyEntry.value='';linkNote('');
   if(pageMode==='pair'){
     const receipt=$('#pairReceipt').value.trim();$('#pairReceipt').value='';
     postST('receipt',{receipt});return
   }
   if(pageMode==='accept'){postST('confirmPair');return}
   if(pageMode==='forget'){postST('forget');return}
   if(pageMode==='revoke'||online.state==='revoking'){postST('revoke');return}
   if(pageMode==='enable'){postST('summary',{key,enabled:true});return}
   if(online.state==='active'){postST('refresh',{force:true});return}
   if(online.state==='locked'||online.state==='loading'){postST('start');return}
   postST('bind',{address:online.state==='pending'?'':$('#addressEntry').value.trim(),key,enabled:$('#optEntry').checked})
 };
 linkDialog.addEventListener('close',()=>{
   keyEntry.value='';$('#optEntry').checked=false;$('#pairReceipt').value='';$('#pairImage').removeAttribute('src');
   if(online.qr||pageMode==='pair'||pageMode==='accept')clearInvitation();
 });
 window.addEventListener('keydown',e=>{
   if(!linkDialog.open)return;
   e.stopImmediatePropagation();
   if(e.key==='Enter'&&e.target.tagName==='INPUT'&&!waiting)$('#applyST').click()
 },true);
 window.desktopReceive=acceptReply;
 window.desktopRefresh=(force=false)=>{
   if(!waiting&&!document.hidden&&!linkDialog.open&&online.state==='active'&&(force||!manualSource&&Date.now()-lastAttempt>12000))postST('refresh',{force})
 };
 document.addEventListener('visibilitychange',()=>{if(!document.hidden)window.desktopRefresh()});
 postST('start')
}

// Make empty states distinguishable while a real catalogue is connected.
const presentIdentity=silverHeart;
silverHeart=function(){
 if(!live&&online.state==='loading'&&!manualSource){
   label('正在读取银心…',2600);
   return
 }
 if(!live||atlas?.extras?.identity?.length){presentIdentity();return}
 const reason=online.error?'等待 ST 重新连接':!allowLine?'在桌面连接设置中开启一句话，即可读取银心':
   online.eventState==='legacy'?'银心需要 ST 星图扩展，更新后请刷新':
   online.eventState==='delayed'?'正在等待 ST 同步自我定义':'当前自我定义暂无段落';
 label(reason,3500)
};
