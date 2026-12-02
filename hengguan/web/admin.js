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
let rosterSection="employees";
function roster(){
  const d=state.data;
  const top=heading("管理员工名册，将来源账号或 API Key 绑定到员工。",
    segments({employees:"工作室名册",bindings:"身份绑定"},rosterSection,"rosterSection"));
  if(rosterSection==="bindings"){
    state.identities=[...d.accounts.map(x=>({...x,kind:"account"})),...d.keys.map(x=>({...x,kind:"key"}))];
    const owners=new Map(d.bindings.map(b=>[bindingKey(b),b.emp_no]));
    const people=new Map(d.employees.map(e=>[e.emp_no,e]));
    const rows=state.identities.map((source,index)=>{
      const owner=owners.get(bindingKey(source)),person=people.get(owner);
      const actions=button(owner?"编辑":"绑定员工","bindingEdit",index,"link")+(owner?button("解除","bindingRemove",index,"link"):"");
      return [esc(d.platform_names[source.platform_id]||source.platform_id),source.kind==="account"?"平台账号":"API Key",
        esc(source.source_id_text),esc(source.name),esc(owner||"未直接绑定"),esc(person?.name),esc(person?.studio),actions];
    });
    return top+panel("身份绑定",table(["平台","类型","来源 ID","来源名称","员工工号","姓名","工作室","操作"],rows),
      '<div class="btns">'+button("新增绑定","binding","","btn primary")+button("按工号自动匹配","bindingAutoMatch")+'<a class="btn" href="/api/bindings.csv">导出全部来源身份</a>'+button("导入绑定 CSV","bindingImport")+'</div>',"tablepanel");
  }
  const rows=d.employees.map(e=>[esc(e.name),esc(e.emp_no),esc(e.studio||"待分配"),button("编辑","employeeEdit",e.emp_no,"link")+button("删除","employeeDelete",e.emp_no,"link")]);
  return top+panel("工作室名册",table(["姓名","工号","工作室","操作"],rows),
    '<div class="btns">'+button("新增员工","employeeNew","","btn primary")+'<a class="btn" href="/api/roster.csv">下载全量数据</a><a class="btn" href="/api/roster/template.csv">下载模板</a>'+button("导入 CSV","rosterUpload")+'</div>',"tablepanel");
}
function employeeForm(employee={}){
  return '<form data-form="employee" data-emp-no="'+esc(employee.emp_no||"")+'" class="formgrid">'+field("工号",input("emp_no",employee.emp_no||"","text",employee.emp_no?'required readonly':'required'))+field("姓名",input("name",employee.name||"","text","required"))+field("工作室",input("studio",employee.studio||"","text"))+'<p class="error form-error"></p><button class="btn primary">保存员工</button></form>';
}
function bindingKey(s){return JSON.stringify([s.platform_id,s.kind,s.source_id_text]);}
function bindingForm(selectedIndex){
  const d=state.data;
  if(!state.identities.length)return empty("请先在平台管理采集来源账号和 Key");
  if(!d.employees.length)return empty("请先在工作室名册中新增或导入员工");
  const opts=state.identities.map((s,i)=>[i,(d.platform_names[s.platform_id]||s.platform_id)+" · "+(s.kind==="account"?"账号":"Key")+" "+s.source_id_text+" · "+s.name]);
  const sourceSelect=selectedIndex===undefined?opts:[opts[Number(selectedIndex)]];
  return '<form data-form="binding" class="formgrid">'+field("来源身份",select("sourceIndex","来源身份",sourceSelect,selectedIndex??0))+
    field("归属员工",select("emp_no","归属员工",[["","请选择员工"],...d.employees.map(e=>[e.emp_no,e.emp_no+" · "+e.name+" · "+(e.studio||"待分配")])]))+
    '<p class="hint">个人账号可以直接绑定。多人共用账号时，可把各自的 API Key 绑定到对应员工；Key 的绑定优先。</p><p class="error form-error" role="alert"></p><button class="btn primary">保存绑定</button></form>';
}
function updateBinding(form){
  if(!form)return;
  const key=bindingKey(state.identities[Number(form.elements.sourceIndex.value)]);
  form.elements.emp_no.value=state.data.bindings.find(b=>bindingKey(b)===key)?.emp_no||"";
}
function importForm(){
  return '<form data-form="roster" class="formgrid">'+field("UTF-8 CSV 名册",'<input type="file" name="file" accept=".csv,text/csv" required>')+
    '<p class="hint">选择文件后自动预览。支持“工号,工作室”和“工号,姓名,工作室”。两列名册以工号显示姓名。已有工号和文件内重复工号会跳过。</p>'+
    '<button class="btn">重新预览</button><p class="error form-error" role="alert"></p></form>'+
    '<div id="roster-preview" class="previewRows" aria-live="polite"></div><button id="apply-roster" disabled class="btn primary" data-action="applyRoster">确认导入</button>';
}
function bindingImportForm(){
  return '<form data-form="bindingImport" class="formgrid">'+field("UTF-8 CSV 绑定清单",'<input type="file" name="file" accept=".csv,text/csv" required>')+
    '<p class="hint">请先下载绑定数据，按“平台ID,来源类型,来源ID,来源名称,员工工号”填写员工工号。空工号会跳过。</p>'+
    '<button class="btn">重新预览</button><p class="error form-error" role="alert"></p></form>'+
    '<div id="binding-preview" class="previewRows" aria-live="polite"></div><button id="apply-binding" disabled class="btn primary" data-action="applyBindings">确认导入绑定</button>';
}
function simulator(){
  const d=state.data;
  const form='<form data-form="simulator" class="formgrid">'+field("Guard 模型",input("model",d.model,"text","required"))+field("用户消息",'<textarea name="message" rows="4" required>Hello</textarea>')+'<p class="error form-error"></p><button class="btn primary">发送 Guard 请求</button></form>';
  return heading("模拟 Qwen3Guard 协议回包。有效请求固定返回 Safe，仅供联调。")+'<div class="simContent"><div class="grid">'+panel("模拟请求",form)+panel("实际响应",'<div id="sim-result" aria-live="polite">'+empty("发送请求后查看 HTTP 状态及 JSON")+'</div>')+'</div>'+panel("Sub2 Guard 节点配置",table(["参数","配置"],[["Base URL",esc(d.base_url)],["模型名称",esc(d.model)],["API Key",esc(d.auth)],["总超时","3000 毫秒"],["单片上限","4000 个 Unicode 字符"],["请求端点",esc(d.endpoint)]]))+'</div>';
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
    case "employeeNew":drawer("新增员工",employeeForm());return;
    case "employeeEdit":{
      const employee=state.data.employees.find(item=>item.emp_no===v);
      if(employee)drawer("编辑员工",employeeForm(employee));
      return;
    }
    case "employeeDelete":{
      const employee=state.data.employees.find(item=>item.emp_no===v);
      if(!employee || !window.confirm("确定删除员工“"+employee.name+"（"+employee.emp_no+"）”吗？其来源身份绑定也会解除。"))return;
      await api("employees?emp_no="+encodeURIComponent(v),"DELETE");
      await loadPage();notice("员工已删除");return;
    }
    case "rosterSection":rosterSection=v;render();return;
    case "binding":drawer("新增身份绑定",bindingForm());updateBinding($('[data-form="binding"]'));return;
    case "bindingEdit":drawer("编辑身份绑定",bindingForm(v));updateBinding($('[data-form="binding"]'));return;
    case "bindingRemove":{
      const source=state.identities[Number(v)];
      if(!window.confirm("解除 "+source.name+" 的员工绑定？"))return;
      await api("bindings","POST",{platform_id:source.platform_id,kind:source.kind,source_id:source.source_id_text,emp_no:""});
      await loadPage();notice("身份绑定已解除");return;
    }
    case "bindingAutoMatch":{
      if(!window.confirm("按来源账号和 API Key 名称中包含的工号自动建立唯一绑定？已有手工绑定不会覆盖。"))return;
      const result=await api("bindings/auto-match","POST",{apply:true});
      await loadPage();notice("自动绑定 "+result.applied_count+" 条，歧义 "+result.ambiguous.length+" 条，未匹配 "+result.unmatched.length+" 条");return;
    }
    case "bindingImport":state.bindingCsv=null;drawer("批量导入身份绑定",bindingImportForm());return;
    case "rosterUpload":state.importCsv=null;drawer("导入工作室名册",importForm());return;
    case "applyRoster":{
      if(!state.importCsv)return;
      const r=await api("roster/apply","POST",{csv:state.importCsv,add_only:true});
      if(!r.applied){showPreview(r);return;}
      $("#dialog").close();state.importCsv=null;await loadPage();notice("新增 "+r.changes.length+" 人，跳过 "+r.skipped+" 条重复记录");return;}
    case "applyBindings":{
      if(!state.bindingCsv)return;
      const r=await api("bindings/apply","POST",{csv:state.bindingCsv});
      if(!r.applied){showBindingPreview(r);return;}
      $("#dialog").close();state.bindingCsv=null;await loadPage();notice("新增或更新 "+r.changes.length+" 条绑定，跳过 "+r.skipped+" 条");return;
    }
  }
}
function showBindingPreview(r){
  const errs=r.errors.map(e=>["第 "+fmt(e.line)+" 行",esc(e.reason)]);
  const changes=r.changes.map(c=>[esc(c.platform_id),esc(c.kind==="account"?"平台账号":"API Key"),esc(c.source_id),esc(c.name),esc(c.before||"未绑定"),esc(c.emp_no)]);
  $("#binding-preview").innerHTML=errs.length?panel("请修正以下记录",table(["位置","原因"],errs)):panel("待写入 "+changes.length+" 条绑定，跳过 "+r.skipped+" 条",changes.length?table(["平台ID","类型","来源ID","来源名称","原员工","新员工"],changes):empty("没有需要写入的绑定"));
  $("#apply-binding").disabled=!!errs.length||!changes.length;
}
function showPreview(r){
  const errs=r.errors.map(e=>["第 "+fmt(e.line)+" 行",esc(e.reason)]);
  const changes=r.changes.map(c=>[esc(c.emp_no),esc(c.name),esc(c.after||"待分配")]);
  $("#roster-preview").innerHTML=errs.length?panel("请修正以下记录",table(["位置","原因"],errs)):panel("待新增 "+changes.length+" 人，跳过 "+r.skipped+" 条重复记录",changes.length?table(["工号","姓名","工作室"],changes):empty(r.skipped?"所有工号均已登记，无需导入":"文件中没有员工记录"));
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
    case "employee":await api("employees?mode="+(form.dataset.empNo?"edit":"create"),"POST",data);break;
    case "binding":{
      if(!data.emp_no)throw new Error("请选择归属员工");
      const i=state.identities[Number(data.sourceIndex)];
      await api("bindings","POST",{platform_id:i.platform_id,source_id:i.source_id_text,kind:i.kind,emp_no:data.emp_no});break;}
    case "quickBinding":{
      if(!data.emp_no)throw new Error("请选择归属员工");
      const i=quickBindingContext?.identities?.[Number(data.sourceIndex)];
      if(!i)throw new Error("来源身份已变化，请关闭窗口后重试");
      await api("bindings","POST",{platform_id:i.platform_id,source_id:i.source_id_text,kind:i.kind,emp_no:data.emp_no});
      break;}
    case "quickEmployeeBinding":{
      const i=quickBindingContext?.identities?.[Number(data.sourceIndex)];
      if(!i)throw new Error("来源身份已变化，请关闭窗口后重试");
      await api("employees?mode=create","POST",{emp_no:data.emp_no,name:data.name,studio:data.studio});
      await api("bindings","POST",{platform_id:i.platform_id,source_id:i.source_id_text,kind:i.kind,emp_no:data.emp_no});
      break;}
    case "simulator":{
      const out=await api("simulator?guard=true","POST",{model:data.model,messages:[{role:"user",content:data.message}],temperature:0,max_tokens:64,seed:42});
      $("#sim-result").innerHTML='<p><span class="tag">HTTP '+esc(out.status)+'</span> · '+fmt(out.elapsed_ms)+' ms</p><pre>'+esc(JSON.stringify(out.body,null,2))+'</pre>';return;}
    case "bindingImport":
    case "roster":{
      const binding=form.dataset.form==="bindingImport";
      const key=binding?"bindingCsv":"importCsv";
      const picker=form.elements.file, file=picker.files[0];
      state[key]=null;
      $(binding?"#apply-binding":"#apply-roster").disabled=true;
      const preview=$(binding?"#binding-preview":"#roster-preview");
      preview.textContent="";
      if(!file)return;
      if(file.size>2000000)throw new Error("文件最多支持 2 MB");
      picker.disabled=true;
      preview.textContent="正在读取 CSV…";
      try{
        let content;
        try{content=new TextDecoder("utf-8",{fatal:true}).decode(await file.arrayBuffer());}
        catch{throw new Error("文件编码无效，请选择 UTF-8 CSV");}
        const r=await api(binding?"bindings/preview":"roster/preview","POST",{csv:content,add_only:true});
        if(form.isConnected){
          state[key]=r.errors.length||!r.changes.length?null:content;
          if(binding)showBindingPreview(r);else showPreview(r);
        }
      }catch(err){preview.textContent="";throw err;}
      finally{picker.disabled=false;}
      return;}
    default:return;
  }
  $("#dialog").close();await loadPage();notice("已保存");
}
