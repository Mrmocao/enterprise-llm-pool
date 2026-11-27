"use strict";

const archiveFilters = {period: "week", start_day: "", owner: "", offset: 0};
const archiveStates = {queued:"排队中", running:"生成中", generated:"已归档", failed:"生成失败", no_evidence:"无证据"};
const archiveBasis = {sql_prompts:"提问主题", questions:"工作主题", fragments:"审计片段主题（待核实）", usage:"用量摘要", none:"无证据"};

function evidenceDates(record){
  const first=String(record.evidence_first||"").slice(0,10);
  const last=String(record.evidence_last||"").slice(0,10);
  if(!first&&!last)return "";
  return "依据日期 "+(first&&last&&first!==last?first+" 至 "+last:first||last);
}

function llmSettings(config) {
  const toggle = (name, label) => '<label class="llm-toggle"><input type="checkbox" name="'+name+'" '+(config[name]?'checked':'')+'>'+label+'</label>';
  const controls = [
    field("API 地址", input("base_url",config.base_url,"url",'required placeholder="https://…/v1"')),
    field("模型名称", input("model",config.model,"text",'required autocomplete="off"')),
    field("API Key", input("api_key","","password",'autocomplete="new-password" placeholder="'+(config.has_key?'已配置，留空保留':'填写模型服务凭据')+'"')),
    field("请求超时（秒）", input("timeout",config.timeout,"number","required step=1 min=5 max=300")),
    field("单次输入字符上限", input("max_chars",config.max_chars,"number","required step=1 min=1024 max=100000"))
  ];
  const fields='<div class="sourceFields">'+controls.join("")+'</div><div class="llm-schedule">'+toggle("weekly_enabled","自动归档周报")+toggle("monthly_enabled","自动归档月报")+'</div>';
  const form='<form data-form="llmConfig" class="formgrid">'+fields+'<p class="hint">运行时区为 Asia/Shanghai。首次开启某个周期时，会补入最近一个已结束的自然周或自然月。每期每人最多生成一份，输入会去重并脱敏后提交给模型。</p><p class="hint">更换 API 地址时，请为新地址填写对应密钥。留空将清除旧地址的密钥。</p><div class="btns"><button class="btn primary" name="mode" value="save">保存模型配置</button><button class="btn" name="mode" value="test">测试 API 连接</button></div><p class="hint" role="status" data-result></p><p class="error form-error" role="alert"></p></form>';
  const path='<small class="skill-path">'+esc(config.skill_path)+'</small>';
  const editor='<form data-form="llmSkill" data-hash="'+esc(config.skill_hash)+'" class="formgrid">'
    + field("技能文件（含 YAML 文件头）", '<textarea name="text" rows="15" required spellcheck="false">'+esc(config.skill_text)+'</textarea>')
    + '<div class="btns"><button class="btn primary" value="save">保存技能文件</button><button class="btn" value="restore" formnovalidate '+(!config.skill_custom?'hidden':'')+'>恢复随包提示词</button></div><p class="hint" role="status" data-result></p><p class="error form-error" role="alert"></p></form>';
  return panel("LLM 模型配置",form)+panel("审计总结技能",editor,path);
}

async function submitLlmForm(form,mode) {
  const fields=form.elements;
  const result=form.querySelector("[data-result]");
  form.querySelector(".form-error").textContent="";
  result.textContent="";
  if(form.dataset.form==="llmSkill") {
    const restore=mode==="restore";
    const saved=await api("settings/llm/skill","PUT",{text:restore?null:fields.text.value,previous_hash:form.dataset.hash});
    const hash=saved.skill_hash || saved.hash;
    if(!hash)throw new Error("服务未返回技能版本，请刷新后核对已保存内容。");
    form.dataset.hash=hash;
    if(restore)fields.text.value=saved.skill_text;
    form.querySelector('[value="restore"]').hidden=!saved.skill_custom;
    result.textContent=restore?"已恢复随包提示词":"技能文件已保存";
    return;
  }
  const draft={base_url:fields.base_url.value.trim(),model:fields.model.value.trim(),timeout:Number(fields.timeout.value),
    max_chars:Number(fields.max_chars.value),weekly_enabled:fields.weekly_enabled.checked,monthly_enabled:fields.monthly_enabled.checked};
  if(fields.api_key.value.trim())draft.api_key=fields.api_key.value.trim();
  if(mode==="test"){
    result.textContent="正在测试当前表单的 API 连接…";
    try{
      const response=await api("settings/llm/test","POST",draft);
      if(response.ok===false)throw new Error(response.message || "连接测试失败");
      result.textContent="连接测试通过"+(response.model?" · "+response.model:"")+(response.elapsed_ms!=null?" · "+fmt(response.elapsed_ms)+" ms":"");
    }catch(err){result.textContent="";throw err;}
    return;
  }
  const saved=await api("settings/llm","PUT",draft);
  fields.api_key.value="";
  fields.api_key.placeholder=saved.has_key?"已配置，留空保留":"填写模型服务凭据";
  result.textContent="模型配置已保存";
}

