"use strict";

let recordList = null;
const recordDate = new Intl.DateTimeFormat("sv-SE", {timeZone:"Asia/Shanghai",
  year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit"});

function recordSearchView(tabs){
  const raw=state.auditPeriod==="raw";
  const title=raw?"原始提交":"去重提问";
  const hint=raw?"按北京时间选择日期，直接从 Sub2 查询提交的 full_prompt。":"查看中控台已保存的总结依据，次数与时间覆盖已采集的全部历史。";
  return heading(hint,tabs)+panel(title,'<div id="record-tools"></div><div id="record-list" aria-live="polite">正在读取…</div>');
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
        +input("day",day,"date",'aria-label="提交日期（北京时间）" required')
        +select("scope","检索字段",[["identity","事件 ID / 账号 / Key"],["body","提交正文"]],"identity");
    }else{
      scope=input("username","","search",'aria-label="源用户名" placeholder="源用户名（可选）"')
        +input("key_name","","search",'aria-label="Key 名称" placeholder="Key 名称（可选）"');
    }
    const hint=raw?"输入关键词（可选）":"姓名、工号、账号、Key 或提问正文";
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

function questionCards(rows,start){
  return '<ol class="question-stream" aria-label="去重提问，最近出现优先">'+rows.map((r,i)=>{
    const more=r.truncated??(Array.from(r.preview).length>=140);
    return '<li class="question-entry"><header><strong>'+esc(r.employee||r.emp_no)+'</strong>'
      +'<span>'+esc(r.emp_no)+'</span><time datetime="'+esc(r.last)+'">最近 '+esc(auditTime(r.last))+'</time></header>'
      +'<div class="question-bubble"><p>'+esc(r.preview)+(more?'…':'')+'</p>'
      +(more?button("查看全文","recordDetail",start+i,"question-open"):"")+'</div>'
      +'<footer><b>出现 '+fmt(r.count)+' 次</b><span>首次 '+esc(auditTime(r.first))+'</span>'
      +[r.username,r.key].filter(Boolean).map((s)=>'<span>'+esc(s)+'</span>').join("")+'</footer></li>';
  }).join("")+'</ol>';
}

async function pageRecords(page){
  const l=recordList, request=++l.request;
  const params=new URLSearchParams({q:l.query.q||"",limit:20});
  let path="questions";
  if(l.raw){
    path="raw/"+encodeURIComponent(l.query.platform);
    params.set("day",l.query.day);
    params.set("scope",l.query.scope);
    if(l.cursors[page])params.set("before",l.cursors[page]);
  }else{
    params.set("offset",String(page*20));
    for(const field of ["username","key_name"])if(l.query[field])params.set(field,l.query[field]);
  }
  if(!page){l.rows=[];l.host.textContent="正在查询…";}
  try{
    const result=await api("audit-records/"+path+"?"+params);
    if(!l.host.isConnected||request!==l.request)return;
    l.page=page;
    const start=l.rows.length;
    const seen=new Set(l.rows.map(row=>row.id));
    const batch=result.rows.filter(row=>!seen.has(row.id));
    l.rows.push(...batch);
    if(l.raw && result.more)l.cursors[page+1]=result.next_before??result.rows.at(-1).id;
    let content;
    if(!batch.length){
      const message=result.more?"本批提交中没有匹配正文，可继续向前查找。":
        l.query.q.trim()?(page && l.query.scope==="body"?"后续提交中没有匹配的正文":"没有匹配的记录"):
        l.raw?"当天没有原始提交":"当前范围内没有匹配的去重提问。";
      content=l.rows.length?"":empty(result.empty_reason||message);
    }else if(l.raw){
      const rows=batch.map((r,i)=>{
        const preview='<button type="button" class="record-preview" data-action="recordDetail" data-value="'+(start+i)+'">'+esc(r.preview||"查看空正文")+'</button>';
        const who=[r.username,r.key].map(x=>esc(x||"—")).join("<br>");
        return [esc(r.id),esc(recordDate.format(new Date(r.at))),who,preview];
      });
      content=table(["事件 ID","提交时间","账号 / Key","原始提交 · 点击展开"],rows);
    }else content=questionCards(batch,start);
    if(!page||!start)l.host.innerHTML=content;
    else{
      l.host.querySelector(".audit-more")?.remove();
      if(batch.length){
        const fragment=document.createElement("template");
        fragment.innerHTML=content;
        const selector=l.raw?"tbody":"ol";
        l.host.querySelector(selector).append(...fragment.content.querySelector(selector).children);
      }
    }
    l.host.insertAdjacentHTML("beforeend",auditMore(result.more));
  }catch(err){
    if(!l.host.isConnected||request!==l.request)return;
    if(page)throw err;
    l.host.innerHTML='<p class="error">'+esc(err.message)+'</p>'+button("重试","recordPage",page);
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
