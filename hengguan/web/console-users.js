"use strict";

function consoleUsersPage(){
  const rows=state.data.users.map(user=>{
    const menus=user.role==="admin"?"全部菜单":user.menus.map(id=>pages[id][0]).join("、")||"尚未分配";
    return [esc(user.username),esc(roleLabel(user.role))+(user.studio?" · "+esc(user.studio):""),
      '<span class="account-menus">'+esc(menus)+'</span>',
      user.role==="admin"?"—":button("编辑菜单","editMenus",user.username,"link")];
  });
  return heading("管理中控台登录账号及其可访问的菜单。",button("新增用户","createUser","","btn primary"))+
    panel("登录账号",table(["用户名","角色","可访问菜单","操作"],rows),"","tablepanel");
}

function passwordInput(name, current=false){
  return input(name,"","password",'required maxlength="1024" '+(current?
    'autocomplete="current-password"':'minlength="12" autocomplete="new-password"'));
}

function openConsoleUserForm(user){
  const editable=user?.role==="viewer"?state.data.viewer_menus:state.data.assignable;
  const checks=editable.map(id=>'<label class="menu-option">'+
    input("menus",id,"checkbox",user?.menus.includes(id)?"checked":"")+esc(pages[id][0])+'</label>').join("");
  const account=user?field("用户名",input("username",user.username,"text","readonly")):
    field("用户名",input("username","","text",'required maxlength="80" autocomplete="off"'))+
    field("初始密码（至少 12 个字符）",passwordInput("password"))+
    field("角色",select("role","角色",[["member","普通用户"],["viewer","工作室查看者"],["admin","平台管理员（全部菜单）"]],user?.role||"member"))+
    field("工作室（查看者必填）",input("studio",user?.studio||"","text",'maxlength="100" autocomplete="organization"'));
  const hint=user?.role==="viewer"?"数据范围限于工作室「"+user.studio+"」。":
    "普通用户可访问所选菜单的全部工作室数据，并可执行菜单内的操作。";
  drawer(user?"编辑菜单权限":"新增用户",'<form class="formgrid" data-form="'+(user?"editMenus":"createUser")+'">'+
    account+'<fieldset class="menu-permissions"><legend>菜单权限</legend><p class="hint">'+esc(hint)+
    '</p><div class="menu-options">'+checks+'</div></fieldset>'+
    (user?'<p class="hint">保存后，该用户须重新登录。</p>':'')+
    '<p class="error form-error" role="alert"></p><button class="btn primary">'+(user?"保存权限":"创建用户")+'</button></form>');
  const role=document.querySelector('#inside [name="role"]');
  const studio=document.querySelector('#inside [name="studio"]')?.closest('label');
  const permissions=document.querySelector('#inside .menu-permissions');
  const sync=()=>{
    if(!role)return;
    const viewer=role.value==="viewer";
    studio.hidden=!viewer;
    role.form.elements.studio.required=viewer;
    permissions.hidden=role.value==="admin";
    permissions.querySelector(".hint").textContent=viewer?"仅可查看所填工作室的授权数据。":hint;
    for(const box of permissions.querySelectorAll("input")){
      box.disabled=viewer&&!state.data.viewer_menus.includes(box.value);
      box.closest("label").hidden=box.disabled;
    }
  };
  role?.addEventListener("change",sync); sync();
}

function openPasswordForm(){
  drawer("修改密码",'<form class="formgrid" data-form="password">'+
    field("当前密码",passwordInput("current_password",true))+
    field("新密码（至少 12 个字符）",passwordInput("new_password"))+
    field("确认新密码",passwordInput("confirmation"))+
    '<p class="hint">修改后，所有设备都需要使用新密码重新登录。</p>'+
    '<p class="error form-error" role="alert"></p><button class="btn primary">保存新密码</button></form>');
}

async function submitUserForm(form){
  const values=new FormData(form);
  if(form.dataset.form==="password"){
    const password=values.get("new_password");
    if(password!==values.get("confirmation"))throw new Error("两次输入的新密码不一致");
    await api("me/password","PUT",{current_password:values.get("current_password"),new_password:password});
    state.me=null;
    showLogin();
    notice("密码已修改，请使用新密码登录");
    return;
  }
  const creating=form.dataset.form==="createUser";
  const data={username:values.get("username"),menus:values.getAll("menus")};
  if(creating){
    data.role=values.get("role");
    data.studio=values.get("studio");
    data.password=values.get("password");
    if(data.role==="admin")data.menus=[];
  }
  await api(creating?"consoleUsers":"consoleUsers/menus",creating?"POST":"PUT",data);
  $("#dialog").close();
  form.reset();
  await loadPage();
  notice(creating?"用户已创建":"菜单权限已保存");
}
