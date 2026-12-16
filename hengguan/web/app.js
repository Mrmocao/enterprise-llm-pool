"use strict";
const managementPages=["consoleUsers","accountPool","platforms","roster","simulator","rules","database","settings","updates"];
const views={consoleUsers:consoleUsersPage,accountPool:accountPoolPage,updates:updatesPage,overview,usage,monthly,users,audit,alerts,reports,platforms,roster,simulator,rules,database,settings};
function sideNav(){
  const group=items=>items.map(key=>'<a class="nav" title="'+pages[key][0]+'" href="#'+key+'" '+(state.page===key?'aria-current="page"':'')+'>'+ic(pages[key][1])+'<span>'+pages[key][0]+'</span></a>').join("");
  const section=(name,items)=>{
    const links=group(items.filter(hasMenu));
    return links?'<div class="navcap">'+name+'</div>'+links:"";
  };
  const navigation=state.me.setup?section("首次配置",["database","updates"]):
    section("工作台",["overview","usage","monthly","users"])+section("审计与运营",["audit","alerts","reports"])+section("管理",managementPages);
  $("#side").innerHTML='<div class="brand"><div class="logo">'+ic("logo",26)+'</div><div><strong>锦鲤AI中控台</strong><small>'+(hasMenu("updates")?'<a href="#updates" aria-label="版本与更新">v'+esc(deployment.version || document.querySelector('meta[name="application-version"]').content)+'<span data-version-notice>'+availableUpdate+'</span></a>':'v'+esc(deployment.version || document.querySelector('meta[name="application-version"]').content))+'</small></div></div><div class="workspace">'+ic("layers",16)+'<span>'+esc(instanceLabel())+'</span></div><nav>'+navigation+'</nav><div class="bottom"><span class="avatar">'+esc(state.me.username.slice(0,1))+'</span><div><strong>'+esc(state.me.username)+'</strong><small>'+roleLabel(state.me.role)+'</small></div></div>';
  $("#top").innerHTML='<button class="menu" data-action="menu" aria-label="打开导航" aria-controls="side" aria-expanded="false">'+ic("menu")+'</button><span class="muted">工作空间</span><i>/</i><span>'+(pages[state.page]?.[0]||"我的账号")+'</span><span class="grow"></span><span class="demo"><i class="dot"></i>'+esc(state.me.studio||"企业工作空间")+'</span>'+(hasMenu("alerts")?'<a class="bell" href="#alerts" aria-label="查看告警">'+ic("bell")+'</a>':'')+(state.me.setup?'':button("修改密码","password","","link"))+button("退出","logout","","link");
}
async function loadPage(){
  const p=state.page,seq=++state.seq;
  state.requests.get("page")?.abort();
  const controller=new AbortController();
  state.requests.set("page",controller);
  resetMonitor();
  dailyResize.disconnect();
  state.data=null;
  document.body.classList.remove("signedout");
  if($("#side").classList.contains("open"))setMobileNav(false);
  sideNav();
  if(!p){
    $("#app").innerHTML=panel("暂无可访问菜单",empty("请联系管理员分配菜单权限。"));
    return;
  }
  if(p==="audit" && ["questions","raw"].includes(state.auditPeriod)){
    state.data={};
    render();
    return;
  }
  const tabs=p==="audit"?auditTabs():"";
  $("#app").innerHTML=heading("",tabs)+panel("正在读取数据",'<div class="skeleton-stack" role="status" aria-label="正在加载"><span></span><span></span><span></span></div>');
  const periodParams=new URLSearchParams({period:state.auditPeriod,limit:20,q:auditSearch});
  if(state.auditPeriod==="day" && state.auditDay)periodParams.set("start_day",state.auditDay);
  const path=["overview","usage","users","monthly"].includes(p)?"dashboard?"+query(p==="monthly"):(p==="audit"?(state.auditPeriod==="last"?"audit?limit=20&review="+state.auditFilter:state.auditPeriod==="history"?archivePath():"activity?"+periodParams):p);
  try{
    if(p==="settings"){
      state.data={};
      render();
      await Promise.all(["budget","llm"].map(loadSetting));
      return;
    }
    const cacheable=p==="overview"||p==="usage"||p==="monthly";
    const cached=cacheable && state.cache.get(path);
    const fresh=cached && cached.expires>Date.now();
    const data=fresh?cached.value:await api(path,"GET",undefined,controller.signal);
    if(seq!==state.seq||!state.me)return;
    if(cacheable&&!fresh){
      if(state.cache.size>=6)state.cache.delete(state.cache.keys().next().value);
      state.cache.set(path,{value:data,expires:Date.now()+15000});
    }
    state.data=data;render();
  }catch(err){
    if(err.name==="AbortError")return;
    if(seq!==state.seq||!state.me)return;
    $("#app").innerHTML=heading("",tabs)+panel("无法读取页面",'<p class="error">'+esc(err.message)+'</p>'+button("重试","retry"));
  }
}
function render(){
  if(state.data){
    $("#app").innerHTML=views[state.page]();
    if($("#record-list"))return openRecordSearch();
    observeDaily();
    loadMonitor();
  }
}
let deployment = {};
function instanceLabel(){
  const storage = {mysql:"MySQL",sqlite:"SQLite"}[deployment.storage];
  const mode = deployment.status==="setup" ? "首次配置" : storage;
  return [deployment.instance,mode,location.host].filter(Boolean).join(" · ");
}
function showLogin(){
  state.requests.get("page")?.abort();
  resetMonitor();
  dailyResize.disconnect();
  state.cache.clear();
  Object.assign(state,{platform_id:"",studio:"",month:"",monthStudio:null,search:"",opened:new Set()});
  state.seq++;
  state.data=null;
  state.auditPeriod="week";
  $("#inside").replaceChildren();
  if($("#dialog").open)$("#dialog").close();
  document.body.classList.add("signedout");$("#side").innerHTML="";$("#top").innerHTML="";
  $("#app").innerHTML='<div class="entry"><form class="panel" data-form="login"><div class="brand"><div class="logo">'+ic("logo",26)+'</div><div><strong>锦鲤AI中控台</strong></div></div><h1>登录工作空间</h1><p class="hint">'+esc(instanceLabel())+'</p>'+field("用户名",input("username","","text",'required autocomplete="username"'))+field("密码",input("password","","password",'required autocomplete="current-password"'))+'<p class="error form-error" role="alert"></p><button class="btn primary">登录</button></form></div>';
}
function route(){
  if(!state.me)return;
  let p=location.hash.slice(1);
  if(!hasMenu(p)){
    p=(state.me.setup?["database","updates"]:state.me.menus).find(hasMenu)||"";
    if(p && location.hash!=="#"+p){location.replace("#"+p);return;}
  }
  if($("#dialog").open)$("#dialog").close();
  state.page=p;if(state.me)loadPage();
}
function formError(err,form){
  const box=form.querySelector(".form-error");if(box)box.textContent=err.message;else notice(err.message);
}
document.addEventListener("click",async e=>{
  const t=e.target.closest("[data-action]");if(!t||t.disabled)return;
  const a=t.dataset.action,v=t.dataset.value;
  t.disabled=true;
  try{
    if(a==="password"){openPasswordForm();return;}
    if(a==="createUser"){openConsoleUserForm();return;}
    if(a==="editMenus"){openConsoleUserForm(state.data.users.find(user=>user.username===v));return;}
    if(a==="poolDetail"){showPoolAccount(Number(v));return;}
    if(a.startsWith("update-")){await updateAction(a,v);return;}
    if(a==="logout"){await api("logout","POST",{});state.me=null;state.data=null;showLogin();return;}
    if(a==="menu"){setMobileNav(true);return;}
    if(a==="retrySetting"){await loadSetting(v);return;}
    if(a==="retry"){await loadPage();return;}
    if(monitorAction(a,v,t))return;
    if(await analyticsAction(a,v))return;
    if(await opsAction(a,v,t))return;
    await adminAction(a,v);
  } catch(err){notice(err.message);}finally{t.disabled=false;}
});
document.addEventListener("keydown",e=>{
  if(e.key==="Escape" && $("#side").classList.contains("open")){
    setMobileNav(false);
    return;
  }
  if((e.key==="Enter"||e.key===" ")&&e.target.matches('svg [role="button"]')){
    e.preventDefault();e.target.dispatchEvent(new MouseEvent("click",{bubbles:true}));
  }
});
document.addEventListener("change",async e=>{
  const t=e.target;
  try{

    if(t.closest(".pool-filters")){updatePoolRows();return;}
    if(["days","platform_id","studio","month"].includes(t.name)&&!t.closest("form")){
      if(t.name==="days" && t.value==="custom"){
        const form=document.querySelector(".date-range");
        form.hidden=false;
        form.elements.start_day.focus();
        return;
      }
      state[t.name]=t.value;state.monthStudio=null;
      if(t.name==="days"){state.start_day="";state.end_day="";}
      await loadPage();
    }else if(t.name==="auditDay"){ if(t.reportValidity()){state.auditDay=t.value;await loadPage();} }
    else if(t.name==="monitorDay"){ if(t.value && t.validity.valid){monitor.day=t.value;loadMonitor();} }
    else if(t.name==="monitorMetric"){monitor.metric=t.value;plotMonitor();}
    else if(t.name==="sort"){state.sort=t.value;$("#tree").innerHTML=treeHtml();}
    else if(t.name==="file"&&t.closest('[data-form="roster"]')){
      state.importCsv=null;
      $("#roster-preview").textContent="";
      $("#apply-roster").disabled=true;
      if(t.files.length)t.form.requestSubmit();
    }else if(t.name==="file"&&t.closest('[data-form="bindingImport"]')){
      state.bindingCsv=null;
      $("#binding-preview").textContent="";
      $("#apply-binding").disabled=true;
      if(t.files.length)t.form.requestSubmit();
    }
    else if(t.name==="sourceIndex"&&t.form.dataset.form==="binding")updateBinding(t.form);
  }catch(err){notice(err.message);}
});
document.addEventListener("input",e=>{
  if(e.target.form?.dataset.form==="rules")updateRuleChanges(e.target.form);
  if(e.target.name==="poolSearch"){updatePoolRows();return;}
  if(e.target.name==="auditSearch"){searchAuditPeople(e.target.value);return;}
  if(e.target.name==="search"){state.search=e.target.value;$("#tree").innerHTML=treeHtml();}
});
function updateRuleChanges(form){
  const dirty=Array.from(form.querySelectorAll("input")).some(input=>
    input.type==="checkbox"?input.checked!==input.defaultChecked:input.value!==input.defaultValue);
  form.querySelector("[data-changes]").textContent=dirty?"有未保存的修改":"";
  form.querySelector('[type="reset"]').hidden=!dirty;
}
document.addEventListener("reset",e=>{
  if(e.target.dataset.form==="rules")requestAnimationFrame(()=>{
    updateRuleChanges(e.target);
    e.target.querySelector(".form-error").textContent="";
    e.target.querySelector(".primary").focus();
  });
});
document.addEventListener("submit",async e=>{
  e.preventDefault();const form=e.target,submit=e.submitter;if(submit?.disabled||form.getAttribute("aria-busy")==="true")return;
  form.setAttribute("aria-busy","true");
  const errorBox=form.querySelector(".form-error");
  if(errorBox)errorBox.textContent="";
  if(submit)submit.setAttribute("aria-busy","true");
  if(submit)submit.disabled=true;
  try{
    if(form.dataset.form==="dateRange"){
      const start=form.elements.start_day, end=form.elements.end_day;
      if(start.value>end.value){notice("开始日期不能晚于结束日期");end.focus();return;}
      if(end.valueAsNumber-start.valueAsNumber>365*86400000){notice("单次最多查询 366 天");start.focus();return;}
      state.start_day=start.value;
      state.end_day=end.value;
      await loadPage();
      return;
    }
    if(form.dataset.form==="login"){
      state.me=await api("login","POST",Object.fromEntries(new FormData(form)));route();return;
    }
    if(["createUser","editMenus","password"].includes(form.dataset.form)){await submitUserForm(form);return;}
    if(form.dataset.form==="auditRecords"){await searchRecords(form);return;}
    if(form.dataset.form==="sourceDay")form.dataset.mode=submit?.value;
    if(form.dataset.form==="database"){await submitDatabase(form,submit?.value);return;}
    if(["llmSkill","llmConfig"].includes(form.dataset.form)){await submitLlmForm(form,submit?.value);return;}
    await submitForm(form);
  }catch(err){formError(err,form);}finally{
    form.removeAttribute("aria-busy");
    if(submit){submit.disabled=false;submit.removeAttribute("aria-busy");}
  }
});
$("#close").innerHTML=ic("x");$("#close").onclick=()=>$("#dialog").close();
function setMobileNav(open){
  const menu=$('[data-action="menu"]');
  $("#side").classList.toggle("open",open);
  menu?.setAttribute("aria-expanded",String(open));
  $(".shell").inert=open;
  if(open)$("#side .nav[aria-current]")?.focus();
  else menu?.focus();
}
$("#shade").onclick=()=>setMobileNav(false);
$("#side").addEventListener("click",e=>{
  if(e.target.closest("a") && $("#side").classList.contains("open"))setMobileNav(false);
});
matchMedia("(max-width:690px)").addEventListener("change",()=>{
  if($("#side").classList.contains("open"))setMobileNav(false);
});
window.addEventListener("hashchange",route);
(async()=>{
  try{
    const response=await fetch("/health",{cache:"no-store"});
    if(response.ok)deployment=await response.json();
  }catch{/* The login page can still identify the entry by its address. */}
  try{state.me=await api("me");route();}catch{showLogin();}
})();
