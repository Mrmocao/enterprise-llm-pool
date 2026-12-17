"use strict";

const statesText={no_evidence:"无证据",pending:"待生成",generating:"生成中",failed:"生成失败",generated:"已生成",open:"待处理",confirmed:"已处理",false_positive:"误报"};
function statusText(row){return row.reviewed?"已复核":statesText[row.status]||row.status;}
function summaryText(value){
  if(value==null)return "";
  if(typeof value==="string")return value;
  if(Array.isArray(value))return value.map(summaryText).join("\n");
  if(typeof value==="object")return Object.values(value).map(summaryText).join("\n");
  return String(value);
}
function auditRows(rows){

  return rows.length?rows.map(r=>'<div class="rowitem pair"><div><b>'+esc(r.name||r.emp_no)+'</b><p class="sub">'+esc(r.studio||"待分配")+' · '+fmt(r.questions)+' 条去重提问</p></div><div class="btns"><span class="tag">'+esc(statusText(r))+'</span>'+button("查看证据","evidence",r.emp_no,"link")+'</div></div>').join(""):empty("当前范围暂无员工周审计记录");

}

function lastWeekAudit(controls){

  const d=state.data;

  const rows=d.rows.filter(r=>state.auditFilter==="all"||(state.auditFilter==="reviewed"?r.reviewed:!r.reviewed));

  return heading("核对上个完整自然周的工作主题和提问证据。",controls)+panel("周摘要复核",'<p class="sub">'+esc(d.week)+'</p>'+auditRows(rows)+auditMore(d.more),segments({all:"全部",pending:"待复核",reviewed:"已复核"},state.auditFilter,"auditFilter"));

}

async function showEvidence(empNo){

  const seq=state.seq, week=state.data.week;

  const r=await api("audit/"+encodeURIComponent(empNo)+"?week="+encodeURIComponent(week));

  if(seq!==state.seq)return;

  const evidence=(r.evidence||[]).map((x,i)=>'<div class="evidence"><b>E'+(i+1)+'</b><div class="source-text">'+esc(x.text)+'</div><p class="sub">'+fmt(x.count)+' 次 · '+esc(x.first)+' — '+esc(x.last)+'</p><details><summary>来源证据</summary>'+x.refs.map(ref=>'<p class="sub">'+esc(ref.platform_id)+' · '+esc(ref.source_id)+'</p>').join("")+'</details></div>').join("");

  const candidates=(r.candidate_refs||[]).map(ref=>'<li>'+esc(ref.platform_id)+' · '+esc(ref.source_id)+'</li>').join("");

  const candidateView=candidates?'<details><summary>待人工核对的快照 · '+fmt(r.candidates)+' 条</summary><ul>'+candidates+'</ul></details>':"";

  const tools=[];

  if(canManageMenu("audit") && r.status==="generated")tools.push(button(r.reviewed?"撤回复核":"确认已复核","review",empNo,"btn primary"));

  if(canManageMenu("audit") && r.status!=="generating" && r.questions && !r.reviewed)tools.push(button(r.status==="generated"?"重新生成":"生成摘要","generate",empNo));

  drawer((r.name||empNo)+" · AI 使用周报",'<p class="sub">'+esc(state.data.week)+' · '+esc(statusText(r))+'</p><h3>本周主题</h3><p class="source-text">'+esc(summaryText(r.summary)||statusText(r))+'</p><p class="sub">'+esc(r.model||"")+(r.version?' · 版本 '+esc(r.version):'')+'</p>'+(r.error?'<p class="error">'+esc(r.error)+'</p>':'')+'<h3>去重提问与证据</h3>'+(evidence||empty("本周暂无可总结的提问"))+candidateView+'<div class="btns block-note">'+tools.join("")+'</div>');

  $("#inside").dataset.reviewed=String(!!r.reviewed);

  $("#inside").dataset.version=String(r.version);

  $("#inside").dataset.week=r.week;

}


let auditSearch="";
const generatingSummaries=new Set();

