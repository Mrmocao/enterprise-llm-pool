"use strict";
const paths={home:'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',trend:'M3 18l5-6 4 3 8-10 M15 5h5v5',people:'M16 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2 M10 11a4 4 0 1 0 0-8 4 4 0 1 0 0 8 M17 4a4 4 0 0 1 0 7 M20 21v-2a4 4 0 0 0-3-3.9',shield:'M12 3l8 3v6c0 5-4 8-8 10-4-2-8-5-8-10V6z M8 12l3 3 5-6',bell:'M18 8a6 6 0 0 0-12 0c0 7-3 8-3 10h18c0-2-3-3-3-10 M10 21h4',report:'M5 3h10l4 4v14H5z M14 3v5h5 M8 12h8 M8 16h6',settings:'M4 7h8m5 0h3 M4 17h3m5 0h8 M12 4h5v6h-5z M7 14h5v6H7z',layers:'M12 3l9 5-9 5-9-5z M3 12l9 5 9-5 M3 16l9 5 9-5',cal:'M4 5h16v16H4z M8 3v4m8-4v4 M4 10h16',download:'M12 3v12m-5-5 5 5 5-5 M4 16v5h16v-5',wallet:'M4 5h15v4H4a2 2 0 0 1 0-4 M3 7v13h18V9H5 M16 13h5v4h-5z',req:'M2 12h5l3-8 4 16 3-8h5',arrow:'M4 12h15m-5-5 5 5-5 5',menu:'M3 6h18M3 12h18M3 18h18',x:'M5 5l14 14M19 5 5 19',logo:'M3 15l5-7 5 6 7-10 M3 21l5-7 5 6 7-10',time:'M12 3a9 9 0 1 0 0 18 9 9 0 1 0 0-18 M12 6v6l4 2'};
const ic=(k,w=18)=>`<svg class="ic" style="width:${w}px;height:${w}px" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[k]}"/></svg>`;
const pages={consoleUsers:["用户管理","people"],accountPool:["账号接入报表","layers"],updates:["版本与更新","download"],overview:['平台总览','home'],usage:['用量分析','trend'],monthly:['月度报告','cal'],users:['用户与 API Key','people'],audit:['内容审计','shield'],alerts:['异常中心','bell'],reports:['预测与周报','report'],platforms:['平台管理','layers'],roster:['工作室归属','people'],simulator:['Sub2 审计模拟','req'],database:['中控台数据库','layers'],rules:['异常触发规则','bell'],settings:['系统配置','settings']};
const $ = selector => document.querySelector(selector);
const esc = value => String(value ?? "").replace(/[&<>"']/g, char => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[char]));
const num = value => Number.isFinite(Number(value)) ? Number(value) : 0;
const fmt = value => num(value).toLocaleString("en-US");
const usd = value => "$" + num(value).toLocaleString("en-US", {minimumFractionDigits:1,maximumFractionDigits:1});
const twoDecimals = new Intl.NumberFormat("zh-CN", {useGrouping:false, minimumFractionDigits:2, maximumFractionDigits:2});
function tokenAmount(value) {
  const n = num(value), magnitude = Math.abs(n);
  if (magnitude >= 100000000) return twoDecimals.format(n / 100000000) + "亿";
  if (magnitude >= 10000) return twoDecimals.format(n / 10000) + "万";
  return fmt(Math.round(n));
}
function metricValue(key, value) {
  if (key === "cost") return usd(value);
  if (key === "tokens") return tokenAmount(value);
  return fmt(value);
}
const pct = (part,total) => (num(total) ? num(part)*100/num(total) : 0).toFixed(1) + "%";
const empty = (message="当前范围暂无记录") => '<div class="empty">'+esc(message)+'</div>';
const field = (caption,html) => '<label>'+esc(caption)+html+'</label>';
function input(name, value="", type="text", attrs="") {
  return '<input name="'+name+'" type="'+type+'" value="'+esc(value)+'" '+attrs+'>';
}
function select(name, label, options, value="") {
  const items = options.map(([v,text]) => '<option value="'+esc(v)+'" '+(String(v)===String(value)?'selected':'')+'>'+esc(text)+'</option>');
  return '<select name="'+name+'" aria-label="'+esc(label)+'">'+items.join("")+'</select>';
}
function button(label,action,value="",cls="btn"){
  return '<button type="button" class="'+cls+'" data-action="'+action+'" data-value="'+esc(value)+'">'+esc(label)+'</button>';
}
function segments(labels,selected,action){
  return '<div class="seg">'+Object.entries(labels).map(([code,label]) => '<button type="button" data-action="'+action+'" data-value="'+esc(code)+'" aria-pressed="'+(code===selected)+'" class="'+(code===selected?'on':'')+'">'+esc(label)+'</button>').join("")+'</div>';
}
function table(headers, rows){
  return rows.length ? '<div class="scroll" tabindex="0" role="region" aria-label="'+esc(headers.slice(0,2).join('、')+' 数据表')+'"><table><thead><tr>'+headers.map(x=>'<th scope="col">'+esc(x)+'</th>').join("")+'</tr></thead><tbody>'+rows.map(cells=>'<tr>'+cells.map(cell=>'<td>'+cell+'</td>').join("")+'</tr>').join("")+'</tbody></table></div>' : empty();
}
function panel(title,body,actions="",cls=""){
  return '<section class="panel '+cls+'"><div class="panelhead"><h2>'+esc(title)+'</h2>'+actions+'</div>'+body+'</section>';
}
function heading(sub,controls=""){
  return '<div class="pagehead"><div><h1>'+pages[state.page][0]+'</h1><p class="sub">'+esc(sub)+'</p></div><div class="btns">'+controls+'</div></div>';
}
function drawer(title,body){
  $("#dialogtitle").textContent = title; $("#inside").innerHTML = body;
  if (!$("#dialog").open) $("#dialog").showModal();
}
let toastTimer;
function notice(message){
  const el=$("#toast"); el.textContent=message; el.className="show";
  clearTimeout(toastTimer); toastTimer=setTimeout(()=>el.className="",4000);
}
async function api(path,method="GET",body,signal){
  const options={method,credentials:"same-origin",headers:{Accept:"application/json"},cache:"no-store"};
  if(signal)options.signal=signal;
  if(body!==undefined){options.headers["Content-Type"]="application/json"; options.body=JSON.stringify(body);}
  let res; try {res=await fetch("/api/"+path,options);} catch(err) {if(err.name==="AbortError")throw err; throw new Error("无法连接服务，请检查网络后重试");}
  const data=await res.json().catch(()=>null);
  if(!res.ok){
    if(res.status===401 && state.me){state.me=null;showLogin();}
    const reason=data?.detail ?? data?.error?.message ?? data?.error ?? data?.message;
    throw new Error(typeof reason==="string"?reason:"请求失败（HTTP "+res.status+"）");
  }
  if(method!=="GET")state.cache.clear();
  return data;
}
const state={me:null,page:"overview",data:null,days:"7",start_day:"",end_day:"",platform_id:"",studio:"",month:"",monthStudio:null,includeInactive:false,measure:"cost",rank:"studio",sort:"cost",search:"",auditFilter:"all",auditPeriod:"week",auditDay:"",opened:new Set(),seq:0,requests:new Map(),cache:new Map()};
function query(monthly=false){
  const p=new URLSearchParams(monthly ? {section:"monthly"} : {section:state.page==="usage"?"charts":state.page,days:state.days,platform_id:state.platform_id,studio:state.studio});
  if(monthly && state.month) p.set("month",state.month);
  if(!monthly && state.start_day && state.end_day){p.set("start_day",state.start_day);p.set("end_day",state.end_day);}
  return p;
}
function hasMenu(menu){
  return Boolean(state.me?.menus.includes(menu)) && (!state.me.setup || ["database","updates"].includes(menu));
}
function canManageMenu(menu){return hasMenu(menu) && state.me.role!=="viewer";}
function roleLabel(role){return {admin:"平台管理员",member:"普通用户",viewer:"工作室查看者"}[role];}
