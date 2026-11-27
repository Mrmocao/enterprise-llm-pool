"use strict";
function database(){
  const d=state.data, saved=d.configured||{};
  const active=d.current?d.current.host+":"+d.current.port+" / "+d.current.database:"等待首次配置";
  const fields=[
    field("MySQL 主机",input("host",saved.host||"","text",'required placeholder="主机名或 IP"')),
    field("端口",input("port",saved.port||3306,"number",'required min="1" max="65535"')),
    field("专用数据库名",input("database",saved.database||"","text",'required placeholder="hengguan_v4"')),
    field("数据库用户",input("username",saved.username||"","text","required")),
    field("数据库密码",input("password","","password",'autocomplete="new-password" placeholder="'+(saved.has_password?"同一目标留空可沿用密码":"填写 MySQL 密码")+'"'))
  ];
  return heading("配置中控台保存用量、审计和管理数据的 MySQL 专库。")
    +panel("MySQL 连接",'<form class="formgrid" data-form="database"><p>当前连接　<strong>'+esc(active)+'</strong></p>'
    +'<p class="hint" data-db-state>'+esc(d.pending?"连接已保存。请运维先重启 Web，再启动 worker，然后刷新本页。已有专库使用该库原有的中控台账号登录。":d.managed?"正在使用网页保存的连接。":d.setup?"首次配置期间仅开放本页。请测试并保存连接，重启服务后即可进入工作台。":"正在使用部署环境中的连接。")+'</p>'
    +'<div class="sourceFields">'+fields.join("")+'</div><p class="hint">使用已创建的 hengguan_ 专库。保存后重启 Web 和 worker；切换到空库将初始化新的中控台，原库数据需单独迁移。</p>'
    +'<div class="btns"><button class="btn" value="test">测试连接</button><button class="btn primary" value="save">保存连接配置</button></div>'
    +'<p role="status" data-result></p><p class="error form-error" role="alert"></p></form>');
}

async function submitDatabase(form,mode){
  const data=Object.fromEntries(new FormData(form));
  data.port=Number(data.port);
  const result=form.querySelector("[data-result]");
  result.textContent="正在验证 MySQL 连接…";
  try{
    if(mode==="test"){
      await api("database/test","POST",data);
      result.textContent="连接成功，已核对目标专库。";
    }else{
      const saved=await api("database","PUT",data);
      if(form.isConnected){
        state.data=saved;render();
        if(saved.pending)document.querySelector("[data-db-state]").scrollIntoView({block:"nearest"});
        notice("数据库连接配置已保存");
      }
    }
  }catch(err){result.textContent="";throw err;}
}