function auditMore(more){
  return more?'<div class="audit-more">'+button("加载更多","auditMore")+'</div>':"";
}
function peoplePath(offset,first){
  return "activity?"+new URLSearchParams({period:state.auditPeriod,start_day:first,q:auditSearch,offset,limit:20});
}
let searchTimer, searchVersion=0;
function searchAuditPeople(value){
  auditSearch=value;
  const version=++searchVersion, data=state.data, host=$("#audit-people");
  clearTimeout(searchTimer);
  host.textContent="正在查询…";
  document.querySelector(".audit-more")?.remove();
  searchTimer=setTimeout(async()=>{
    if(!host.isConnected)return;
    try{
      const page=await api(peoplePath(0,data.first));
      if(!host.isConnected||version!==searchVersion)return;
      Object.assign(data,page,{nextOffset:page.rows.length});
      host.innerHTML=activityRows(data.rows);
      host.insertAdjacentHTML("afterend",auditMore(page.more));
    }catch(err){
      if(host.isConnected&&version===searchVersion)host.innerHTML=esc(err.message)+button("重试","retry");
    }
  },200);
}
async function moreAuditRows(el){
  const data=state.data, period=state.auditPeriod;
  if(["questions","raw"].includes(period)){await pageRecords(recordList.page+1);return;}
  const offset=data.nextOffset??data.rows.length;
  const path=period==="history"?archivePath(offset):period==="last"?
    "audit?"+new URLSearchParams({week:data.week,after:data.rows.at(-1).emp_no,limit:20,review:state.auditFilter}):
    peoplePath(offset,data.first);
  const page=await api(path);
  if(!el.isConnected||data!==state.data)return;
  const key=period==="history"?"id":"emp_no", seen=new Set(data.rows.map(r=>r[key]));
  const rows=page.rows.filter(r=>!seen.has(r[key]));
  data.rows.push(...rows);
  data.nextOffset=offset+page.rows.length;
  data.more=page.more??(data.nextOffset<page.total);
  if(period==="history"){
    $("#app tbody").insertAdjacentHTML("beforeend",archiveRows(rows).map(cells=>"<tr>"+cells.map(cell=>"<td>"+cell+"</td>").join("")+"</tr>").join(""));
  }else if(period==="last"){
    if(rows.length)el.parentElement.insertAdjacentHTML("beforebegin",auditRows(rows));
  }else{
    $("#audit-people").insertAdjacentHTML("beforeend",rows.map(auditEmployeeRow).join(""));
  }
  if(!data.more)el.parentElement.remove();
}
window.addEventListener("scroll",()=>{
  const more=document.querySelector(".audit-more button");
  if(more&&!more.disabled&&!more.dataset.retry&&more.getBoundingClientRect().top<window.innerHeight+100)more.click();
},{passive:true});

function topicHeading(text){
  const line=String(text||"").trim().split(/\n/)[0];
  const sentence=line.split(/[。！？；：]/)[0].trim()||line;
  return sentence.length>48?sentence.slice(0,48)+"…":sentence;
}
function auditEmployeeRow(row){
  const key=JSON.stringify([state.auditPeriod,state.data.first,row.emp_no]);
  const busy=generatingSummaries.has(key);
  const summary=row.summary_text||"";
  const label=row.summary_basis==="questions"?"工作内容":archiveBasis[row.summary_basis]||"总结";
  const range=evidenceDates(row);
  const eligible=row.questions>0;
  const actionHint="归纳本期去重后的用户提问";
  const titles=row.summary_basis==="usage"?"模型用量":(row.summary_titles?.length?row.summary_titles:summary.split("\n").filter(Boolean).map(topicHeading)).join(" · ");
  const hint=busy?"模型正在归纳本期提问…":(row.summary_message||(eligible?"尚未生成总结":"本周期暂无去重提问"));
  const summaryCell=summary
    ? '<div class="audit-summary-preview" tabindex="0"><span class="audit-summary-line"><b>'+label+' · </b>'+esc(titles)+'</span><div class="audit-summary-full" role="tooltip">'+esc(label)+'\n'+esc(summary)+(range?'\n'+esc(range):'')+'</div></div>'
    : '<span class="sub" role="status">'+esc(hint)+'</span>';
  const action=canManageMenu("audit")&&eligible
    ? '<button type="button" class="btn audit-generate" title="'+esc(actionHint)+'" data-action="listGenerate" data-value="'+esc(row.emp_no)+'" '+(busy?'disabled aria-busy="true"':'')+'>'+ (busy?'正在归纳…':'归纳总结 · LLM')+'</button>'
    : "";
  return '<div class="audit-employee-row"><div class="audit-employee">'+button(row.name||row.emp_no,"activityDetail",row.emp_no,"titlebtn")+
    '<small>'+esc(row.emp_no)+' · '+esc(row.studio||"待分配")+'</small></div><div class="audit-row-info"><small>'+fmt(row.requests)+' 次调用 · '+fmt(row.questions)+' 条去重提问'+(summary&&range?' · '+esc(range):'')+'</small>'+summaryCell+(summary&&row.summary_message&&!busy?'<small role="status">'+esc(row.summary_message)+'</small>':'')+'</div>'+action+'</div>';
}
function activityRows(rows){
  const term=auditSearch.trim().toLowerCase();
  const filtered=rows.filter(r=>[r.name,r.emp_no,r.studio].some(value=>String(value||"").toLowerCase().includes(term)));
  return filtered.map(auditEmployeeRow).join("")||empty(term?"没有匹配的人员":"暂无可查看的员工");
}

