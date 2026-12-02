"use strict";

const poolKinds={oauth:"OAuth",apikey:"API Key",bedrock:"Bedrock",service_account:"服务账号","setup-token":"Setup Token"};
const poolStatuses={active:"正常",error:"异常",inactive:"停用",disabled:"已禁用"};
const poolMoneyLabels={total:"总限额",daily:"日限额",weekly:"周限额"};
const poolClock=new Intl.DateTimeFormat("sv-SE",{timeZone:"Asia/Shanghai",year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit"});
function poolTime(value){
  if(value==null||value==="")return "—";
  const raw=String(value);
  const date=new Date(/^\d{10,13}$/.test(raw)?Number(raw)*(raw.length===10?1000:1):raw);
  return Number.isFinite(date.getTime())?poolClock.format(date):raw;
}
function poolPercent(n){return n.toLocaleString("zh-CN",{maximumFractionDigits:1})+"%";}
function poolQuota(a){
  const rates=a.windows.map(w=>esc(w.label)+" 已用 "+poolPercent(w.used));
  if(a.limits.total)rates.push("累计 "+usd(a.limits.used)+" / "+usd(a.limits.total));
  for(const k of ["daily","weekly"])if(a.limits[k])rates.push(poolMoneyLabels[k]+" "+usd(a.limits[k]));
  return rates.join("<br>")||"—";
}
function poolAccounts(){
  return state.data.unique_accounts||state.data.sources.flatMap(s=>s.accounts.map(a=>({...a,source:s.name,sourceId:s.id})));
}
function poolFilter(name,label,values){
  return select(name,label,[["","全部"+label],...Array.from(new Set(values)).sort().map(v=>[v,v])],"");
}
function accountPoolPage(){
  const data=poolAccounts();
  const filters='<div class="tools pool-filters">'+select("poolSource","接入来源",[["","全部来源"],...state.data.sources.map(s=>[s.id,s.name])],"")
    +poolFilter("poolProvider","平台",data.map(a=>a.platform))+poolFilter("poolPlan","档位",data.map(a=>a.plan||"未标注"))
    +input("poolSearch","","search",'aria-label="搜索账号" placeholder="账号名称、ID 或分组"')+'</div>';
  return heading("按来源统计未删除的上游接入账号。额度与状态取自最近一次数据库快照。",button("刷新报表","retry"))
    +filters+'<div id="pool-report">'+poolReport(data,state.data.sources)+'</div>';
}
function updatePoolRows(){
  const host=$("#pool-report");
  if(!host)return;
  const read=name=>document.querySelector('[name="'+name+'"]').value;
  const pid=read("poolSource"), provider=read("poolProvider"), plan=read("poolPlan"), term=read("poolSearch").trim().toLowerCase();
  const rows=poolAccounts().filter(a=>(!pid||(a.sourceIds||[a.sourceId]).includes(pid))&&(!provider||a.platform===provider)
    &&(!plan||(a.plan||"未标注")===plan)&&[a.name,a.id,...a.groups].some(v=>String(v).toLowerCase().includes(term)));
  host.innerHTML=poolReport(rows,state.data.sources.filter(s=>!pid||s.id===pid));
}
let poolVisible=[];
function poolReport(rows,sources){
  poolVisible=rows;
  const notes=sources.map(s=>esc(s.name)+" · "+(s.updated_at?"快照 "+esc(poolTime(s.updated_at)):"等待首次快照")
    +(s.enabled?"":" · 已暂停")+(s.error?" · "+esc(s.error):"")).join("<br>")||"尚未配置接入来源";
  const complete=sources.some(s=>s.updated_at);
  const counts=new Map();
  for(const a of rows){const plan=a.plan||"未标注";counts.set(plan,(counts.get(plan)||0)+1);}
  const figures=[["接入账号",rows.length],["开启调度",rows.filter(a=>a.schedulable).length],
    ["已标注档位",rows.filter(a=>a.plan).length],["有额度数据",rows.filter(a=>a.windows.length||Object.keys(a.limits).length).length]];
  const totals='<section class="panel month-summary">'+figures.map(([label,n])=>'<div><small>'+label+'</small><b>'+(complete?fmt(n):"—")+'</b></div>').join("")+'</section>';
  const tiers=Array.from(counts).sort((a,b)=>b[1]-a[1]).map(([label,n])=>'<span>'+esc(label)+' <b>'+fmt(n)+'</b></span>').join("");
  const body=table(["名称 / ID","平台 / 类型","档位","额度快照","并发上限","状态 / 调度","分组"],rows.map((a,i)=>[
    button(a.name,"poolDetail",i,"link")+'<small class="sub"> #'+esc((a.accountIds||[a.id]).join(", #"))+(a.duplicateCount>1?' · '+fmt(a.duplicateCount)+' 个来源实例':'')+'</small>',
    esc(a.platform)+" / "+esc(poolKinds[a.type]||a.type),esc(a.plan||"未标注"),poolQuota(a),
    fmt(a.concurrency),esc(poolStatuses[a.status]||a.status)+" / "+(a.schedulable?"开":"关"),esc(a.groups.join("、")||"—")]));
  return totals+(tiers?'<div class="pool-tiers"><strong>档位分布</strong>'+tiers+'</div>':"")
    +panel("账号明细",body,"","tablepanel")+'<p class="sub pool-stamps">'+notes+' · 北京时间</p>';
}
function showPoolAccount(i){
  const a=poolVisible[i];if(!a)return;
  const instances=(a.instances||[]).map(item=>esc(item.source)+" / #"+esc(item.account_id)).join("<br>");
  const facts=[["来源 / 账号 ID",instances||esc(a.source)+" / #"+esc(a.id)],["订阅档位",esc(a.plan||"未标注")],
    ["订阅到期",esc(poolTime(a.subscription_end))],["账号到期",esc(poolTime(a.expires_at))],["并发上限",fmt(a.concurrency)],
    ["分组",esc(a.groups.join("、")||"—")]];
  for(const [key,label] of Object.entries(poolMoneyLabels))if(a.limits[key])facts.push([label+" USD",usd(a.limits[key])]);
  if(a.limits.total)facts.push(["累计已用 / 剩余 USD",usd(a.limits.used)+" / "+usd(Math.max(0,a.limits.total-a.limits.used))]);
  const windows=a.windows.map(w=>[esc(w.label),poolPercent(w.used),poolPercent(Math.max(0,100-w.used)),esc(poolTime(w.sampled_at)),esc(poolTime(w.resets_at))]);
  drawer(a.name,table(["账号信息","值"],facts)+(windows.length?table(["额度窗口","已用","剩余","来源采样时间","重置时间"],windows):""));
}
