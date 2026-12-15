"use strict";

// Numeric source IDs are always qualified by platform. Missing owners restrict
// the query to the unassigned portion of an account, including shared accounts.
function monitorTarget(row, level) {
  const params = row.emp_no ? {emp_no:row.emp_no} : {unassigned:"true"};
  const owner = row.emp_no ? row.name+" · "+row.emp_no : "待识别账号 #"+row.user_id;
  if (level==="employee" && row.emp_no) return {label:owner, params};
  params.platform_id=row.platform_id;
  if (row.user_id!=null) params.user_id=row.user_id;
  let label=owner+" / "+row.platform_name;
  if (level==="key") {
    if (row.key_id!=null) params.key_id=row.key_id;
    else params.without_key="true";
    params.group_name=row.group_name;
    label+=" / "+row.key_name+" #"+(row.key_id??"—")+(row.group_name?" · "+row.group_name:"");
  } else label+=" · 账号 #"+row.user_id;
  return {label,params};
}
const allUsage = {label:"当前筛选范围",params:{}};
const monitor = {target:allUsage,grain:"day",metric:"tokens",day:"",data:null,signature:"",sequence:0};
const chartMetrics={tokens:"Token",cost:"费用 USD",requests:"请求数"};
const coverageText={complete:"",partial:"本时段进行中",updating:"小时汇总更新中",unverified:"采集覆盖待核对",future:"尚未到达"};
function monitorLines(data) {
  const today=data.day===data.today;
  const main={label:today?"当天":"所选日",color:"var(--chart-color)",dash:"",point:p=>p};
  return data.compare ? [main,
    {label:today?"昨天":"前一日",color:"var(--chart-previous)",dash:"7 3",point:p=>p.yesterday},
    {label:"近7日均值",color:"var(--chart-average)",dash:"2 4",point:p=>p.average}] : [main];
}
function compareReading(line, row) {
  const p=line.point(row);
  if(p.status==="future")return "尚未到达";
  const value=pointValue(p);
  if(value===null)return "数据不足";
  return monitorValue(value)+(coverageText[p.status]?" · "+coverageText[p.status]:"");
}

