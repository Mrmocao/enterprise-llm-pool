"use strict";
const updateRepo = "https://github.com/Mrmocao/enterprise-llm-pool";
function commitLink(sha) {
  return /^[0-9a-f]{40}$/.test(sha || "") ?
    '<a href="'+updateRepo+'/commit/'+sha+'" target="_blank" rel="noopener">'+sha.slice(0,10)+'</a>' : "尚未记录";
}
function updatesPage() {
  const d = state.data;
  const when = d.checked ? new Date(d.checked * 1000).toLocaleString("zh-CN") : "尚未检查";
  const rows = [["运行版本", "v"+esc(d.version)], ["运行提交", commitLink(d.current)],
    ["GitHub main", (d.latest_version ? "v"+esc(d.latest_version)+" · " : "")+commitLink(d.latest)], ["最近检查", esc(when)]];
  let actions = d.online ? button("检查更新","update-check") : "";
  if(d.online && d.latest && d.latest !== d.current && !d.installing)
    actions += button("更新并重启","update-install",d.latest,"btn primary");
  const status = d.installing ? "正在构建或重启，页面将自动重连。" :
    d.online ? d.message : "更新任务未连接。请按 CentOS 在线更新说明启用宿主机任务。";
  return heading("从 GitHub 检查中控台版本，更新 Web 和采集服务。") +
    panel("当前版本", table(["项目","值"], rows)+'<p role="status">'+esc(status)+'</p><div class="btns">'+actions+
      '<a href="'+updateRepo+'/commits/main/" target="_blank" rel="noopener">查看提交记录</a></div>')+
    panel("自动更新",'<p>当前'+(d.auto?'已开启':'已关闭')+'。开启后，每五分钟检查 main，有新提交时自动构建并重启。</p>'+
      button(d.auto?"关闭自动更新":"开启自动更新","update-auto",d.auto?"off":"on"));
}
async function updateAction(action, value) {
  if(action === "update-auto"){
    if(value === "on" && !confirm("允许宿主机自动安装 main 的新提交并重启服务？")) return;
    await api("updates/auto","PUT",{enabled:value==="on"});
  } else if(action === "update-install"){
    if(!confirm("安装提交 "+value.slice(0,10)+" 并重启 Web 和采集服务？")) return;
    await api("updates/install","POST",{target:value});
    notice("更新请求已提交，宿主机将在下一轮处理");
  } else {
    await api("updates/check","POST",{});
    notice("已请求检查 GitHub，请稍候");
  }
  await loadPage();
}
let availableUpdate = "";
let badgeCheckedAt = 0;
function displayUpdateBadge(data) {
  availableUpdate = data.online && data.latest && data.latest !== data.current ? " · 有更新" : "";
  const badge = document.querySelector("[data-version-notice]");
  if(badge) badge.textContent = availableUpdate;
}
let checkingUpdateStatus = false;
setInterval(async () => {
  if(checkingUpdateStatus || document.hidden || !hasMenu("updates")) return;
  if(state.page !== "updates" && Date.now() - badgeCheckedAt < 60000) return;
  badgeCheckedAt = Date.now();
  const sequence = state.seq;
  checkingUpdateStatus = true;
  try {
    const data = await api("updates");
    displayUpdateBadge(data);
    if(sequence === state.seq && state.me && state.page === "updates"){
      if(deployment.version && data.version !== deployment.version) { location.reload(); return; }
      if(JSON.stringify(state.data) !== JSON.stringify(data)) { state.data=data; render(); }
    }
  } catch { /* Poll again after the Web container restarts. */ }
  finally { checkingUpdateStatus = false; }
}, 5000);