function archivePath(){
  const p=new URLSearchParams({period:archiveFilters.period,offset:String(archiveFilters.offset),limit:"30"});
  if(archiveFilters.start_day)p.set("start_day",archiveFilters.start_day);
  if(archiveFilters.owner)p.set("owner",archiveFilters.owner);
  return "activity/history?"+p;
}

function historyView(controls){
  const data=state.data;
  const filter='<form data-form="archiveFilter" class="archive-filters">'
    +field("归档周期",select("period","归档周期",[["week","周报"],["month","月报"],["day","单日总结"]],archiveFilters.period))
    +field("周期起始日",input("start_day",archiveFilters.start_day,"date"))
    +field("员工工号",input("owner",archiveFilters.owner,"search",'placeholder="全部员工"'))
    +'<button class="btn">查询归档</button></form>';
  const rows=data.rows.map(row=>[esc(row.start_day)+" — "+esc(row.end_day),esc(row.name||row.owner)+'<small class="sub">'+esc(row.owner)+'</small>',
    esc(row.studio||"待分配"),esc(archiveBasis[row.basis]||"—")+(row.legacy?" · 历史版本":""),esc(archiveStates[row.state]||row.state),
    esc(row.updated||"—"),button("查看归档","archiveDetail",row.id,"link")]);
  const prev=archiveFilters.offset>0?button("上一页","archivePage",Math.max(0,archiveFilters.offset-data.limit)):"";
  const next=archiveFilters.offset+data.limit<data.total?button("下一页","archivePage",archiveFilters.offset+data.limit):"";
  return heading("按周期查看员工总结、生成状态和引用依据。",controls)
    +panel("历史归档",filter+(rows.length?table(["归档时段","员工 / 工号","工作室","总结类型","状态","生成时间","详情"],rows):empty("此范围暂无归档记录"))
       +'<div class="btns">'+prev+next+'</div>','<small>共 '+fmt(data.total)+' 条</small>');
}

let archiveRequest=0;
async function showArchive(id,requestedOffset=0){
  const route=state.seq,request=++archiveRequest,limit=30;
  const priorDialog=$("#dialog").open?$("#inside").firstElementChild:null;
  const row=await api("activity/history/"+encodeURIComponent(id)+"?refs_offset="+requestedOffset+"&refs_limit="+limit);
  if(route!==state.seq||request!==archiveRequest||(priorDialog&&(!priorDialog.isConnected||!$("#dialog").open)))return;
  const offset=Number(row.refs_offset||0),total=Number(row.refs_total??row.refs?.length??0);
  const topics=row.basis==='usage'?[]:(row.topics||[]).map(t=>'<li><strong>'+esc(t.theme)+'</strong> '+esc((t.evidence||[]).join("、"))+'</li>');
  const evidence=row.basis==="usage"?usageTable(row.refs||[]):frozenPromptRefs(row.refs||[],offset);
  const prev=offset>0?button("上一页证据","archiveRefs",Math.max(0,offset-limit)):"";
  const next=offset+limit<total?button("下一页证据","archiveRefs",offset+limit):"";
  const evidencePage=total?'<p class="hint">证据 '+(offset+1)+'–'+Math.min(offset+limit,total)+' / '+total+'</p>'+evidence+'<div class="btns">'+prev+next+'</div>':"";
  const retry=isAdmin()&&row.state==="failed"?button("重试生成","archiveRetry",id):"";
  const basis=archiveBasis[row.basis]||"归档总结";
  const range=evidenceDates(row);
  drawer((row.name||row.owner)+" · "+({week:"周报归档",month:"月报归档",day:"单日总结归档"})[row.period],
    '<p class="sub">'+esc(row.start_day)+' — '+esc(row.end_day)+(row.legacy?' · 历史版本':'')+' · 生成于 '+esc(row.updated||"—")+' · '+esc(row.model||"")+'</p><h3>'+esc(basis)+'</h3><p class="tag">'+esc(archiveStates[row.state]||row.state)+'</p>'
    +(range?'<p class="sub">'+esc(range)+'</p>':'')+(topics.length?'<ul>'+topics.join("")+'</ul>':'')+(row.error?'<p class="error">'+esc(row.error)+'</p>':'')
    +(evidence.length?'<h3>引用依据</h3>'+evidencePage:'')+retry);
  Object.assign($("#inside").dataset,{archiveId:id,archiveOffset:String(offset),owner:row.owner,period:row.period,start:row.start_day});
  if(requestedOffset>0)$("#inside .evidence")?.scrollIntoView({block:"start"});
}