function trendIcon(index,level,label) {
  return '<button type="button" class="trend-icon" data-action="identityTrend" data-level="'+level+'" data-value="'+index+'" title="查看折线图" aria-label="'+esc(label+" · 查看折线图")+'">'+ic("trend",16)+'<span>查看折线图</span></button>';
}
function monitorPanel() {
  return '<section class="panel usage-monitor" aria-label="消耗趋势"><div class="panelhead"><h2>分时用量与采集状态</h2>'
    +'<div class="monitor-tools">'+segments({day:"按天",hour:"按小时"},monitor.grain,"monitorGrain")
    +select("monitorMetric","趋势指标",Object.entries(chartMetrics),monitor.metric)+'</div></div>'
    +'<div id="monitor-body" aria-live="polite">正在读取小时汇总…</div></section>';
}
function monitorValue(v) {
  if(v===null) return "暂无已汇总数据";
  return metricValue(monitor.metric,v);
}
function pointValue(point) {
  return point?.values ? num(point.values[monitor.metric]) : null;
}
function pointDiff(i) {
  const data=monitor.data, curr=data.points[i], prev=i?data.points[i-1]:data.previous;
  if(curr.status!=="complete" || prev.status!=="complete") return null;
  return pointValue(curr)-pointValue(prev);
}
function pointLabel(point) {
  return monitor.grain==="hour"?point.at.slice(11):point.at.slice(5,10);
}
function pointInfo(i) {
  if(monitor.data.compare){
    const row=monitor.data.points[i];
    return pointLabel(row)+" · "+chartMetrics[monitor.metric]+" · "+monitorLines(monitor.data).map(l=>l.label+" "+compareReading(l,row)).join(" / ");
  }
  const point=monitor.data.points[i], diff=pointDiff(i);
  return point.at.replace("T"," ")+" · "+chartMetrics[monitor.metric]+" "+monitorValue(pointValue(point))
    +(diff===null?"":" · 较上一时段 "+(diff>0?"+":"")+monitorValue(diff))
    +(coverageText[point.status]?" · "+coverageText[point.status]:"");
}
function plotMonitor() {
  const host=$("#monitor-body"),data=monitor.data;
  if(!host || !data)return;
  const rows=data.points, vals=rows.map(pointValue), lines=monitorLines(data);
  const available=lines.flatMap(line=>rows.map(p=>pointValue(line.point(p)))).filter(v=>v!==null);
  const dates=monitor.grain==="hour"?'<label>日期 <input type="date" name="monitorDay" value="'+data.day+'" min="'+data.first+'" max="'+data.last+'"></label>':"";
  const meta='<div class="monitor-meta"><b>'+esc(monitor.target.label)+'</b>'+(monitor.target!==allUsage?button("查看全部","monitorReset","","link"):"")+dates+'</div>';
  if(!available.length){
    host.innerHTML=meta+empty("所选范围暂无可用汇总")+button("重新读取","monitorRetry");
    return;
  }
  const highest=Math.max(0,...available);
  const scale=highest||1, x=i=>58+(rows.length===1?310:620*i/Math.max(1,rows.length-1)), y=v=>155-122*v/scale;
  let peak=-1;
  if(!data.compare)rows.forEach((p,i)=>{
    if(pointDiff(i)>0 && (peak<0||pointDiff(i)>pointDiff(peak)))peak=i;
  });
  const curves=[...lines].reverse().map(line=>{
    let path="",connected=false,marks="";
    rows.forEach((row,i)=>{
      const p=line.point(row), v=pointValue(p);
      if(v===null){connected=false;return;}
      path+=(connected?" L":" M")+x(i)+" "+y(v); connected=true;
      if(!line.dash || p.status!=="complete")marks+='<circle cx="'+x(i)+'" cy="'+y(v)+'" r="2.8" fill="'+(p.status==="complete"?line.color:"#fff")+'" stroke="'+line.color+'"/>';
    });
    return '<path class="monitor-series" d="'+path+'" fill="none" stroke="'+line.color+'" stroke-width="2.4" stroke-dasharray="'+(line.dash||"none")+'" stroke-linejoin="round"/>'+marks;
  }).join("");
  const axes=[0,0.5,1].map(n=>'<path d="M58 '+y(n*scale)+'H678" stroke="var(--line)" stroke-dasharray="3 4"/><text x="52" y="'+(y(n*scale)+3)+'" text-anchor="end">'+monitorValue(n*scale)+'</text>').join("");
  const labels=rows.map((p,i)=>(i%Math.ceil(rows.length/6)===0&&i<rows.length-2)||i===rows.length-1?'<text x="'+x(i)+'" y="180" text-anchor="middle">'+pointLabel(p)+'</text>':"").join("");
  // Adjacent hit bands meet at the midpoint, so moving between dots always
  // selects the closest time bucket. The original date drill-down stays active.
  const targets=rows.map((p,i)=>{
    const left=i===0?58:(x(i-1)+x(i))/2;
    const right=i===rows.length-1?678:(x(i)+x(i+1))/2;
    return '<rect tabindex="0" role="button" data-action="monitorPoint" data-value="'+i+'" data-x="'+x(i)+'" data-y="'+(vals[i]===null?"":y(vals[i]))+'" aria-label="'+esc(pointInfo(i))+'" x="'+left+'" y="18" width="'+(right-left)+'" height="144" fill="transparent"/>';
  }).join("");
  const peakMarker=peak<0?"":'<circle cx="'+x(peak)+'" cy="'+y(vals[peak])+'" r="5" fill="#bb571f" stroke="#fff"/>';
  const chart='<div class="monitor-stage"><svg class="plot" aria-label="'+esc(monitor.target.label+" · "+chartMetrics[monitor.metric])+'" viewBox="0 0 704 190">'+axes
    +curves+peakMarker+labels
    +'<g class="monitor-cursor" visibility="hidden" pointer-events="none"><line y1="20" y2="157"/><circle r="5"/></g>'+targets
    +'</svg><div class="monitor-tip" id="monitor-tooltip" role="tooltip" hidden></div></div>';
  const legend=data.compare?'<div class="monitor-legend">'+lines.map(l=>'<span><svg aria-hidden="true" width="25" height="8"><path d="M0 4H25" stroke="'+l.color+'" stroke-width="3" stroke-dasharray="'+(l.dash||"none")+'"/></svg>'+l.label+'</span>').join("")+'</div>':"";
  const summary=data.compare?"均值取此前 7 个自然日的同一小时":peak<0?"完整时段内暂无正增长":'最大环比增量 '+pointLabel(rows[peak])+'　+'+monitorValue(pointDiff(peak));
  host.innerHTML=meta
    +legend+chart+'<div class="monitor-note"><b>'+esc(summary)+'</b><span>北京时间 · '+(monitor.grain==="day"?"点击日期查看小时":"点击时点查看用量")+'</span></div>'
    +'<p id="monitor-reading" class="hint" aria-live="polite">'+(rows.some(r=>r.status!=="complete")?"空心点为进行中或待核对时段，缺少汇总处留空。":"")+'</p>';
  setupMonitorHover(host.querySelector(".monitor-stage"),data);

}
async function loadMonitor() {
  const host=$("#monitor-body");
  if(!host)return;
  const params=new URLSearchParams({days:state.days,studio:state.studio,platform_id:state.platform_id,
    ...monitor.target.params,grain:monitor.grain});
  if(state.start_day && state.end_day){params.set("start_day",state.start_day);params.set("end_day",state.end_day);}
  if(monitor.grain==="hour" && monitor.day)params.set("day",monitor.day);
  if(monitor.grain==="hour" && state.page==="users")params.set("compare","true");
  const signature=state.seq+"|"+params.toString(), request=++monitor.sequence;
  if(signature===monitor.signature && monitor.data){plotMonitor();return;}
  monitor.controller?.abort();
  monitor.controller=new AbortController();
  host.textContent="正在读取小时汇总…";
  monitor.data=null;
  try{
    const data=await api("usage-trend?"+params,"GET",undefined,monitor.controller.signal);
    if(request!==monitor.sequence || host!==$("#monitor-body"))return;
    monitor.data=data;monitor.signature=signature;plotMonitor();
  }catch(err){
    if(request===monitor.sequence && host===$("#monitor-body"))host.innerHTML='<span class="error">'+esc(err.message)+'</span> '+button("重试","monitorRetry");
  }
}
function resetMonitor() {
  monitor.controller?.abort();
  monitor.target=allUsage;monitor.grain=state.page==="users"?"hour":"day";monitor.day="";monitor.data=null;monitor.sequence++;
}
function monitorAction(action,value,element) {
  if(action==="monitorPoint" && monitor.data){
    if(monitor.grain==="day"){
      monitor.day=monitor.data.points[Number(value)].at.slice(0,10);monitor.grain="hour";
    }else{
      $("#monitor-reading").textContent=pointInfo(Number(value));return true;
    }
  }else if(action==="monitorGrain"){monitor.grain=value;}
  else if(action==="monitorReset"){monitor.target=allUsage;}
  else if(action==="monitorRetry"){monitor.signature="";loadMonitor();return true;}
  else if(action==="identityTrend"){
    monitor.target=monitorTarget(state.data.keys[Number(value)],element.dataset.level);
  }else return false;
  const box=$(".usage-monitor");
  if(box){box.outerHTML=monitorPanel();loadMonitor();}
  if(action==="identityTrend")$(".usage-monitor")?.scrollIntoView({block:"center"});
  return true;
}

