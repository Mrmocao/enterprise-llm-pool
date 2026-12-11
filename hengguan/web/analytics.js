"use strict";

const metrics={cost:"使用金额",tokens:"Token 用量",requests:"请求数",active:"活跃人数"};
function exportLink(){
  if(!hasMenu("users"))return "";
  return '<a class="btn primary" href="/api/export.csv?'+esc(query().toString())+'">'+ic("download",15)+'导出 Key 明细</a>';
}
function filters(){
  const d=state.data;
  const range=d.date_range;
  const options=[...[7,14,30].map(n=>[n,"近 "+n+" 天"]),["custom","自定义日期"]];
  const limit=' required max="'+esc(range.today)+'"';
  const rangeControls='<form data-form="dateRange" class="date-range" aria-label="自定义日期范围" '+(range.custom?'':'hidden')+'>'
    +field("开始日期",input("start_day",range.start,"date",limit))
    +field("结束日期",input("end_day",range.end,"date",limit))
    +'<button type="submit" class="btn">查询</button></form>';
  return select("platform_id","来源平台",[["","全部平台"],...d.platforms.map(p=>[p.id,p.name])],state.platform_id)
    +select("studio","工作室",[["","全部工作室"],...d.studios.map(s=>[s||"__none__",s||"待分配"])],state.studio)
    +select("days","统计周期",options,range.custom?"custom":state.days)
    +rangeControls+exportLink();
}
function modelTable(models=[]){
  return table(["模型","请求数","Token","金额 USD"],models.map(r=>[esc(r.model),fmt(r.requests),tokenAmount(r.tokens),usd(r.cost)]));
}
function chartPoints(rows,key,width=90,height=28){
  const vals=rows.map(r=>num(r[key])),min=Math.min(...vals),max=Math.max(...vals);
  return vals.map((v,i)=>(i*width/(Math.max(1,vals.length-1)))+","+(height-(v-min)*height/(max-min||1))).join(" ");
}
function cards(){
  const d=state.data;
  return '<div class="metrics">'+Object.entries(metrics).map(([key,label],i)=>{
    const now=num(d.current[key]),prior=num(d.previous[key]);
    const delta=prior ? (now===prior?"持平":(now>prior?"+":"")+((now-prior)*100/prior).toFixed(1)+"%") : (now?"上期为零":"持平");
    const val=metricValue(key,now);
    return '<div class="metric '+(!i?'first':'')+'"><div class="metricTitle">'+ic(["wallet","layers","req","people"][i],15)+label+(!i?' · USD':'')+'</div><b title="'+val+'">'+val+'</b><div class="delta">较上期　'+delta+'</div><svg class="spark" viewBox="-2 -3 94 36" aria-hidden="true"><polyline fill="none" stroke="'+(!i?'var(--chart-color)':'var(--chart-previous)')+'" stroke-width="1.7" points="'+chartPoints(d.trend,key)+'"/></svg></div>';
  }).join("")+'</div>';
}
function trend(){
  const {trend:rows,prior_trend:prior}=state.data, k=state.measure;
  const display=(n)=>metricValue(k,n);
  const max=Math.max(1,...rows.map(v=>num(v[k])),...prior.map(v=>num(v[k])));
  const x=i=>55+i*515/Math.max(1,rows.length-1), y=v=>156-num(v)*128/max;
  const path=items=>items.map((v,i)=>(i?"L":"M")+x(i)+" "+y(v[k])).join(" ");
  const grid=[0,1,2,3].map(i=>'<path d="M55 '+y(max*i/3)+'H570" stroke="var(--line)" stroke-dasharray="3 4"/><text x="50" y="'+(3+y(max*i/3))+'" text-anchor="end">'+display(max*i/3)+'</text>').join("");
  const hits=rows.map((r,i)=>'<circle cx="'+x(i)+'" cy="'+y(r[k])+'" r="3" fill="white" stroke="var(--chart-color)"/><circle role="button" tabindex="0" aria-label="'+esc(r.day+" "+display(r[k]))+'" data-action="day" data-value="'+i+'" cx="'+x(i)+'" cy="'+y(r[k])+'" r="11" fill="transparent" class="hit"><title>'+esc(r.day+" · "+display(r[k]))+'</title></circle>'+((i%Math.ceil(rows.length/6)===0&&i<rows.length-2)||i===rows.length-1?'<text x="'+x(i)+'" y="180" text-anchor="middle">'+esc(r.day.slice(5))+'</text>':'')).join("");
  const body=rows.length?'<div class="chartNote"><span><i class="legend"></i>本期</span><span><i class="legend prev"></i>上期同期</span></div><svg class="plot" aria-label="每日用量" viewBox="0 0 600 190">'+grid+'<path d="'+path(rows)+' V156 H55Z" fill="var(--light)"/><path d="'+path(prior)+'" fill="none" stroke="var(--chart-previous)" stroke-width="2" stroke-dasharray="5 5"/><path d="'+path(rows)+'" fill="none" stroke="var(--chart-color)" stroke-width="2.6"/>'+hits+'</svg><div class="chartfoot">选择日期查看模型用量<span>'+esc(rows[0].day)+' — '+esc(rows.at(-1).day)+'</span></div>':empty();
  return panel("用量趋势",body,segments({cost:"金额",tokens:"Token",requests:"请求"},k,"measure"),"trend-panel");
}
function rankings(){
  const d=state.data, ranks=(state.rank==="studio"?d.studio_rank:d.group_rank);
  const list=ranks.map((r,i)=>'<div class="rankrow"><div class="line"><span class="seq">'+String(i+1).padStart(2,"0")+'</span><strong>'+esc(r.name||"待分配")+'</strong><b>'+usd(r.cost)+'</b><span class="share">'+pct(r.cost,d.current.cost)+'</span></div><div class="track"><span style="width:'+pct(r.cost,ranks[0].cost)+';background:var(--chart-color)"></span></div></div>').join("");
  const body=list?'<div class="rankings-scroll" tabindex="0" role="region" aria-label="费用分布明细">'+list+'</div>':empty();
  return panel("费用分布",body,segments({studio:"工作室",group:"分组"},state.rank,"rank"),"rankings-panel");
}
function trendsAndRankings(){
  return cards()+'<div class="cols">'+trend()+rankings()+'</div>';
}
function overview(){
  const users=state.data.employee_rank;
  return heading("查看模型池的用量变化与费用分布。",filters())+trendsAndRankings()+panel("用户费用排行",table(["员工","工号","工作室","请求数","Token","金额 USD"],users.map(e=>[esc(e.name),esc(e.emp_no),esc(e.studio||"待分配"),fmt(e.requests),tokenAmount(e.tokens),usd(e.cost)])),hasMenu("users")?'<a class="link" href="#users">查看全部 ›</a>':"","tablepanel");
}
function usage(){
  const d=state.data, map=new Map(d.heat.map(r=>[r.weekday+"-"+r.hour,r]));
  const max=Math.max(1,...d.heat.map(r=>num(r.requests)));let cells='<span></span>';
  for(let h=0;h<24;h++)cells+='<span>'+(h%3===0?h:'')+'</span>';
  [..."一二三四五六日"].forEach((day,i)=>{
    cells+='<span>周'+day+'</span>';
    for(let h=0;h<24;h++){
      const key=i+"-"+h, n=map.get(key)?.requests||0;
      cells+='<button style="background:rgba(var(--chart-rgb),'+(.06+.85*n/max)+')" data-action="hour" data-value="'+key+'" aria-label="周'+day+' '+h+' 点 '+fmt(n)+' 次" title="'+fmt(n)+' 次"></button>';
    }
  });
  return heading("按调用发生的星期与小时核对模型分布。",filters())+trendsAndRankings()+monitorPanel()+panel("一周使用时段",'<div class="heatwrap"><div class="heat">'+cells+'</div></div><div class="footer">颜色越深，请求越集中。选择时段可查看模型分布。</div>','<small>请求数 · 北京时间</small>')+panel("模型用量",modelTable(d.models),"","tablepanel");
}
function monthly(){
  const d=state.data,m=d.monthly,months=[...new Set([...(d.months||[]),...(m?.month?[m.month]:[])])];
  const download=m?.month?'<a class="btn primary" href="/api/monthly.csv?month='+encodeURIComponent(m.month)+'">'+ic("download",15)+'下载月报</a>':'';
  const head=heading("按北京时间自然月统计。选择员工可核对当月每把 Key 的用量。",select("month","报告月份",months.map(t=>[t,t]),m?.month)+download);
  if(!m) return head+panel("月度概览",empty("尚无已采集的月份"));
  const studios=m.studios.map((r,i)=>'<button class="month-studio" data-action="monthStudio" data-value="'+i+'" aria-pressed="'+(state.monthStudio===r.studio)+'"><span>'+esc(r.studio||"无工作室")+' <small>'+fmt(r.active)+' 人</small></span><b>'+tokenAmount(r.tokens)+'</b><div class="month-meter"><i style="width:'+pct(r.tokens,m.tokens)+'"></i></div><small>'+pct(r.tokens,m.tokens)+'</small></button>').join("");
  const employees=m.employees.filter(e=>(state.includeInactive || e.requests>0) && (state.monthStudio===null||e.studio===state.monthStudio));
  const rows=employees.map(e=>[button(e.name,"monthPerson",e.emp_no,"link")+'<small>'+esc(e.emp_no)+'</small>',
    esc(e.studio||"无工作室"),tokenAmount(e.tokens),fmt(e.requests),pct(e.tokens,m.tokens)]);
  const detailActions=button(state.includeInactive?"仅看有调用员工":"含零调用员工","monthInactive","","link")
    +(state.monthStudio===null?"":button("查看全部","monthAll","","link"));
  const summary='<section class="panel month-summary"><div><small>'+esc(m.month)+' · 月度 Token 总量</small><strong>'+tokenAmount(m.tokens)+'</strong></div>'
    +'<div><small>请求次数</small><b>'+fmt(m.requests)+'</b></div><div><small>已归属使用人数</small><b>'+fmt(m.active)+'</b></div>'
    +'<div><small>最高用量模型</small><b>'+esc(m.top_model)+'</b><small>'+num(m.top_percent).toFixed(1)+'%</small></div>'
    +'<div><small>数据覆盖 · 北京时间</small><b>'+esc(m.coverage)+'</b><small>'+(m.last_usage?"最近调用 "+esc(m.last_usage.replace("T"," ")):"")+'</small></div></section>';
  const unknown=m.unknown_keys.length?'<div class="fstrip"><strong>待归属</strong>'+tokenAmount(m.unknown_tokens)+' Token '
    +button("查看当月 Key","monthUnknown","","link")+'</div>':"";
  return head+summary+unknown+'<div class="month-layout">'+panel("工作室分布",studios||empty(),'<small>按 Token 排序</small>')
    +panel("员工明细",table(["员工 / 工号","工作室","Token","请求次数","全月占比"],rows),detailActions,"month-staff tablepanel")+'</div>';
}
function monthKeyDetail(label,keys){
  const names=new Map(state.data.platforms.map(p=>[p.id,p.name]));
  const rows=keys.map(k=>[esc(names.get(k.platform_id)||k.platform_id)+'<small> · 账号 #'+esc(k.user_id)+'</small>',
    esc(k.key_name),esc(k.key_id),fmt(k.requests),tokenAmount(k.tokens),usd(k.cost)]);
  drawer(state.data.monthly.month+" · "+label,table(["平台 / 账号","Key 名称","Key ID","请求数","Token","费用 USD"],rows));
}
function employeeGroups(){
  const owners=new Map();
  (state.data.keys||[]).forEach((r,index)=>{
    const account=JSON.stringify([r.platform_id,r.user_id_text??r.user_id]),emp=r.emp_no||account;
    if(!owners.has(emp))owners.set(emp,{id:emp,name:r.name||"待识别账号",emp_no:r.emp_no,studio:r.studio,accounts:new Map(),cost:0,tokens:0,requests:0,short:shortMetric(),shortKeys:new Set()});
    const owner=owners.get(emp);
    if(!owner.accounts.has(account))owner.accounts.set(account,{id:account,label:(r.platform_name||r.platform_id)+" · "+(r.user_id_text??r.user_id),keys:[],cost:0,tokens:0,requests:0,short:shortMetric(),shortKeys:new Set()});
    const a=owner.accounts.get(account);a.keys.push({...r,index});
    for(const key of ["cost","tokens","requests"]){owner[key]+=num(r[key]);a[key]+=num(r[key]);}
    const shortKey=JSON.stringify([r.platform_id,r.user_id_text??r.user_id,r.key_id_text??r.key_id]);
    if(!a.shortKeys.has(shortKey)){a.shortKeys.add(shortKey);addShort(a.short,r.short_window);}
    if(!owner.shortKeys.has(shortKey)){owner.shortKeys.add(shortKey);addShort(owner.short,r.short_window);}
  });
  return [...owners.values()];
}
function shortMetric(){return {requests:0,rpm:0,avg_ms:0,p95_ms:0,estimated:0,level:"",duration_requests:0};}
function addShort(total,value){
  if(!value)return;
  total.requests+=num(value.requests);total.rpm=total.requests/5;total.estimated+=num(value.estimated);
  total.p95_ms=Math.max(total.p95_ms,num(value.p95_ms));
  const durationCount=num(value.duration_count);
  if(durationCount>0){total.avg_ms=(total.avg_ms*total.duration_requests+num(value.avg_ms)*durationCount)/(total.duration_requests+durationCount);total.duration_requests+=durationCount;}
  if(value.level==="danger"||total.level!=="danger"&&value.level==="warn")total.level=value.level;
}
function shortValue(value,kind){
  const level=value.level?" signal-"+value.level:"";
  if(kind==="requests")return '<span class="signal'+level+'" title="最近 5 分钟完成请求数">'+fmt(value.requests)+'<small>次</small></span>';
  if(kind==="avg")return '<span class="signal" title="最近 5 分钟有耗时记录请求的平均耗时">'+(num(value.avg_ms)?(num(value.avg_ms)>=1000?(num(value.avg_ms)/1000).toFixed(1)+'s':fmt(value.avg_ms)+'ms'):"—")+'</span>';
  if(kind==="concurrency")return '<span class="signal'+level+'" title="按请求耗时估算的 5 分钟平均并发">'+num(value.estimated).toFixed(2)+'<small>并发</small></span>';
  const p95=num(value.p95_ms),cls=p95>=60000?" signal-danger":p95>=30000?" signal-warn":"";
  return '<span class="signal'+cls+'" title="最近 5 分钟请求耗时 P95">'+(p95?(p95>=1000?(p95/1000).toFixed(1)+'s':'<1s'):"—")+'<small>P95</small></span>';
}
let quickBindingContext=null;
function unboundIdentityCatalog(roster){
  const bound=new Set(roster.bindings.map(bindingKey));
  return [...roster.accounts.map(r=>({...r,kind:"account"})),...roster.keys.map(r=>({...r,kind:"key"}))]
    .filter(identity=>!bound.has(bindingKey(identity)));
}
function unassignedGroups(){
  return employeeGroups().filter(group=>!group.emp_no);
}
function quickBindingIdentities(group,roster){
  const sources=new Set();
  for(const account of group.accounts.values()) for(const row of account.keys){
    const kind=row.key_id==null?"account":"key";
    const sourceId=kind==="account"?row.user_id_text:row.key_id_text;
    if(sourceId==null)continue;
    sources.add(bindingKey({platform_id:row.platform_id,kind,source_id_text:sourceId}));
  }
  return unboundIdentityCatalog(roster).filter(identity=>sources.has(bindingKey(identity)));
}
function quickBindingForm(mode,sourceIndex=0){
  const ctx=quickBindingContext;
  if(!ctx?.identities?.length)return empty("没有可绑定的来源账号或 API Key。");
  const identities=ctx.identities.map((identity,index)=>[index,
    (ctx.roster.platform_names[identity.platform_id]||identity.platform_id)+" · "+
    (identity.kind==="account"?"平台账号":"API Key")+" "+identity.source_id_text+" · "+identity.name]);
  const source=field("待绑定来源",select("sourceIndex","待绑定来源",identities,sourceIndex));
  const modes=segments({existing:"选择已有员工",new:"手动新增员工"},mode,"quickBindingMode");
  if(mode==="new")return modes+'<form data-form="quickEmployeeBinding" class="formgrid">'+source+
    field("工号",input("emp_no","","text","required maxlength=60"))+field("姓名",input("name","","text","required maxlength=120"))+
    field("工作室",input("studio","","text","required maxlength=100"))+"<p class=\"hint\">保存后会新增员工，并将所选来源身份绑定到该员工。</p>"+
    '<p class="error form-error" role="alert"></p><button class="btn primary">录入并绑定</button></form>';
  return modes+'<form data-form="quickBinding" class="formgrid">'+source+
    field("归属员工",select("emp_no","归属员工",[["","请选择员工"],...(ctx.roster.employees||[]).map(e=>[e.emp_no,e.emp_no+" · "+e.name+" · "+(e.studio||"待分配")])]))+
    '<p class="hint">绑定后该来源的历史和后续用量会归入所选员工。Key 绑定优先于平台账号绑定。</p>'+
    '<p class="error form-error" role="alert"></p><button class="btn primary">保存绑定</button></form>';
}
async function openQuickBinding(groupId,mode="existing"){
  const group=unassignedGroups().find(item=>item.id===groupId);
  if(!group){notice("未找到未识别条目，请刷新页面");return;}
  const roster=await api("roster");
  quickBindingContext={group,roster,identities:quickBindingIdentities(group,roster)};
  drawer(mode==="new"?"录入并绑定工作室":"绑定未识别身份",quickBindingForm(mode));
}
async function openManualEmployeeBinding(){
  const roster=await api("roster");
  quickBindingContext={roster,identities:unboundIdentityCatalog(roster)};
  drawer("新增员工并绑定工作室",quickBindingForm("new"));
}
function unassignedPicker(){
  const groups=unassignedGroups();
  if(!groups.length)return empty("当前周期没有未识别的账号或 API Key。");
  return '<div class="stack">'+groups.map(group=>'<article class="rowitem"><div class="pair"><div><strong>'+esc(group.name||"未识别账号")+'</strong><p class="sub">'+fmt(group.requests)+' 次调用 · '+tokenAmount(group.tokens)+' Token</p></div>'+usd(group.cost)+'</div><div class="btns block-note">'+button("绑定员工","unassignedBind",group.id)+button("录入工作室","unassignedNew",group.id,"link")+'</div></article>').join("")+'</div>';
}
function treeHtml(){
  const rows=[],q=state.search.toLowerCase().trim();
  const match=x=>String(x??"").toLowerCase().includes(q);
  const ordered=employeeGroups().sort((a,b)=>b[state.sort]-a[state.sort]);
  for(const e of ordered){
    const ownerMatch=!q||match(e.name)||match(e.emp_no);
    const accounts=[...e.accounts.values()].filter(a=>ownerMatch||a.keys.some(k=>match(k.key_name)||match(k.key_id)));
    if(!accounts.length)continue;
    const firstKey=accounts[0].keys[0];
    const open=state.opened.has("e"+e.id)||!!q;
    const unassignedAction=e.emp_no||!hasMenu("roster")?"":button("绑定工作室","unassignedBind",e.id,"link");
    rows.push([button((open?"▾ ":"▸ ")+e.name,"toggleNode","e"+e.id,"branch")+'<small class="sub">'+esc(e.emp_no)+'</small>'+trendIcon(firstKey.index,"employee",e.name)+unassignedAction,esc(e.emp_no?e.studio||"待分配":"待识别"),shortValue(e.short,"requests"),shortValue(e.short,"avg"),shortValue(e.short,"concurrency"),shortValue(e.short,"p95"),fmt(e.requests),tokenAmount(e.tokens),usd(e.cost)]);
    if(!open)continue;
    for(const a of accounts){
      const expanded=state.opened.has("a"+a.id)||!!q;
      rows.push([button((expanded?"▾ ":"▸ ")+a.label,"toggleNode","a"+a.id,"branch account")+trendIcon(a.keys[0].index,"account",a.label),"平台账号",shortValue(a.short,"requests"),shortValue(a.short,"avg"),shortValue(a.short,"concurrency"),shortValue(a.short,"p95"),fmt(a.requests),tokenAmount(a.tokens),usd(a.cost)]);
      if(expanded) for(const r of a.keys.filter(k=>ownerMatch||match(k.key_name)||match(k.key_id)))rows.push([button(r.key_name||("Key "+r.key_id),"keyDetail",r.index,"branch leaf")+trendIcon(r.index,"key",r.key_name),esc(r.group_name||"—"),shortValue(r.short_window||shortMetric(),"requests"),shortValue(r.short_window||shortMetric(),"avg"),shortValue(r.short_window||shortMetric(),"concurrency"),shortValue(r.short_window||shortMetric(),"p95"),fmt(r.requests),tokenAmount(r.tokens),usd(r.cost)]);
    }
  }
  return table(["员工 / 平台账号 / Key","工作室 / 分组","近 5 分钟请求数","平均耗时","估算平均并发","P95 耗时","请求数","Token","金额 USD"],rows);
}
function users(){
  const actions=hasMenu("roster")?button("新增员工并绑定","manualEmployeeBinding","","btn primary")+button("处理未识别","unassignedPicker","","btn"):"";
  return heading("点击名称旁的「查看折线图」，可按天或小时核对消耗。",filters()+actions)+monitorPanel()+panel("员工与调用身份",'<div class="tools">'+input("search",state.search,"search",'aria-label="搜索员工或 Key" placeholder="搜索姓名、工号或 Key"')+select("sort","排序指标",[["cost","按费用排序"],["requests","按请求排序"],["tokens","按 Token 排序"]],state.sort)+'</div><div id="tree">'+treeHtml()+'</div>',"", "tablepanel");
}
async function analyticsAction(action,value){
  switch(action){
    case "quickBindingMode":{
      const index=$("#inside select[name=sourceIndex]").value;
      drawer("绑定工作室",quickBindingForm(value,index));return true;}
    case "manualEmployeeBinding":await openManualEmployeeBinding();return true;
    case "unassignedPicker":drawer("处理未识别身份",unassignedPicker());return true;
    case "unassignedBind":await openQuickBinding(value,"existing");return true;
    case "unassignedNew":await openQuickBinding(value,"new");return true;
    case "measure":case "rank":state[action]=value;render();return true;
    case "day":{
      const seq=state.seq,row=state.data.trend[Number(value)];
      const params=new URLSearchParams({day:row.day,platform_id:state.platform_id,studio:state.studio});
      const models=row.models??await api("dashboard/day-models?"+params);
      if(seq===state.seq)drawer(row.day+" · 模型用量",modelTable(models));
      return true;
    }
    case "hour":{const [d,h]=value.split("-").map(Number),r=state.data.heat.find(x=>x.weekday==d&&x.hour==h);drawer("周"+"一二三四五六日"[d]+" "+h+":00 · 模型用量",modelTable(r?.models));return true;}
    case "monthStudio":state.monthStudio=state.data.monthly.studios[Number(value)].studio;render();return true;
    case "monthPerson":{const p=state.data.monthly.employees.find(p=>p.emp_no===value);monthKeyDetail(p.name+" · "+p.emp_no,p.keys);return true;}
    case "monthUnknown":monthKeyDetail("待归属",state.data.monthly.unknown_keys);return true;
    case "monthInactive":state.includeInactive=!state.includeInactive;render();return true;
    case "monthAll":state.monthStudio=null;render();return true;
    case "toggleNode":if(state.opened.has(value))state.opened.delete(value);else state.opened.add(value);$("#tree").innerHTML=treeHtml();return true;
    case "keyDetail":{
      const r=state.data.keys[Number(value)], seq=state.seq;
      const params=query();
      params.set("platform_id",r.platform_id);
      if(r.user_id!=null)params.set("user_id",r.user_id);
      if(r.key_id!=null)params.set("key_id",r.key_id);
      if(!r.null_group)params.set("group_name",r.group_name);
      const hours=r.recent_hours??await api("dashboard/key-hours?"+params);
      if(seq===state.seq){const live=r.short_window||shortMetric();drawer(r.key_name||("Key "+r.key_id),'<p class="sub">'+esc(r.platform_name||r.platform_id)+' · Key ID '+esc(r.key_id)+'</p><section class="short-detail"><h3>最近 5 分钟</h3><div class="short-grid"><div><small>完成请求</small>'+shortValue(live,"requests")+'</div><div><small>平均耗时</small><b>'+esc(live.avg_ms?fmt(live.avg_ms)+" ms":"—")+'</b></div><div><small>估算平均并发</small>'+shortValue(live,"concurrency")+'</div><div><small>P95 耗时</small>'+shortValue(live,"p95")+'</div></div><p class="hint">按完成时间落在最近 5 分钟的请求计算。并发按请求耗时区间与窗口的重叠时长估算。</p></section><h3>最近五个活跃小时</h3>'+table(["北京时间","请求数","Token","金额 USD"],hours.map(h=>[esc(h.hour),fmt(h.requests),tokenAmount(h.tokens),usd(h.cost)])));}
      return true;
    }
  }
  return false;
}