function platforms(){
  const rows=state.data.items;
  const body=rows.map(r=>'<article class="rowitem"><div class="pair"><div><strong>'+esc(r.name)+'</strong><p class="sub">'+esc(r.host||"尚未配置")+':'+esc(r.port)+' / '+esc(r.database||"—")+'</p></div><span class="tag">'+(r.enabled?"已启用":"已暂停")+'</span></div><div class="btns block-note">'+button("编辑","platformEdit",r.id)+button("测试连接","platformTest",r.id)+button("采集与对账","platformOps",r.id)+button(r.enabled?"暂停采集":"恢复采集","platformToggle",r.id,"link")+'</div></article>').join("");
  return heading("维护来源连接，核查采集水位与每日对账。",button("新增平台","platformNew","","btn primary"))+panel("来源平台",body||empty("暂无来源平台"));
}
function platformForm(r={}){
  const controls=[
    field("平台名称",input("name",r.name,"text","required maxlength=120")),
    field("主机",input("host",r.host,"text","required")),
    field("端口",input("port",r.port||5432,"number","required min=1 max=65535")),
    field("数据库",input("database",r.database||"sub2api","text","required")),
    field("用户名",input("username",r.username,"text","required")),
    field("密码",input("password","","password",r.id?'placeholder="留空保留已存凭据" autocomplete="new-password"':'required autocomplete="new-password"')),
    field("SSL 模式",select("sslmode","SSL 模式",["disable","allow","prefer","require","verify-ca","verify-full"].map(s=>[s,s]),r.sslmode||"prefer"))
  ];
  return '<form data-form="platform" data-id="'+esc(r.id||"")+'" class="formgrid"><div class="sourceFields">'+controls.join("")+'</div><p class="error form-error"></p><button class="btn primary">保存平台</button></form>';
}
function platformOps(r){
  return '<div class="stack">'+table(["数据流","游标","水位","状态","错误"],r.progress.map(p=>[esc(p.stream),esc(p.cursor),esc(p.watermark||"—"),esc(p.status),esc(p.error||"—")]))+button("立即采集下一批","collect",r.id)+'<form data-form="sourceDay" class="formgrid" data-id="'+esc(r.id)+'">'+field("核对或补采的北京时间日期",input("day","","date","required"))+'<div class="btns"><button class="btn" name="mode" value="reconcile">按日对账</button><button class="btn" name="mode" value="replay">补采此日</button></div><p class="error form-error"></p></form><div id="source-result" role="status"></div></div>';
}
function roster(){
  const d=state.data,users=d.employees;
  return heading("按工号更新工作室，核对账号和 Key 的归属。",button("维护员工","employeeNew")+button("绑定来源身份","binding","","btn primary"))
    +panel("工作室名册",table(["姓名","工号","工作室"],users.map(e=>[esc(e.name),esc(e.emp_no),esc(e.studio||"待分配")])),'<div class="btns"><a class="btn" href="/api/roster/template.csv">下载模板</a>'+button("上传 CSV","rosterUpload")+'</div>',"tablepanel")
    +panel("身份绑定",table(["平台","来源类型","来源 ID","员工工号"],d.bindings.map(b=>[esc(b.platform_id),b.kind==="account"?"平台账号":"API Key",esc(b.source_id),esc(b.emp_no)])),"","tablepanel");
}
function employeeForm(){
  return '<form data-form="employee" class="formgrid">'+field("工号（已有工号将更新）",input("emp_no","","text","required"))+field("姓名",input("name","","text","required"))+field("工作室",input("studio","","text"))+'<p class="error form-error"></p><button class="btn primary">保存员工</button></form>';
}
function bindingForm(){
  const d=state.data;
  state.identities=[...d.accounts.map(x=>({...x,kind:"account"})),...d.keys.map(x=>({...x,kind:"key"}))];
  const opts=state.identities.map((s,i)=>[i,s.platform_id+" · "+(s.kind==="account"?"账号":"Key")+" "+s.source_id+" · "+(s.name||"")]);
  if(!opts.length)return empty("请先采集来源平台的账号与 Key");
  return '<form data-form="binding" class="formgrid">'+field("来源身份",select("sourceIndex","来源身份",opts,0))+field("归属员工",select("emp_no","归属员工",[["","解除绑定"],...d.employees.map(e=>[e.emp_no,e.name+" · "+e.emp_no])]))+'<p class="hint">共用平台账号的 Key 可单独归属员工。</p><p class="error form-error"></p><button class="btn primary">保存绑定</button></form>';
}
function updateBinding(form){
  if(!form)return;
  const i=state.identities[Number(form.elements.sourceIndex.value)];
  form.elements.emp_no.value=state.data.bindings.find(b=>b.platform_id===i.platform_id&&b.source_id===i.source_id&&b.kind===i.kind)?.emp_no||"";
}
function importForm(){
  return '<form data-form="roster" class="formgrid">'+field("UTF-8 CSV 名册",'<input type="file" name="file" accept=".csv,text/csv" required>')+'<p class="hint">表头为“工号,工作室”。预览通过后整批更新。</p><button class="btn">预览变更</button><p class="error form-error"></p></form><div id="roster-preview"></div><button id="apply-roster" disabled class="btn primary" data-action="applyRoster">确认导入</button>';
}
const simSamples={single:"请核对会议纪要。",batch:["请整理议程。","请列出负责人。"],mixed:[{type:"text",text:"请检查图像。"}, {type:"image_url",image_url:{url:"https://example.invalid/example.png"}}]};
function setSample(code){$("#sim-input").value=JSON.stringify(simSamples[code],null,2);}
function simulator(){
  const d=state.data;
  const left='<form data-form="simulator" class="formgrid">'+field("模型",input("model",d.model||"omni-moderation-latest","text","required"))+field("请求样例",select("sample","请求样例",[["single","单条文本"],["batch","文本批次"],["mixed","图文片段"]],"single"))+field("input（JSON）",'<textarea id="sim-input" name="input" rows="7" required>'+esc(JSON.stringify(simSamples.single))+'</textarea>')+'<p class="error form-error"></p><button class="btn primary">发送请求</button></form>';
  return heading("验证 Sub2 兼容审核请求和响应。")+'<div class="simContent"><div class="grid">'+panel("模拟请求",left)+panel("实际响应",'<div id="sim-result" aria-live="polite">'+empty("发送请求后查看 HTTP 状态、耗时及 JSON")+'</div>')+'</div>'+panel("Sub2 接入说明",'<p>在 Sub2 后台选择兼容 OpenAI 的内容审核接口，使用服务所在机器可达的地址。</p>'+table(["参数","配置"],[["审核端点",esc(d.endpoint)],["模型",esc(d.model)],["认证",esc(d.auth)]]))+'</div>';
}
async function adminAction(action,v){
  const platform=()=>state.data.items.find(x=>String(x.id)===v);
  switch(action){
    case "platformNew":drawer("新增平台",platformForm());return;
    case "platformEdit":drawer("编辑平台",platformForm(platform()));return;
    case "platformOps":drawer(platform().name+" · 采集与对账",platformOps(platform()));return;
    case "platformToggle":await api("platforms/"+encodeURIComponent(v),"PATCH",{enabled:!platform().enabled});await loadPage();notice("采集状态已更新");return;
    case "platformTest":{
      const r=await api("platforms/"+encodeURIComponent(v)+"/test","POST",{});
      drawer("连接测试",'<p class="tag">连接成功</p><pre>'+esc(JSON.stringify(r,null,2))+'</pre>');return;}
    case "collect":{
      const r=await api("platforms/"+encodeURIComponent(v)+"/collect","POST",{});
      $("#source-result").innerHTML='<h3>采集结果</h3><pre>'+esc(JSON.stringify(r,null,2))+'</pre>';return;}
    case "employeeNew":drawer("维护员工",employeeForm());return;
    case "binding":drawer("绑定来源身份",bindingForm());updateBinding($('[data-form="binding"]'));return;
    case "rosterUpload":state.importCsv=null;drawer("导入工作室名册",importForm());return;
    case "applyRoster":{
      if(!state.importCsv)return;
      const r=await api("roster/apply","POST",{csv:state.importCsv});
      if(!r.applied){showPreview(r);return;}
      $("#dialog").close();state.importCsv=null;await loadPage();notice("已更新 "+r.changes.length+" 条归属");return;}
  }
}
function showPreview(r){
  const errs=r.errors.map(e=>["第 "+fmt(e.line)+" 行",esc(e.reason)]);
  const changes=r.changes.map(c=>[esc(c.emp_no),esc(c.name),esc(c.before||"待分配"),esc(c.after)]);
  $("#roster-preview").innerHTML=errs.length?panel("请修正以下记录",table(["位置","原因"],errs)):panel("预览变更",table(["工号","姓名","原工作室","新工作室"],changes));
  $("#apply-roster").disabled=!!errs.length||!changes.length;
}
async function submitForm(form){
  const data=Object.fromEntries(new FormData(form));
  switch(form.dataset.form){
    case "archiveFilter":
      Object.assign(archiveFilters,{period:data.period,start_day:data.start_day,owner:data.owner.trim(),offset:0});
      await loadPage();return;
    case "sourceDay":{
      const path="platforms/"+encodeURIComponent(form.dataset.id),replay=form.dataset.mode==="replay";
      const r=await api(path+(replay?"/collect":"/reconcile?day="+encodeURIComponent(data.day)),replay?"POST":"GET",replay?{day:data.day}:undefined);
      $("#source-result").innerHTML='<h3>'+(replay?"补采结果":(r.matched?"对账一致":"存在差额"))+'</h3><pre>'+esc(JSON.stringify(r,null,2))+'</pre>';return;}
    case "settings":
      data.email_enabled=form.elements.email_enabled.checked;
      for(const k in data)if(k!=="email_enabled")data[k]=Number(data[k]);
      await api("settings/budget","PUT",data);notice("系统配置已保存");return;
    case "rules":
      if((Number(data.night_end)-Number(data.night_start)+24)%24 < Number(data.night_hours))
        throw new Error("连续调用小时数必须在所选夜间时段内");
      for(const key of Object.keys(data))if(key!=="night_enabled")data[key]=Number(data[key]);
      data.night_enabled=form.elements.night_enabled.checked;
      {const saved=await api("rules","PUT",data);
      if(form.isConnected){
        state.data=saved;
        for(const el of form.querySelectorAll("input[name]")){
          if(el.type==="checkbox")el.defaultChecked=saved[el.name];
          else el.defaultValue=String(saved[el.name]);
        }
        updateRuleChanges(form);
        notice("异常触发规则已保存");
      }
      return;}
    case "platform":{
      const id=form.dataset.id;data.port=Number(data.port);if(id&&!data.password)delete data.password;
      await api(id?"platforms/"+encodeURIComponent(id):"platforms",id?"PATCH":"POST",data);break;}
    case "employee":await api("employees","POST",data);break;
    case "binding":{
      const i=state.identities[Number(data.sourceIndex)];
      await api("bindings","POST",{platform_id:i.platform_id,source_id:i.source_id,kind:i.kind,emp_no:data.emp_no});break;}
    case "simulator":{
      let input;try{input=JSON.parse(data.input);}catch{throw new Error("input 必须为有效 JSON，请检查引号及括号。");}
      const out=await api("simulator","POST",{model:data.model,input});
      $("#sim-result").innerHTML='<p><span class="tag">HTTP '+esc(out.status)+'</span> · '+fmt(out.elapsed_ms)+' ms</p><pre>'+esc(JSON.stringify(out.body,null,2))+'</pre>';return;}
    case "roster":{
      const file=form.elements.file.files[0];if(!file)return;
      if(file.size>2000000)throw new Error("名册最多支持 2 MB");
      let content;try{content=new TextDecoder("utf-8",{fatal:true}).decode(await file.arrayBuffer());}catch{throw new Error("文件编码无效，请选择 UTF-8 CSV");}
      const r=await api("roster/preview","POST",{csv:content});state.importCsv=r.errors.length?null:content;showPreview(r);return;}
    default:return;
  }
  $("#dialog").close();await loadPage();notice("已保存");
}