function setupMonitorHover(stage,data) {
  const tip=stage.querySelector(".monitor-tip");
  const cursor=stage.querySelector(".monitor-cursor");
  const line=cursor.querySelector("line"), dot=cursor.querySelector("circle");
  let active=null;

  function hide() {
    if(active)active.removeAttribute("aria-describedby");
    active=null;
    dot.setAttribute("visibility","hidden");
    tip.hidden=true;
    cursor.setAttribute("visibility","hidden");
  }
  function show(target) {
    if(!target.matches('[data-action="monitorPoint"]') || active===target)return;
    hide();
    active=target;
    const i=Number(target.dataset.value), p=data.points[i];
    const stamp=monitor.grain==="day"?p.at.slice(0,10):p.at.replace("T"," ");
    const fields=data.compare?monitorLines(data).map(l=>'<div class="tip-row"><span>'+l.label+'</span><b>'+esc(compareReading(l,p))+'</b></div>').join(""):p.values?Object.entries(chartMetrics).map(([key,label])=>{
      const value=metricValue(key,p.values[key]);
      return '<div class="tip-row '+(key===monitor.metric?'metric-selected':'')+'"><span>'+esc(label)+'</span><b>'+esc(value)+'</b></div>';
    }).join(""):'<p>暂无已汇总数据</p>';
    const delta=data.compare?null:pointDiff(i);
    const note=data.compare?chartMetrics[monitor.metric]:delta===null?coverageText[p.status]:"较上"+(monitor.grain==="day"?"一天":"一小时")+" "+(delta>0?"+":"")+monitorValue(delta);
    tip.innerHTML='<header><b>'+esc(stamp)+'</b><small>北京时间</small></header>'+fields+(note?'<footer>'+esc(note)+'</footer>':"");
    const x=target.dataset.x, y=target.dataset.y;
    line.setAttribute("x1",x); line.setAttribute("x2",x);
    dot.setAttribute("cx",x); dot.setAttribute("cy",y||0);
    dot.setAttribute("visibility",y===""?"hidden":"visible");
    cursor.setAttribute("visibility","visible");
    target.setAttribute("aria-describedby",tip.id);
    tip.hidden=false;
    const anchor=new DOMPoint(Number(x),Number(y||82)).matrixTransform(target.getScreenCTM());
    const rect=stage.getBoundingClientRect();
    const w=tip.offsetWidth,h=tip.offsetHeight;
    const left=anchor.x-rect.left;
    tip.style.left=Math.max(0,Math.min(rect.width-w,left+14+w<=rect.width?left+14:left-w-14))+"px";
    tip.style.top=Math.max(0,Math.min(rect.height-h,anchor.y-rect.top-h/2))+"px";
  }
  stage.addEventListener("pointerover",e=>show(e.target));
  stage.addEventListener("pointermove",e=>{if(e.target.matches('[data-action="monitorPoint"]'))show(e.target);else hide();});
  stage.addEventListener("pointerleave",hide);
  stage.addEventListener("focusin",e=>show(e.target));
  stage.addEventListener("focusout",hide);
  stage.addEventListener("keydown",e=>{
    if(e.key==="Escape"){hide();return;}
    const next=e.key==="ArrowRight"?e.target.nextElementSibling:e.key==="ArrowLeft"?e.target.previousElementSibling:null;
    if(next?.matches('[data-action="monitorPoint"]')){e.preventDefault();next.focus();}
  });
}