async function generateActivityForList(owner){
  const period=state.auditPeriod, first=state.data.first;
  const key=JSON.stringify([period,first,owner]);
  if(generatingSummaries.has(key))return;
  generatingSummaries.add(key);
  const current=()=>state.page==="audit"&&state.auditPeriod===period&&state.data?.first===first;
  const repaint=()=>{if(current()&&$("#audit-people"))$("#audit-people").innerHTML=activityRows(state.data.rows);};
  repaint();
  try{
    const params=new URLSearchParams({period,start_day:first,questions_only:true});
    const result=await api("activity/"+encodeURIComponent(owner)+"/generate?"+params,"POST",{});
    if(current()){
      const row=state.data.rows.find(item=>item.emp_no===owner);
      if(row&&result.state==="generated"){
        row.summary_message="";
        row.summary_basis=result.basis;
        row.summary_titles=result.topics.map(t=>t.title||topicHeading(t.theme));
        row.summary_text=result.topics.map(topic=>topic.theme).join("\n");
        row.evidence_first=result.evidence_first;
        row.evidence_last=result.evidence_last;
        notice((archiveBasis[result.basis]||"总结")+"已保存");
      }else if(row&&result.state==="no_evidence")row.summary_message="本期记录中未提取到可总结的用户提问";
    }
    return result;
  }catch(err){
    if(current()){
      const row=state.data.rows.find(item=>item.emp_no===owner);
      if(row)row.summary_message=err.message;
    }
    throw err;
  }finally{
    generatingSummaries.delete(key);
    repaint();
  }
}
function auditTime(value){
  return value?String(value).replace("T"," ").slice(0,19):"暂无记录";
}
function rankedActivityModels(models){
  return [...models].sort((a,b)=>num(b.requests)-num(a.requests)||String(a.model).localeCompare(String(b.model),"zh-CN"));
}
function promptModels(row){
  const models=Array.isArray(row?.models)?row.models.filter(Boolean):[];
  return models.length?models.join("、"):"未知";
}
function recentUsageView(r,periodName){
  const last=r.recent?.last_used;
  const models=rankedActivityModels(r.models||[]);
  const top=models.slice(0,3).map(m=>'<span class="model-inline"><span>'+esc(m.model)+'</span> <b>'+fmt(m.requests)+'</b></span>').join("");
  return '<dl class="activity-facts"><div><dt>最近使用</dt><dd>'+esc(auditTime(last?.at))
    +(last?' <small>北京时间</small>':'')+'</dd></div><div><dt>'+periodName+'调用次数</dt><dd><b>'+fmt(r.recent?.requests??models.reduce((n,m)=>n+num(m.requests),0))
    +'</b> 次 <small>'+esc(r.first)+' — '+esc(r.last)+'</small></dd></div><div><dt>调用记录</dt><dd class="model-line"><div class="model-preview">'
    +(top||'<small>暂无调用</small>')+'</div>'+button("显示全部","activityModels","","link")+'</dd></div></dl>';
}
function auditTabs(){
  const tabs={week:"本周",month:"本月",day:"单日",last:"上周复核",history:"归档历史",questions:"去重提问"};
  if(canManageMenu("audit"))tabs.raw="原始提交";
  return segments(tabs,state.auditPeriod,"auditPeriod");
}
function audit(){
  const d=state.data, periods=auditTabs();
  if(["raw","questions"].includes(state.auditPeriod))return recordSearchView(periods);
  if(state.auditPeriod==="last")return lastWeekAudit(periods);
  if(state.auditPeriod==="history")return historyView(periods);
  const search=input("auditSearch",auditSearch,"search",'aria-label="搜索人员" placeholder="搜索姓名、工号或工作室"');
  const daily=state.auditPeriod==="day";
  const calendar=daily?field("排查日期",input("auditDay",d.first,"date",'required max="'+new Intl.DateTimeFormat("sv-SE",{timeZone:"Asia/Shanghai"}).format(new Date())+'"')):"";
  return heading("选择人员，查看最近使用、去重提问和周期工作内容。",periods)
    +panel("人员使用记录",'<p class="sub">'+esc(d.first)+(daily?"":" — "+esc(d.last))+' · 北京时间</p><div id="audit-people">'+activityRows(d.rows)+'</div>'+auditMore(d.more),'<div class="tools">'+calendar+search+'</div>');
}
let activitySeq=0;
let activeActivity=null;

