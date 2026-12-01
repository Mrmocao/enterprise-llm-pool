"use strict";

let recordList = null;
const recordDate = new Intl.DateTimeFormat("sv-SE", {timeZone:"Asia/Shanghai",
  year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit"});

function recordSearchView(tabs){
  const raw=state.auditPeriod==="raw";
  const title=raw?"原始提交":"去重提问";
  const hint=raw?"按北京时间选择日期，直接从 Sub2 查询提交的 full_prompt。":"查看中控台已保存的总结依据，次数与时间覆盖已采集的全部历史。";
  return heading(hint,tabs)+panel(title,'<div id="record-tools"></div><div id="record-list" aria-live="polite"></div>');
}

async function openRecordSearch(){
  const host=$("#record-list"), tools=$("#record-tools");
  const raw=state.auditPeriod==="raw";
  recordList=null;
  const l={raw,host,rows:[],page:0,cursors:[null],query:null,request:0};
  recordList=l;
  try{
    let scope="";
    if(raw){
      const {items}=await api("audit-records/platforms");
      if(!host.isConnected)return;
      if(!items.length){host.innerHTML=empty("请先在平台管理配置 Sub2 来源");return;}
      const day=recordDate.format(new Date()).slice(0,10);
      scope=select("platform","来源平台",items.map(p=>[p.id,p.name]),items[0].id)
        +input("day",day,"date",'aria-label="提交日期（北京时间）" required');
    }
    const hint=raw?"事件 ID、账号、Key 或原文":"姓名、工号、账号、Key 或提问正文";
    tools.innerHTML='<form class="tools record-tools" data-form="auditRecords">'+scope
      +input("q","","search",'aria-label="'+hint+'" placeholder="'+hint+'" maxlength="160"')
      +'<button class="btn primary" type="submit">查询</button></form>';
    if(raw)host.innerHTML=empty("选择平台和日期后查询原始提交");
    else await searchRecords(tools.querySelector("form"));
  }catch(err){if(host.isConnected)host.innerHTML='<p class="error">'+esc(err.message)+'</p>'+button("重试","retry");}
}

async function searchRecords(form){
  const l=recordList;
  l.query=Object.fromEntries(new FormData(form));
  l.cursors=[null];
  await pageRecords(0);
}

async function pageRecords(page){
  const l=recordList, request=++l.request;
  const params=new URLSearchParams({q:l.query.q||""});
  let path="questions";
  if(l.raw){
    path="raw/"+encodeURIComponent(l.query.platform);
    params.set("day",l.query.day);
    if(l.cursors[page])params.set("before",l.cursors[page]);
  }else params.set("offset",String(page*25));
  l.host.textContent="正在查询…";
  try{
    const result=await api("audit-records/"+path+"?"+params);
    if(!l.host.isConnected||request!==l.request)return;
    l.page=page;l.rows=result.rows;
    if(l.raw && result.more)l.cursors[page+1]=result.rows.at(-1).id;
    const rows=result.rows.map((r,i)=>{
      const preview='<button type="button" class="record-preview" data-action="recordDetail" data-value="'+i+'">'+esc(r.preview||"查看空正文")+'</button>';
      const who=[r.username,r.key].map(x=>esc(x||"—")).join("<br>");
      if(l.raw)return [esc(r.id),esc(recordDate.format(new Date(r.at))),who,preview];
      return [esc(r.employee)+'<small class="sub"> '+esc(r.emp_no)+'</small>',who,fmt(r.count),
        esc(auditTime(r.first))+"<br>"+esc(auditTime(r.last)),preview];
    });
    const headers=l.raw?["事件 ID","提交时间","账号 / Key","原始提交 · 点击展开"]:["员工","账号 / Key","出现次数","首次 / 最近出现","去重提问 · 点击展开"];
    l.host.innerHTML=(rows.length?table(headers,rows):empty("没有匹配的记录"))
      +'<div class="record-pager">'+(page?button("上一页","recordPage",page-1):"")
      +'<span>第 '+(page+1)+' 页</span>'+(result.more?button("下一页","recordPage",page+1):"")+'</div>';
  }catch(err){
    if(l.host.isConnected&&request===l.request)l.host.innerHTML='<p class="error">'+esc(err.message)+'</p>'+button("重试","recordPage",page);
  }
}

async function recordDetail(index){
  const l=recordList, row=l.rows[index], version=l.request;
  const path=l.raw?"raw/"+encodeURIComponent(l.query.platform)+"/"+encodeURIComponent(row.id):"questions/"+encodeURIComponent(row.id);
  const detail=await api("audit-records/"+path);
  if(!l.host.isConnected||l.request!==version)return;
  const meta=l.raw?[l.query.platform,"事件 #"+row.id,recordDate.format(new Date(row.at)),
    "用户 ID "+(detail.user_id??"—"),"Key ID "+(detail.api_key_id??"—")]:
    [row.employee,row.emp_no,row.platform,fmt(row.count)+" 次",auditTime(row.first)+" 至 "+auditTime(row.last)];
  drawer(l.raw?"原始提交":"去重提问",'<p class="sub">'+meta.concat(row.username,row.key).filter(Boolean).map(esc).join(" · ")
    +'</p><div class="record-body">'+esc(detail.text||"（空正文）")+'</div>');
}
