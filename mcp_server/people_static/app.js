"use strict";
(() => {
  const el = (id) => document.getElementById(id);
  let token = "", epoch = 0, detailEpoch = 0, query = "", currentDetail = null;
  const controllers = new Set();
  const groups = {pinned: {pinned:true, next:null, items:new Map()}, other:{pinned:false,next:null,items:new Map()}};
  const status = (text) => { el("status").textContent = text; };
  const text = (value) => typeof value === "string" ? value : "";
  const number = (value) => Number.isFinite(value) ? String(value) : "—";
  // Format JSON whitespace without parsing numbers or rewriting string contents.
  function formatExtra(raw) {
    let output="", depth=0, quoted=false, escaped=false;
    const line=()=>{output+="\n"+"  ".repeat(depth);};
    for(let i=0;i<raw.length;i++){
      const ch=raw[i];
      if(quoted){output+=ch;if(escaped)escaped=false;else if(ch==="\\")escaped=true;else if(ch==='"')quoted=false;continue;}
      if(ch==='"'){quoted=true;output+=ch;}
      else if(ch==="{"||ch==="["){output+=ch;depth++;if(raw[i+1]!=="}"&&raw[i+1]!=="]")line();}
      else if(ch==="}"||ch==="]"){depth--;if(raw[i-1]!=="{"&&raw[i-1]!=="[")line();output+=ch;}
      else if(ch===","){output+=ch;line();}
      else if(ch===":")output+=": ";
      else if(!/\s/.test(ch))output+=ch;
    }
    return output;
  }
  function clearExtra() {
    el("detail-extra-box").hidden=true;el("detail-extra-box").open=false;
    el("detail-extra").textContent="";el("detail-extra-progress").textContent="";
  }
  function reset(message = "") {
    epoch++; detailEpoch++; token = ""; currentDetail = null; clearExtra();
    controllers.forEach((controller) => controller.abort()); controllers.clear();
    el("human-token").value = ""; el("query").value = ""; query = "";
    el("login").hidden = false; el("library").hidden = true; el("detail").hidden = true;
    ["detail-name","detail-aliases","detail-meta","detail-summary","detail-body","detail-progress"].forEach((id)=>{el(id).textContent="";});
    Object.entries(groups).forEach(([name,g]) => {g.next=null;g.items.clear();el(name+"-list").replaceChildren();el(name+"-count").textContent="—";el(name+"-more").hidden=true;});
    status(message);
  }
  async function api(action, payload, generation) {
    const controller = new AbortController(); controllers.add(controller);
    try {
      const response = await fetch("/v1/human/people/" + action, {method:"POST", credentials:"omit", cache:"no-store", redirect:"error",
        headers:{"Content-Type":"application/json", "Authorization":"Bearer " + token}, body:JSON.stringify(payload),signal:controller.signal});
      if (generation !== epoch) return null;
      if (response.status === 401 || response.status === 403) {reset("授权无效或已变化，请使用此实例的人类控制令牌重新连接。");return null;}
      if (!response.ok) throw new Error("read_failed");
      const result = await response.json();
      return generation === epoch ? result : null;
    } finally {controllers.delete(controller);}
  }
  function fail(error, generation) {
    if (generation === epoch && error.name !== "AbortError") status("暂时无法读取，请稍后刷新。没有修改人物认识。");
  }
  function renderCard(item) {
    const button=document.createElement("button");button.type="button";button.className="person";
    const name=document.createElement("strong");name.textContent=text(item.name)||"未命名人物";button.append(name);
    if (Array.isArray(item.aliases)&&item.aliases.length) {const aliases=document.createElement("span");aliases.className="mini";aliases.textContent="别名："+item.aliases.map(text).join("、");button.append(aliases);}
    const preview=document.createElement("span");preview.className="preview";preview.textContent=text(item.summary)||(item.pinned?"未写概述，每轮使用完整认识。":"点击查看完整认识。");button.append(preview);
    const meta=document.createElement("span");meta.className="mini";meta.textContent="版本 "+number(item.version)+" · 完整认识约 "+number(item.estimated_full_tokens)+" token";button.append(meta);
    button.addEventListener("click",()=>openDetail(item.person_id));return button;
  }
  async function loadGroup(name, append=false, generation=epoch) {
    const group=groups[name],more=el(name+"-more");more.disabled=true;
    try {
      const result=await api("list",{query,pinned:group.pinned,offset:append?group.next:0,limit:20},generation);
      if (!result) return;
      if (result.decision!=="listed" || !Array.isArray(result.items) || !result.page) throw new Error("invalid_list");
      if (!append) group.items.clear();
      result.items.forEach((item)=>{if(typeof item.person_id==="string")group.items.set(item.person_id,item);});
      const list=el(name+"-list");list.replaceChildren();
      group.items.forEach((item)=>list.append(renderCard(item)));
      if (!group.items.size) {const empty=document.createElement("p");empty.className="empty";empty.textContent=query?"没有匹配的人物。":(group.pinned?"还没有置顶的人。":"还没有其他人物认识。");list.append(empty);}
      el(name+"-count").textContent=number(result.page.total)+" 人";
      group.next=result.page.has_more && Number.isInteger(result.page.next_offset)?result.page.next_offset:null;
      more.hidden=group.next===null;
    } catch(error){fail(error,generation);} finally{if(generation===epoch)more.disabled=false;}
  }
  async function refresh() {
    const generation=++epoch;detailEpoch++;currentDetail=null;el("detail").hidden=true;clearExtra();
    query=el("query").value;status("正在读取人物认识…");
    el("search").disabled=true;
    try {await Promise.all([loadGroup("pinned",false,generation),loadGroup("other",false,generation)]);
      if(generation===epoch && el("status").textContent==="正在读取人物认识…")status("已读取当前人物卡。此页只查看，不修改 AI 的认识。");
    } finally {if(generation===epoch)el("search").disabled=false;}
  }
  async function openDetail(personId) {
    const generation=epoch,detailGeneration=++detailEpoch;currentDetail=null;clearExtra();
    el("detail").hidden=false;el("detail-name").textContent="正在读取…";
    ["detail-aliases","detail-meta","detail-summary","detail-body","detail-progress"].forEach((id)=>{el(id).textContent="";});el("detail-more").hidden=true;
    await loadDetail(personId,0,generation,detailGeneration);
    if(generation===epoch && detailGeneration===detailEpoch){el("detail").focus();el("detail").scrollIntoView({behavior:"auto",block:"start"});}
  }
  async function loadDetail(personId,offset,generation=epoch,detailGeneration=detailEpoch) {
    el("detail-more").disabled=true;
    try {
      const result=await api("detail",{person_id:personId,offset,limit:4000},generation);
      if(!result || detailGeneration!==detailEpoch)return;
      if(result.decision==="not_found"){el("detail-name").textContent="这条人物认识已不可读取";el("detail-progress").textContent="可刷新列表查看当前记录。";return;}
      if(result.decision!=="read" || !result.item || !result.page)throw new Error("invalid_detail");
      const item=result.item,page=result.page;
      if(item.person_id!==personId || (currentDetail && currentDetail.version!==item.version)){
        currentDetail=null;el("detail-body").textContent="";clearExtra();el("detail-progress").textContent="认识版本已变化，请重新打开，避免拼接不同版本。";el("detail-more").hidden=true;return;}
      if(offset===0){
        currentDetail={personId,version:item.version,next:null,extraRaw:"",hasExtra:false};el("detail-name").textContent=text(item.name);
        el("detail-aliases").textContent=Array.isArray(item.aliases)&&item.aliases.length?"别名："+item.aliases.map(text).join("、"):"未设置别名";
        el("detail-meta").textContent=(item.pinned?"置顶人物":"其他人物")+" · 版本 "+number(item.version)+" · 更新于 "+text(item.updated_at)+" · 完整认识约 "+number(item.estimated_full_tokens)+" token"+(item.pinned?" · 每轮认识约 "+number(item.estimated_pinned_tokens)+" token":"")+"（均为估计）";
        el("detail-summary-box").hidden=!text(item.summary);el("detail-summary").textContent=text(item.summary);
        el("detail-body").textContent="";
      }
      el("detail-body").textContent+=text(item.understanding_text);
      if(Object.prototype.hasOwnProperty.call(item,"extra_text")){
        currentDetail.hasExtra=true;currentDetail.extraRaw+=text(item.extra_text);
        el("detail-extra-box").hidden=false;
        el("detail-extra").textContent=page.has_more?currentDetail.extraRaw:formatExtra(currentDetail.extraRaw);
        el("detail-extra-progress").textContent=page.has_more?"附加信息尚未完整，请继续读取。":"附加信息已完整读取。";
      }
      currentDetail.next=page.has_more && Number.isInteger(page.next_offset)?page.next_offset:null;
      el("detail-progress").textContent=(currentDetail.hasExtra?"正文与附加信息":"正文")+(page.has_more?"尚未读完，共 "+number(page.total_characters)+" 个字符，可继续读取。":"已完整读取，共 "+number(page.total_characters)+" 个字符。");
      el("detail-more").hidden=currentDetail.next===null;
    } catch(error){fail(error,generation);} finally{if(generation===epoch && detailGeneration===detailEpoch)el("detail-more").disabled=false;}
  }
  el("connect").addEventListener("click",async()=>{
    const value=el("human-token").value;if(!value){status("请先填写此实例的人类控制令牌。");return;}
    reset();token=value;el("login").hidden=true;el("library").hidden=false;await refresh();
  });
  el("human-token").addEventListener("keydown",(event)=>{if(event.key==="Enter")el("connect").click();});
  el("query").addEventListener("keydown",(event)=>{if(event.key==="Enter")el("search").click();});
  el("search").addEventListener("click",refresh);el("disconnect").addEventListener("click",()=>reset("已退出查看；页面中的授权与认识已清除。"));
  Object.keys(groups).forEach((name)=>el(name+"-more").addEventListener("click",()=>loadGroup(name,true)));
  el("detail-more").addEventListener("click",()=>{if(currentDetail&&currentDetail.next!==null)loadDetail(currentDetail.personId,currentDetail.next);});
  el("detail-close").addEventListener("click",()=>{detailEpoch++;currentDetail=null;el("detail").hidden=true;});
  window.addEventListener("pagehide",()=>reset());
})();