async function loadPromptHistory(scope="all",offset=0){
  const detail=activeActivity,target=$("#prompt-history");
  if(!detail||!target)return;
  const request=(Number(target.dataset.request)||0)+1;
  target.dataset.request=String(request);
  target.innerHTML='<p role="status" class="sub">正在读取提问记录…</p>';
  const params=new URLSearchParams({scope,period:detail.period,start_day:detail.r.first,offset,limit:30,preview:true});
  try{
    const result=await api("activity/"+encodeURIComponent(detail.owner)+"/prompts?"+params);
    if(!target.isConnected||Number(target.dataset.request)!==request)return;
    detail.promptRows=result.rows;
    const rows=result.rows.map((row,i)=>'<article class="prompt-history-row">'
      +'<button type="button" class="history-expander" data-action="promptExpand" data-value="'+i+'" aria-expanded="false"><time>'+esc(auditTime(row.last_used).slice(0,10))+'</time>'
      +'<span class="prompt-preview">'+esc(row.user_prompt)+'</span><small>模型：'+esc(promptModels(row))+' · '+fmt(row.used_times)+' 次</small><span aria-hidden="true">⌄</span></button>'
      +'<div class="history-record" hidden></div></article>');
    const previous=offset>0?button("上一页提问","promptPage",Math.max(0,offset-result.limit)):"";
    const next=offset+result.rows.length<result.total?button("下一页提问","promptPage",offset+result.limit):"";
    target.dataset.scope=scope;
    target.innerHTML='<div class="activity-prompts-heading"><div><h3>去重提问</h3><small>'+fmt(result.total)+' 条'+(rows.length?' · '+fmt(offset+1)+'–'+fmt(offset+rows.length):'')+'</small></div>'
      +segments({all:"全部历史",period:"本期"},scope,"promptScope")+'</div>'+(rows.length?rows.join(""):empty("当前范围暂无提取出的用户提问。可在平台管理查看采集进度。"))+'<div class="btns">'+previous+next+'</div>';
  }catch(err){
    if(target.isConnected&&Number(target.dataset.request)===request){
      target.dataset.scope=scope;
      target.innerHTML='<p class="error">'+esc(err.message)+'</p>'+button("重新读取","promptPage",offset);
    }
  }
}
async function expandPrompt(element,index){
  const detail=activeActivity,row=detail?.promptRows?.[index],panel=element.nextElementSibling;
  if(!row||!panel)return;
  const opened=element.getAttribute("aria-expanded")==="true";
  element.setAttribute("aria-expanded",String(!opened));panel.hidden=opened;
  if(opened||panel.dataset.loaded)return;
  panel.textContent="正在读取提问…";
  try{
    let text=row.user_prompt;
    if(row.has_more_text){
      const path=["activity",detail.owner,"prompts",row.platform_id,row.source_id].map(encodeURIComponent).join("/");
      text=(await api(path)).user_prompt;
    }
    if(!panel.isConnected)return;
    const attrs=[["用户 ID",row.user_id],["用户名",row.username||"—"],["API Key 名称",row.api_key_name||"—"],["模型",promptModels(row)],["首次出现",auditTime(row.first_used)],["末次出现",auditTime(row.last_used)],["重复次数",fmt(row.used_times)]];
    panel.innerHTML='<dl class="history-attrs">'+attrs.map(([k,v])=>'<div><dt>'+k+'</dt><dd>'+esc(v)+'</dd></div>').join("")+'</dl><p class="prompt-full">'+esc(text)+'</p>';
    panel.dataset.loaded="true";
  }catch(err){panel.textContent=err.message;}
}

