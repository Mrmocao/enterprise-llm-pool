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
  return '<div class="filterbar">'+
    select("platform_id","来源平台",[["","全部平台"],...d.platforms.map(p=>[p.id,p.name])],state.platform_id)
    +select("studio","工作室",[["","全部工作室"],...d.studios.map(s=>[s||"__none__",s||"待分配"])],state.studio)
    +select("days","统计周期",options,range.custom?"custom":state.days)
    +rangeControls+exportLink()+'</div>';
}
function modelTable(models=[]){
  return table(["模型","请求数","Token","金额 USD"],models.map(r=>[esc(r.model),fmt(r.requests),tokenAmount(r.tokens),usd(r.cost)]));
}
function chartPoints(rows,key,width=90,height=28){
  const vals=rows.map(r=>num(r[key])),min=Math.min(...vals),max=Math.max(...vals);
  return vals.map((v,i)=>(i*width/(Math.max(1,vals.length-1)))+","+(height-(v-min)*height/(max-min||1))).join(" ");
}
function comparison(current,previous){
  if(current===previous)return "持平";
  if(!previous)return "上期为零";
  const change=(current-previous)*100/Math.abs(previous);
  return (change>0?"↑ ":"↓ ")+(Math.abs(change)<.1?"<0.1":Math.abs(change).toFixed(1))+"%";
}
function cards(){
  const d=state.data;
  return '<div class="metrics dashboard-metrics">'+Object.entries(metrics).map(([key,label],i)=>{
    const now=num(d.current[key]),prior=num(d.previous[key]);
    return '<button type="button" class="metric" data-action="measure" data-value="'+key+'" aria-pressed="'+(key===state.measure)+'">'+
      '<span class="metricTitle">'+ic(["wallet","layers","req","people"][i],15)+label+(!i?' · USD':'')+'</span>'+
      '<b>'+metricValue(key,now)+'</b><span class="delta">较上期　'+comparison(now,prior)+'</span>'+
      '<svg class="spark" viewBox="-2 -3 94 36" aria-hidden="true"><polyline fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round" points="'+chartPoints(d.trend,key)+'"/></svg></button>';
  }).join("")+'</div>';
}
function trend(){
  const {trend:rows,prior_trend:prior}=state.data,k=state.measure;
  const peak=rows.reduce((best,r,i)=>num(r[k])>num(rows[best][k])?i:best,0);
  const max=Math.max(0,...rows.concat(prior).map(r=>num(r[k])));
  const title=metrics[k]+"趋势";
  if(!rows.length||!max)return panel(title,empty("本期与上期均无"+metrics[k]),"","trend-panel");
  const peakLink=num(rows[peak][k])>0?button("峰值 "+rows[peak].day.slice(5)+" · "+metricValue(k,rows[peak][k]),"day",peak,"link peak-link"):"";
  return panel(title,'<div class="chartNote"><span><i class="legend"></i>本期</span><span><i class="legend prev"></i>上期</span></div>'+
    '<div class="daily-stage"><svg class="plot trend-chart" aria-label="'+title+'"></svg><div class="monitor-tip" role="tooltip" hidden></div></div>'+
    '<div class="chartfoot"><span>本期 '+esc(rows[0].day)+' 至 '+esc(rows.at(-1).day)+'</span><span>上期 '+esc(prior[0].day)+' 至 '+esc(prior.at(-1).day)+'</span></div>',peakLink,"trend-panel");
}