function usageEvidence(ref){
  if(ref.model!=null&&ref.requests!=null&&ref.tokens!=null&&ref.cost!=null)return ref;
  const m=String(ref.text||"").match(/^模型 (.+)，调用 ([\d]+) 次，Token ([\d]+)，费用 ([-+\d.eE]+) USD。?$/u);
  return m?{model:m[1],requests:m[2],tokens:m[3],cost:m[4]}:null;
}
function usageTable(refs){
  const rows=refs.map(ref=>{
    const m=usageEvidence(ref);
    return m?[esc(m.model),fmt(m.requests),'<span title="'+esc(m.tokens)+'">'+tokenAmount(m.tokens)+'</span>','<span title="'+esc(m.cost)+'">'+usd(m.cost)+'</span>' ]:null;
  }).filter(Boolean);
  return table(["模型","请求数","Token","费用 USD"],rows);
}
function frozenPromptRefs(refs,offset=0){
  return refs.map((ref,i)=>'<details class="frozen-ref"><summary>E'+(offset+i+1)+' · '+esc(ref.username||ref.api_key_name||"查看依据")+' · '+fmt(ref.count||1)+' 次</summary><p class="prompt-full">'+esc(ref.text)+'</p></details>').join("");
}
function topicDates(topic,refs){
  if(topic.evidence_first||topic.evidence_last)return evidenceDates(topic);
  const records=(topic.evidence||[]).map(e=>refs[Number(String(e).slice(1))-1]);
  if(!records.length||records.some(row=>!row?.first||!row?.last))return "";
  const days=records.flatMap(row=>[row.first,row.last]).sort();
  return evidenceDates({evidence_first:days[0],evidence_last:days.at(-1)});
}
function activityReport(r){
  const report=r.report;
  if(!report)return "";
  const basis=report.basis||r.basis,kind=archiveBasis[basis]||"归纳主题",range=evidenceDates(report);
  const cards=(report.topics||[]).map((topic,i)=>{
    const title=basis==="usage"?"查看模型用量":topic.title||topicHeading(topic.theme);
    const dateLabel=topicDates(topic,report.refs||[]);
    return '<button type="button" class="audit-topic-card" data-action="topicDetail" data-value="'+i+'" data-tooltip="'+esc(basis==="usage"?"打开生成时保存的模型统计":topic.theme)+'"><strong>'+esc(title)+'</strong><small>'+(dateLabel?esc(dateLabel)+' · ':'')+esc(topic.evidence.join("、"))+'</small></button>';
  });
  const refs=report.refs||[];
  const more=report.id&&report.refs_total>refs.length?button("查看其余依据","archiveMore",report.id,"link"):"";
  return '<section class="activity-report"><div class="pair"><h3>'+esc(kind)+'</h3>'+ (report.legacy?'<span class="tag">历史版本</span>':'')+'</div><p class="sub">'+esc([range,report.model,report.updated].filter(Boolean).join(" · "))+'</p>'
    +(cards.length?'<div class="audit-topic-grid">'+cards.join("")+'</div>':'')+(report.error?'<p class="error">'+esc(report.error)+'</p>':'')
    +(refs.length?'<details class="report-refs"><summary>已保存的依据 · '+fmt(report.refs_total||refs.length)+' 条</summary>'+(basis==="usage"?usageTable(refs):frozenPromptRefs(refs))+more+'</details>':'')+'</section>';
}
async function showTopicDetail(index){
  const detail=activeActivity,report=detail?.r.report,topic=report?.topics?.[Number(index)];
  if(!topic)return;
  const usage=(report.basis||detail.r.basis)==="usage";
  const ids=[...new Set((topic.evidence||[]).map(e=>/^E([1-9]\d*)$/.exec(e)).filter(Boolean).map(m=>Number(m[1])-1))];
  const refs=new Map((report.refs||[]).map((ref,i)=>[i,ref]));
  const pages=new Set(ids.filter(i=>!refs.has(i)).map(i=>Math.floor(i/30)*30));
  const seq=++activitySeq;
  for(const offset of pages){
    const data=await api("activity/history/"+encodeURIComponent(report.id)+"?refs_offset="+offset+"&refs_limit=30");
    data.refs.forEach((ref,i)=>refs.set(offset+i,ref));
  }
  if(seq!==activitySeq||!$("#dialog").open||activeActivity!==detail)return;
  const items=ids.filter(i=>refs.has(i));
  const range=topicDates(topic,Object.fromEntries(refs))||("归档周期 "+detail.r.first+" — "+detail.r.last);
  const content=usage?usageTable(items.map(i=>refs.get(i))):'<p class="topic-prose">'+esc(topic.theme)+'</p>'
    +items.map(i=>frozenPromptRefs([refs.get(i)],i)).join("");
  drawer(usage?"归档模型用量":topic.title||"主题详情",'<article class="topic-detail"><p class="sub">'+esc(detail.r.person.name||detail.owner)+' · '+esc(range)+'</p>'+content
    +'<div class="btns block-note">'+button("返回人员详情","returnActivity")+'</div></article>');
}

async function showActivity(empNo,offset=0){
  const seq=++activitySeq, route=state.seq, period=state.auditPeriod;
  const first=state.data.first;
  const path="activity/"+encodeURIComponent(empNo)+"?"+new URLSearchParams({period,start_day:first,offset,compact:true});
  const person=state.data?.rows?.find(item=>item.emp_no===empNo);
  const identity=[person?.name||empNo,empNo,person?.studio||"待分配"].join(" · ");
  drawer(identity,'<article class="activity-detail"><div id="activity-summary"><p role="status">正在读取人员记录…</p></div><section id="prompt-history"></section></article>');
  $("#dialog").scrollTop=0;
  const target=$("#activity-summary");
  const detail=activeActivity={r:{first},owner:empNo,period};
  Object.assign($("#inside").dataset,{owner:empNo,period});
  void loadPromptHistory(period==="day"?"period":"all");
  let r;
  try{r=await api(path);}catch(err){
    if(seq===activitySeq&&route===state.seq&&$("#dialog").open)
      target.innerHTML='<p class="error">'+esc(err.message)+'</p>'+button("重试","activityDetail",empNo);
    return;
  }
  if(seq!==activitySeq||route!==state.seq||!$("#dialog").open)return;
  detail.r=r;
  target.innerHTML=recentUsageView(r,({day:"当日",week:"本周",month:"本月"})[period])+activityReport(r);

}

function modelDialog(){
  let dialog=$("#activity-model-dialog");
  if(dialog)return dialog;
  dialog=document.createElement("dialog");
  dialog.id="activity-model-dialog";
  dialog.className="drawer activity-model-dialog";
  dialog.setAttribute("aria-labelledby","activity-model-title");
  dialog.addEventListener("close",()=>dialog.remove(),{once:true});
  $("#inside").append(dialog);
  return dialog;
}

async function showActivityModels(){
  if(!activeActivity)return;
  const {r,owner,period}=activeActivity;
  const dialog=modelDialog();
  dialog.dataset.owner=owner;
  dialog.dataset.period=period;
  dialog.dataset.start=r.first;
  const models=rankedActivityModels(r.models||[]).map(m=>[esc(m.model),fmt(m.requests),tokenAmount(m.tokens),usd(m.cost)]);
  dialog.innerHTML='<header><h2 id="activity-model-title">调用记录</h2><button type="button" class="close" aria-label="关闭调用记录" data-action="closeActivityModels">×</button></header>'
    +'<div class="inside"><p class="sub">'+esc(r.person.name||owner)+' · '+esc(r.first)+' — '+esc(r.last)+'</p><h3>全部模型</h3>'
    +table(["模型","调用次数","Token","费用 USD"],models)+'<h3>逐次调用</h3><div id="activity-calls" aria-live="polite"></div></div>';
  dialog.showModal();
  await activityCalls(0);
}
async function activityCalls(page){
  const dialog=$("#activity-model-dialog"), target=dialog?.querySelector("#activity-calls");
  if(!target)return;
  const {owner,period,start}=dialog.dataset;
  const seq=(Number(target.dataset.seq)||0)+1;
  target.dataset.seq=String(seq);
  target.innerHTML='<p role="status">正在读取调用…</p>';
  let r;
  try {
    r=await api("activity/"+encodeURIComponent(owner)+"/calls?"+new URLSearchParams({period,start_day:start,page}));
  } catch(err) {
    if(target.isConnected && Number(target.dataset.seq)===seq)
      target.innerHTML='<p class="error">'+esc(err.message)+'</p>'+button("重试","activityCalls",page);
    return;
  }
  if(!target.isConnected || !dialog.open || Number(target.dataset.seq)!==seq)return;
  target.innerHTML=table(["时间","平台 / 日志 ID","Key ID","模型","Token","费用 USD"],r.rows.map(x=>[
    esc(auditTime(x.at)),esc(x.platform_id)+" #"+esc(x.source_id),esc(x.key_id),esc(x.model),tokenAmount(x.tokens),usd(x.cost)]))
    +'<div class="btns">'+(page?button("上一页调用","activityCalls",page-1):"")+(r.more?button("下一页调用","activityCalls",page+1):"")+'</div>';
}