// Keep SVG units in CSS pixels, including on narrow screens.
const dailyResize=new ResizeObserver(entries=>{
  for(const {target,contentRect} of entries){
    if(target.isConnected && contentRect.width && contentRect.height)drawDaily(target,contentRect.width,contentRect.height);
  }
});
function observeDaily(){
  dailyResize.disconnect();
  const stage=$(".daily-stage");
  if(stage)dailyResize.observe(stage);
}
function drawDaily(stage,width,height){
  const {trend:rows,prior_trend:prior}=state.data,k=state.measure;
  const old=stage.querySelector("svg"),svg=old.cloneNode(false),tip=stage.querySelector(".monitor-tip");
  old.replaceWith(svg);
  tip.hidden=true;
  const max=Math.max(...rows.concat(prior).map(r=>num(r[k])));
  const unit=10**Math.floor(Math.log10(max/4));
  const step=Math.max(k==="cost"?0:1,Math.ceil(max/4/unit)*unit);
  const axis=new Intl.NumberFormat("zh-CN",{notation:"compact",maximumFractionDigits:2});
  const ticks=Array.from({length:5},(_,i)=>(k==="cost"?"$":"")+axis.format(step*i));
  const left=Math.max(...ticks.map(t=>t.length))*7+20,right=width-20,bottom=height-27;
  const x=i=>rows.length===1?(left+right)/2:left+i*(right-left)/(rows.length-1);
  const y=r=>bottom-num(r[k])*(bottom-15)/(step*4);
  const path=list=>list.map((r,i)=>(i?"L":"M")+x(i)+" "+y(r)).join("");
  const grid=ticks.map((t,i)=>{
    const pos=bottom-i*(bottom-15)/4;
    return '<path d="M'+left+' '+pos+'H'+right+'" stroke="var(--line)" stroke-dasharray="3 4"/><text x="'+(left-8)+'" y="'+(pos+4)+'" text-anchor="end">'+t+'</text>';
  }).join("");
  const last=rows.length-1,interval=Math.max(1,Math.ceil(last*65/(right-left)));
  const labels=rows.map((r,i)=>i===last||(!(i%interval)&&last-i>=interval)?
    '<text x="'+x(i)+'" y="'+(height-5)+'" text-anchor="middle">'+esc(r.day.slice(5))+'</text>':"").join("");
  const dots=rows.length>32?"":rows.map((r,i)=>'<circle cx="'+x(i)+'" cy="'+y(r)+'" r="3.3" fill="white" stroke="var(--accent)" stroke-width="2"/>').join("");
  const hits=rows.map((r,i)=>{
    const start=i?(x(i-1)+x(i))/2:left-6,end=i<last?(x(i)+x(i+1))/2:right+6;
    return '<rect class="hit" role="button" tabindex="'+(i?-1:0)+'" data-action="day" data-value="'+i+'" aria-label="'+
      esc(r.day+" "+metricValue(k,r[k])+"，上期 "+prior[i].day+" "+metricValue(k,prior[i][k])+"，模型明细")+
      '" x="'+start+'" y="4" width="'+(end-start)+'" height="'+bottom+'" fill="transparent"/>';
  }).join("");
  svg.innerHTML='<defs><linearGradient id="trend-fill" x2="0" y2="1"><stop stop-color="var(--accent)" stop-opacity=".20"/><stop offset="1" stop-color="var(--accent)" stop-opacity=".015"/></linearGradient></defs>'+
    grid+labels+'<path fill="url(#trend-fill)" d="'+path(rows)+'V'+bottom+'H'+x(0)+'Z"/>'+
    '<path d="'+path(prior)+'" fill="none" stroke="var(--chart-previous)" stroke-width="2" stroke-dasharray="5 5"/>'+
    (last?"":'<circle cx="'+x(0)+'" cy="'+y(prior[0])+'" r="4" fill="var(--chart-previous)"/>')+
    '<path d="'+path(rows)+'" fill="none" stroke="var(--accent)" stroke-width="2.5" stroke-linejoin="round"/>'+dots+
    '<g class="monitor-cursor" visibility="hidden"><line y1="5" y2="'+bottom+'"/><circle r="5"/></g>'+hits;
  const cursor=svg.querySelector("g"),dot=cursor.querySelector("circle");
  function hide(){tip.hidden=true;cursor.setAttribute("visibility","hidden");}
  function show(event){
    if(!event.target.matches(".hit"))return hide();
    const i=Number(event.target.dataset.value),r=rows[i],p=prior[i];
    cursor.setAttribute("visibility","visible");
    cursor.setAttribute("transform","translate("+x(i)+" 0)");
    dot.setAttribute("cy",y(r));
    tip.innerHTML='<header><b>'+metrics[k]+'</b>'+comparison(num(r[k]),num(p[k]))+'</header>'+
      [r,p].map((a,j)=>'<div class="tip-row"><span>'+(j?"上期 ":"本期 ")+esc(a.day)+'</span><b>'+metricValue(k,a[k])+'</b></div>').join("");
    tip.hidden=false;
    tip.style.left=Math.max(0,x(i)+tip.offsetWidth+10<width?x(i)+10:x(i)-tip.offsetWidth-10)+"px";
    tip.style.top=(y(r)>height/2?4:Math.max(0,bottom-tip.offsetHeight))+"px";
  }
  svg.onpointerover=show;
  svg.addEventListener('focusin',show);
  svg.onpointerleave=hide;
  svg.addEventListener('focusout',hide);
  svg.onkeydown=e=>{
    if(e.key==="Escape")return hide();
    const i=Number(e.target.dataset.value);
    const next={ArrowLeft:i-1,ArrowRight:i+1,Home:0,End:last}[e.key];
    if(next==null)return;
    e.preventDefault();
    if(next<0||next>last)return;
    e.target.tabIndex=-1;
    const hit=svg.querySelector('[data-value="'+next+'"]');
    hit.tabIndex=0;hit.focus();
  };
}
function rankings(){
  const d=state.data, ranks=(state.rank==="studio"?d.studio_rank:d.group_rank);
  const list=ranks.map((r,i)=>'<div class="rankrow"><div class="line"><span class="seq">'+String(i+1).padStart(2,"0")+'</span><strong>'+esc(r.name||"待分配")+'</strong><b>'+usd(r.cost)+'</b><span class="share">'+pct(r.cost,d.current.cost)+'</span></div><div class="track"><span style="width:'+pct(r.cost,d.current.cost)+';background:var(--chart-color)"></span></div></div>').join("");
  const body=list?'<div class="rankings-scroll" tabindex="0" role="region" aria-label="费用分布明细">'+list+'</div>':empty();
  return panel("费用分布",body,segments({studio:"工作室",group:"分组"},state.rank,"rank"),"rankings-panel");
}
function trendsAndRankings(){
  return cards()+'<div class="cols report-charts">'+trend()+rankings()+'</div>';
}
function reportRange(){
  const r=state.data.date_range;
  return r.start+" 至 "+r.end+" · 北京时间";
}
function overview(){
  const users=state.data.employee_rank;
  return heading(reportRange(),filters())+trendsAndRankings()+panel("用户费用排行",table(["员工","工号","工作室","请求数","Token","金额 USD"],users.map(e=>[esc(e.name),esc(e.emp_no),esc(e.studio||"待分配"),fmt(e.requests),tokenAmount(e.tokens),usd(e.cost)])),hasMenu("users")?'<a class="link" href="#users">查看全部 ›</a>':"","tablepanel employee-rank");
}
function usage(){
  const d=state.data, map=new Map(d.heat.map(r=>[r.weekday+"-"+r.hour,r]));
  const peak=d.heat.reduce((a,r)=>num(r.requests)>num(a?.requests)?r:a,null);
  const peakLink=peak?button("峰值 周"+"一二三四五六日"[peak.weekday]+" "+peak.hour+":00 · "+fmt(peak.requests)+" 次","hour",peak.weekday+"-"+peak.hour,"link peak-link"):"";
  const max=num(peak?.requests)||1;
  let cells='<span></span>';
  for(let h=0;h<24;h++)cells+='<span>'+(h%3===0?h:'')+'</span>';
  [..."一二三四五六日"].forEach((day,i)=>{
    cells+='<span>周'+day+'</span>';
    for(let h=0;h<24;h++){
      const key=i+"-"+h, n=map.get(key)?.requests||0;
      cells+='<button '+(n?'':'disabled ')+'style="background:rgba(9,127,113,'+(.05+.94*n/max)+')" data-action="hour" data-value="'+key+'" aria-label="周'+day+' '+h+' 点 '+fmt(n)+' 次" title="'+fmt(n)+' 次"></button>';
    }
  });
  const heat=panel("调用时段",peak?'<div class="heatwrap"><div class="heat">'+cells+'</div></div>'+
    '<div class="heat-scale">北京时间 · 同一星期与小时的累计请求数<span>0 <i></i> '+fmt(max)+'</span></div>':empty("本期暂无请求"),peakLink,"heat-panel");
  return heading(reportRange(),filters())+trendsAndRankings()+heat+monitorPanel()+panel("模型用量",modelTable(d.models),"","tablepanel");
}
function monthly(){
  const d=state.data,m=d.monthly,months=[...new Set([...(d.months||[]),...(m?.month?[m.month]:[])])];
  const download=m?.month?'<a class="btn primary" href="/api/monthly.csv?month='+encodeURIComponent(m.month)+'">'+ic("download",15)+'下载月报</a>':'';
  const head=heading("北京时间 · 自然月统计",select("month","报告月份",months.map(t=>[t,t]),m?.month)+download);
  if(!m) return head+panel("月度概览",empty("尚无已采集的月份"));
  const studios=m.studios.map((r,i)=>'<button class="month-studio" data-action="monthStudio" data-value="'+i+'" aria-pressed="'+(state.monthStudio===r.studio)+'"><span>'+esc(r.studio||"无工作室")+' <small>'+fmt(r.active)+' 人</small></span><b>'+tokenAmount(r.tokens)+'</b><div class="month-meter"><i style="width:'+pct(r.tokens,m.tokens)+'"></i></div><small>'+pct(r.tokens,m.tokens)+'</small></button>').join("");
  const summary='<section class="panel month-summary"><div><small>'+esc(m.month)+' · 月度 Token 总量</small><strong>'+tokenAmount(m.tokens)+'</strong></div>'
    +'<div><small>请求次数</small><b>'+fmt(m.requests)+'</b></div><div><small>已归属使用人数</small><b>'+fmt(m.active)+'</b></div>'
    +'<div><small>最高用量模型</small><b>'+esc(m.top_model)+'</b><small>'+num(m.top_percent).toFixed(1)+'%</small></div>'
    +'<div class="month-check"><small>数据覆盖 · 北京时间</small><progress max="'+Math.max(1,m.expected_days)+'" value="'+m.verified_days+'" aria-label="已核对天数"></progress><b>'+esc(m.coverage)+'</b><small>'+(m.last_usage?"最近调用 "+esc(m.last_usage.replace("T"," ")):"")+'</small></div></section>';
  const unknown=m.unknown_keys.length?'<div class="fstrip"><strong>待归属</strong>'+tokenAmount(m.unknown_tokens)+' Token '
    +button("查看当月 Key","monthUnknown","","link")+'</div>':"";
  return head+summary+unknown+'<div class="month-layout">'+panel("工作室分布",studios||empty(),'<small>按 Token 排序</small>')
    +monthStaff(m)+'</div>';
}
function refreshMonthStaff(){
  const m=state.data.monthly;
  document.querySelectorAll(".month-studio").forEach((b,i)=>b.setAttribute("aria-pressed",String(state.monthStudio===m.studios[i].studio)));
  $(".month-staff").outerHTML=monthStaff(m);
}
function monthStaff(m){
  const employees=m.employees.filter(e=>(state.includeInactive || e.requests>0) && (state.monthStudio===null||e.studio===state.monthStudio));
  const rows=employees.map(e=>[button(e.name,"monthPerson",e.emp_no,"link")+'<small>'+esc(e.emp_no)+'</small>',
    esc(e.studio||"无工作室"),tokenAmount(e.tokens),fmt(e.requests),pct(e.tokens,m.tokens)]);
  const detailActions=button(state.includeInactive?"仅看有调用员工":"含零调用员工","monthInactive","","link")
    +(state.monthStudio===null?"":button("查看全部","monthAll","","link"));
  return panel("员工明细 · "+(state.monthStudio===null?"全部工作室":state.monthStudio||"无工作室")+"（"+employees.length+"）",table(["员工 / 工号","工作室","Token","请求次数","全月占比"],rows),detailActions,"month-staff tablepanel");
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
    if(!owners.has(emp))owners.set(emp,{id:emp,name:r.name||"待识别账号",emp_no:r.emp_no,studio:r.studio,accounts:new Map(),cost:0,tokens:0,requests:0,short:r.short_window_employee||shortMetric()});
    const owner=owners.get(emp);
    if(!owner.accounts.has(account))owner.accounts.set(account,{id:account,label:(r.platform_name||r.platform_id)+" · "+(r.user_id_text??r.user_id),keys:[],cost:0,tokens:0,requests:0,short:r.short_window_account||shortMetric()});
    const a=owner.accounts.get(account);a.keys.push({...r,index});
    for(const key of ["cost","tokens","requests"]){owner[key]+=num(r[key]);a[key]+=num(r[key]);}
  });
  return [...owners.values()];
}
function shortMetric(){return {requests:0,rpm:0,avg_ms:0,p95_ms:0,estimated:0,peak_concurrency:0,peak_at:null,daily_peak_concurrency:0,daily_peak_at:null,level:"",duration_requests:0};}
function shortValue(value,kind){
  const level=value.level?" signal-"+value.level:"";
  if(kind==="requests")return '<span class="signal'+level+'" title="最近 5 分钟完成请求数">'+fmt(value.requests)+'<small>次</small></span>';
  if(kind==="avg")return '<span class="signal" title="最近 5 分钟有耗时记录请求的平均耗时">'+(num(value.avg_ms)?(num(value.avg_ms)>=1000?(num(value.avg_ms)/1000).toFixed(1)+'s':fmt(value.avg_ms)+'ms'):"—")+'</span>';
  if(kind==="concurrency"||kind==="dailyConcurrency"){
    const recent=kind==="concurrency";
    const peak=recent?value.peak_concurrency:value.daily_peak_concurrency;
    const at=recent?value.peak_at:value.daily_peak_at;
    const title=at?"首次达到峰值 · "+at.replace("T"," "):"未记录有效请求区间";
    return '<span class="signal" title="'+esc(title)+'">'+fmt(peak)+'</span>';
  }
  if(kind==="peakTime")return '<span class="peak-time">'+(value.daily_peak_at?esc(value.daily_peak_at.slice(11,19)):"—")+'</span>';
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
  const byPeak=state.sort==="peak_concurrency"||state.sort==="daily_peak_concurrency";
  const score=row=>byPeak?num((row.short||row.short_window)?.[state.sort]):row[state.sort];
  const descending=(a,b)=>score(b)-score(a);
  const ordered=employeeGroups().sort(descending);
  for(const e of ordered){
    const ownerMatch=!q||match(e.name)||match(e.emp_no);
    const accounts=[...e.accounts.values()].filter(a=>ownerMatch||a.keys.some(k=>match(k.key_name)||match(k.key_id)));
    if(!accounts.length)continue;
    if(byPeak){
      accounts.sort(descending);
      for(const account of accounts)account.keys.sort(descending);
    }
    const firstKey=accounts[0].keys[0];
    const open=state.opened.has("e"+e.id)||!!q;
    const unassignedAction=e.emp_no||!hasMenu("roster")?"":button("绑定工作室","unassignedBind",e.id,"link");
    rows.push([button((open?"▾ ":"▸ ")+e.name,"toggleNode","e"+e.id,"branch")+'<small class="sub">'+esc(e.emp_no)+'</small>'+trendIcon(firstKey.index,"employee",e.name)+unassignedAction,esc(e.emp_no?e.studio||"待分配":"待识别"),shortValue(e.short,"requests"),shortValue(e.short,"avg"),shortValue(e.short,"concurrency"),shortValue(e.short,"dailyConcurrency"),shortValue(e.short,"peakTime"),shortValue(e.short,"p95"),fmt(e.requests),tokenAmount(e.tokens),usd(e.cost)]);
    if(!open)continue;
    for(const a of accounts){
      const expanded=state.opened.has("a"+a.id)||!!q;
      rows.push([button((expanded?"▾ ":"▸ ")+a.label,"toggleNode","a"+a.id,"branch account")+trendIcon(a.keys[0].index,"account",a.label),"平台账号",shortValue(a.short,"requests"),shortValue(a.short,"avg"),shortValue(a.short,"concurrency"),shortValue(a.short,"dailyConcurrency"),shortValue(a.short,"peakTime"),shortValue(a.short,"p95"),fmt(a.requests),tokenAmount(a.tokens),usd(a.cost)]);
      if(expanded) for(const r of a.keys.filter(k=>ownerMatch||match(k.key_name)||match(k.key_id))){const live=r.short_window||shortMetric();rows.push([button(r.key_name||("Key "+r.key_id),"keyDetail",r.index,"branch leaf")+trendIcon(r.index,"key",r.key_name),esc(r.group_name||"—"),shortValue(live,"requests"),shortValue(live,"avg"),shortValue(live,"concurrency"),shortValue(live,"dailyConcurrency"),shortValue(live,"peakTime"),shortValue(live,"p95"),fmt(r.requests),tokenAmount(r.tokens),usd(r.cost)]);}
    }
  }
  return table(["员工 / 平台账号 / Key","工作室 / 分组","近 5 分钟请求数","平均耗时","近 5 分钟最高并发","当日最高并发","当日峰值时间","P95 耗时","请求数","Token","金额 USD"],rows);
}
function users(){
  const actions=hasMenu("roster")?button("新增员工并绑定","manualEmployeeBinding","","btn primary")+button("处理未识别","unassignedPicker","","btn"):"";
  return heading("北京时间 · 并发按已采集的完成日志和有效耗时回推，时间列为当日首次达峰时间。",filters()+actions)+monitorPanel()+panel("员工与调用身份",'<div class="tools">'+input("search",state.search,"search",'aria-label="搜索员工或 Key" placeholder="搜索姓名、工号或 Key"')+select("sort","排序指标",[["cost","按费用排序"],["requests","按请求排序"],["tokens","按 Token 排序"],["peak_concurrency","按近 5 分钟最高并发"],["daily_peak_concurrency","按当日最高并发"]],state.sort)+'</div><div id="tree">'+treeHtml()+'</div>',"", "tablepanel");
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
    case "measure":
      if(state.measure!==value){
        state.measure=value;
        document.querySelectorAll(".dashboard-metrics button").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.value===value)));
        $(".trend-panel").outerHTML=trend();
        observeDaily();
      }
      return true;
    case "rank":
      state.rank=value;
      $(".rankings-panel").outerHTML=rankings();
      $('.rankings-panel .on').focus({preventScroll:true});
      return true;
    case "day":{
      const seq=state.seq,row=state.data.trend[Number(value)];
      const params=new URLSearchParams({day:row.day,platform_id:state.platform_id,studio:state.studio});
      const title=row.day+" · 模型用量";
      if(row.models){drawer(title,modelTable(row.models));return true;}
      drawer(title,'<div id="day-loading" role="status">正在读取模型用量…</div>');
      const host=$("#day-loading");
      try{
        const models=await api("dashboard/day-models?"+params);
        if(seq===state.seq && host.isConnected && $("#dialog").open)host.innerHTML=modelTable(models);
      }catch(err){
        if(host.isConnected)host.innerHTML='<p class="error">'+esc(err.message)+'</p>'+button("重试","day",value);
      }
      return true;
    }
    case "hour":{const [d,h]=value.split("-").map(Number),r=state.data.heat.find(x=>x.weekday==d&&x.hour==h);drawer("周"+"一二三四五六日"[d]+" "+h+":00 · 模型用量",modelTable(r?.models));return true;}
    case "monthStudio":{
      const studio=state.data.monthly.studios[Number(value)].studio;
      state.monthStudio=state.monthStudio===studio?null:studio;
      refreshMonthStaff();
      if(matchMedia("(max-width:1050px)").matches)$(".month-staff").scrollIntoView({block:"start"});
      return true;
    }
    case "monthPerson":{const p=state.data.monthly.employees.find(p=>p.emp_no===value);monthKeyDetail(p.name+" · "+p.emp_no,p.keys);return true;}
    case "monthUnknown":monthKeyDetail("待归属",state.data.monthly.unknown_keys);return true;
    case "monthInactive":state.includeInactive=!state.includeInactive;refreshMonthStaff();return true;
    case "monthAll":state.monthStudio=null;refreshMonthStaff();return true;
    case "toggleNode":if(state.opened.has(value))state.opened.delete(value);else state.opened.add(value);$("#tree").innerHTML=treeHtml();return true;
    case "keyDetail":{
      const r=state.data.keys[Number(value)], seq=state.seq;
      const params=query();
      params.set("platform_id",r.platform_id);
      if(r.user_id!=null)params.set("user_id",r.user_id);
      if(r.key_id!=null)params.set("key_id",r.key_id);
      if(!r.null_group)params.set("group_name",r.group_name);
      const hours=r.recent_hours??await api("dashboard/key-hours?"+params);
      if(seq===state.seq){const live=r.short_window||shortMetric();drawer(r.key_name||("Key "+r.key_id),'<p class="sub">'+esc(r.platform_name||r.platform_id)+' · Key ID '+esc(r.key_id)+'</p><section class="short-detail"><h3>最近 5 分钟</h3><div class="short-grid"><div><small>完成请求</small>'+shortValue(live,"requests")+'</div><div><small>平均耗时</small><b>'+esc(live.avg_ms?fmt(live.avg_ms)+" ms":"—")+'</b></div><div><small>最高并发</small>'+shortValue(live,"concurrency")+'</div><div><small>P95 耗时</small>'+shortValue(live,"p95")+'</div></div><h3>当日 · 北京时间</h3><div class="short-grid"><div><small>最高并发</small>'+shortValue(live,"dailyConcurrency")+'</div><div><small>首次达峰</small>'+shortValue(live,"peakTime")+'</div></div><p class="hint">并发按已采集的有效请求区间重叠数统计。</p></section><h3>最近五个活跃小时</h3>'+table(["北京时间","请求数","Token","金额 USD"],hours.map(h=>[esc(h.hour),fmt(h.requests),tokenAmount(h.tokens),usd(h.cost)])));}
      return true;
    }
  }
  return false;
}