function alerts(){
  const rows=state.data.rows;
  const body=rows.map(r=>'<div class="rowitem pair"><div><button class="titlebtn" data-action="alert" data-value="'+esc(r.id)+'">'+esc(r.label||r.kind)+'</button><p class="sub">'+esc(r.name||r.emp_no)+' · '+esc(r.at)+'</p></div>'+button(statusText(r)+" ›","alert",r.id,"link")+'</div>').join("");
  return heading("核对观测值、历史基线和发生时段。",hasMenu("rules")?'<a class="btn" href="#rules">配置触发规则</a>':"")+panel("异常事件",body||empty("当前范围暂无异常事件"),'<small>'+fmt(rows.filter(r=>r.status==="open").length)+' 条待处理</small>');
}
function alertDetail(id){
  const r=state.data.rows.find(r=>String(r.id)===id);
  const notifications={pending:"待投递",retry:"等待重试",sent:"已投递",off:"生成时关闭",sending:"投递中",partial:"部分送达",uncertain:"投递结果待核查"};
  const mailState=(state.data.email_enabled?"已启用":"已关闭")+" · "+(notifications[r.notification]||r.notification||"暂无投递");
  const commands=canManageMenu("alerts")?["confirmed","false_positive","open"].filter(s=>s!==r.status).map(s=>button(({confirmed:"确认处理",false_positive:"标记误报",open:"重新打开"})[s],"alertState",s)).join(""):"";
  drawer(r.label||r.kind,'<p class="sub">'+esc(r.name||r.emp_no)+' · '+esc(r.studio||"待分配")+'</p>'+table(["项目","记录"],[["发生时间",esc(r.at)],["观测值",r.unit==="USD"?usd(r.observed):fmt(r.observed)+" "+esc(r.unit)],["基线",r.unit==="USD"?usd(r.baseline):fmt(r.baseline)+" "+esc(r.unit)],["模型",esc(r.model||"—")],["状态",esc(statusText(r))],["邮件提醒",esc(mailState)]])+'<div class="btns block-note">'+commands+'</div>');
  $("#inside").dataset.alertId=id;
}
function reports(){
  const d=state.data;
  return heading("按近七日费用外推月底支出，查看上周工作主题。")+'<div class="cols">'+panel("月底费用预测",'<div class="big">'+usd(d.forecast)+'</div><p class="sub">本月已发生 '+usd(d.spent)+'，近 7 日日均 '+usd(d.daily_average)+'，本月剩余 '+fmt(d.remaining_days)+' 天。</p><div class="budget"><span style="width:'+Math.min(100,num(d.budget_percent))+'%"></span></div><div class="pair"><small>预计使用预算 '+num(d.budget_percent).toFixed(1)+'%</small><b>预算 '+usd(d.budget)+'</b></div>')+panel("周报复核进度",'<div class="big">'+fmt(d.reviewed)+' <small>/ '+fmt(d.total)+'</small></div><p class="sub">'+esc(d.week)+'</p>'+(hasMenu("audit")?'<a class="link" href="#audit">打开复核队列 ›</a>':""))+'</div>'+panel("用户周总结",d.rows.length?d.rows.map(r=>'<div class="rowitem pair"><div><b>'+esc(r.name||r.emp_no)+'</b><p class="sub">'+esc(summaryText(r.summary).slice(0,180)||statusText(r))+'</p></div>'+(hasMenu("audit")?button("查看周报","evidence",r.emp_no,"link"):"")+'</div>').join(""):empty());
}
function rules(){
  const values=state.data;
  const numberField=(name,label,min,max,step="1")=>field(label,input(name,values[name],"number",'required min="'+min+'" max="'+max+'" step="'+step+'"'));
  const rule=(title,explanation,fields,control="")=>'<section class="rule-row"><div class="rule-description"><div class="rule-heading"><h2>'+title+'</h2>'+control+'</div><p class="sub">'+explanation+'</p></div><div class="rule-fields">'+fields.join("")+'</div></section>';
  return heading("按北京时间检测已结束的小时。阈值保存后，在下一轮检测时生效。",hasMenu("alerts")?'<a class="link" href="#alerts">查看异常事件 ›</a>' : "")
    +'<form data-form="rules" class="panel formgrid rule-sheet">'
    +rule("小时请求突增","同一员工连续两小时同时满足两项阈值，在第二小时触发。",[
      numberField("min_requests","绝对阈值 · 每小时请求数（次）",1,1000000),
      numberField("spike_factor","相对阈值 · 历史均值倍数",1,1000,"any")])
    +rule("模型费用异常","同一员工在同一模型上的单小时费用达到金额下限，且超过历史均值的指定倍数时触发。",[
      numberField("min_cost","绝对阈值 · 小时费用（USD）","0.000000000001",1000000000,"any"),
      numberField("high_cost_factor","相对阈值 · 历史均值倍数",1,1000,"any")])
    +rule("夜间连续调用","在指定时段内，每小时均有调用，连续达到设定小时数时触发。结束时刻不计入，可设置跨午夜的时段。",[
      numberField("night_start","开始小时（0–23）",0,23),numberField("night_end","结束小时（0–23）",0,23),numberField("night_hours","绝对阈值 · 连续调用小时数",1,23)],
      '<label class="rule-toggle"><input class="switch" type="checkbox" role="switch" aria-label="启用夜间连续调用规则" name="night_enabled" '+(values.night_enabled?'checked':'')+'><span>启用规则</span></label>')
    +rule("短窗用量监控","用户与 API Key 页面按最近 5 分钟完成请求计算。并发按请求耗时区间重叠估算，P95 使用有耗时记录的请求。",[
      numberField("short_warn_requests","关注阈值 · 请求数",1,1000000),numberField("short_warn_concurrency","关注阈值 · 平均并发",0,1000000,"any"),
      numberField("short_warn_p95_ms","关注阈值 · P95 毫秒",0,86400000),numberField("short_danger_concurrency","异常阈值 · 平均并发",0,1000000,"any"),
      numberField("short_danger_p95_ms","异常阈值 · P95 毫秒",0,86400000)],
      '')
    +'<p class="sub rule-baseline">历史均值取前四周同一星期、同一小时有记录的样本。基线缺失或为零时，倍数规则暂不触发。</p><div class="rule-actions"><p class="form-error error" role="alert"></p><span role="status" data-changes></span><button class="link" type="reset" hidden>撤销修改</button><button class="btn primary">保存触发规则</button></div></form>';
}
function settings(){
  return heading("配置审计模型、归档计划、预算与提醒。")+'<div class="stack"><div id="setting-llm"></div><div id="setting-budget"></div></div>';
}
async function loadSetting(key){
  const host=$("#setting-"+key),llm=key==="llm",title=llm?"模型与技能":"预算与提醒";
  host.innerHTML=panel(title,'<div role="status">正在加载…</div>');
  try{
    const data=await api(llm?"settings/llm":"settings","GET",undefined,state.requests.get("page").signal);
    if(host.isConnected)host.innerHTML=llm?llmSettings(data):budgetSettings(data);
  }catch(err){
    if(host.isConnected)host.innerHTML=panel(title,'<p class="error">'+esc(err.message)+'</p>'+button("重试","retrySetting",key));
  }
}
function budgetSettings(d){
  return panel("预算与提醒",'<form data-form="settings" class="formgrid">'+field("月度预算（USD）",input("budget",d.budget,"number",'required step="0.01" min="0.01"'))+'<label class="rowitem pair">邮件提醒<input class="switch" type="checkbox" name="email_enabled" '+(d.email_enabled?'checked':'')+'></label><div class="pair"><span>报表时区</span><b>Asia/Shanghai</b></div><button class="btn primary">保存设置</button></form>');
}
async function opsAction(action,v,element){
  switch(action){
    case "auditMore":
      try{delete element.dataset.retry;await moreAuditRows(element);}
      catch(err){element.dataset.retry="1";element.textContent="重试加载";throw err;}
      return true;
    case "recordPage":await pageRecords(Number(v));return true;
    case "recordDetail":await recordDetail(Number(v));return true;
    case "topicDetail":await showTopicDetail(v);return true;
    case "returnActivity":await showActivity(activeActivity.owner);return true;
    case "promptScope":await loadPromptHistory(v,0);return true;
    case "promptPage":await loadPromptHistory($("#prompt-history").dataset.scope,Number(v));return true;
    case "promptExpand":await expandPrompt(element,Number(v));return true;
    case "listGenerate":await generateActivityForList(v);return true;
    case "archiveDetail":await showArchive(v);return true;
    case "archiveRefs":await showArchive($("#inside").dataset.archiveId,Number(v));return true;
    case "archiveMore":await showArchive(v,30);return true;
    case "archivePage":archiveFilters.offset=Number(v);await loadPage();return true;
    case "archiveRetry":{
      const info=$("#inside").dataset;
      await api("activity/"+encodeURIComponent(info.owner)+"/generate?period="+encodeURIComponent(info.period)+"&start_day="+encodeURIComponent(info.start),"POST",{});
      $("#dialog").close();await loadPage();notice("已提交历史总结重试");return true;
    }
    case "auditPeriod":state.auditPeriod=v;await loadPage();return true;
    case "activityOffset":await showActivity($("#inside").dataset.owner,Number(v));return true;
    case "activityModels":await showActivityModels();return true;
    case "closeActivityModels":$("#activity-model-dialog")?.close();return true;
    case "activityCalls":await activityCalls(Number(v));return true;
    case "activityDetail":await showActivity(v);return true;
    case "auditFilter":state.auditFilter=v;await loadPage();return true;
    case "evidence":await showEvidence(v);return true;
    case "review":
      await api("audit/"+encodeURIComponent(v)+"/review?week="+encodeURIComponent($("#inside").dataset.week),"POST",{reviewed:$("#inside").dataset.reviewed!=="true",version:Number($("#inside").dataset.version)});
      $("#dialog").close();await loadPage();notice("复核状态已更新");return true;
    case "generate":
      await api("audit/"+encodeURIComponent(v)+"/generate?week="+encodeURIComponent($("#inside").dataset.week),"POST",{});
      $("#dialog").close();await loadPage();notice("摘要已加入生成队列");return true;
    case "alert":alertDetail(v);return true;
    case "alertState":
      await api("alerts/"+encodeURIComponent($("#inside").dataset.alertId),"POST",{status:v});
      $("#dialog").close();await loadPage();notice("异常处理状态已更新");return true;
  }
  return false;
}
