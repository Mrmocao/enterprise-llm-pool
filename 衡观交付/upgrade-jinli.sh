#!/usr/bin/env bash
# Run on the Linux Docker host serving the standard Jinli console on port 60287.
set -Eeuo pipefail
umask 077
export GIT_TERMINAL_PROMPT=0
die() { echo "停止：$*" >&2; exit 1; }
trap 'echo "执行失败（第 $LINENO 行），请把这行及上一条错误发给维护人员。" >&2' ERR
[[ $(id -u) == 0 ]] || die '请使用 sudo bash upgrade-jinli.sh'
command -v docker >/dev/null || die '请在原 Docker 宿主机上运行'
compose_ready() {
    docker compose up --help 2>/dev/null | grep -F -- '--wait' >/dev/null
}
if ! compose_ready; then
    # The updater invokes "docker compose" from cron. Expose an existing
    # standalone v2 executable through Docker's system plugin lookup as well.
    standalone=$(command -v docker-compose || true)
    plugin=/usr/local/lib/docker/cli-plugins/docker-compose
    if [[ -n $standalone && ! -e $plugin && ! -L $plugin ]] &&
       "$standalone" docker-cli-plugin-metadata >/dev/null 2>&1 &&
       "$standalone" up --help | grep -F -- '--wait' >/dev/null; then
        install -d -m 755 "${plugin%/*}"
        ln -s "$(readlink -f "$standalone")" "$plugin"
    fi
    if ! compose_ready; then
        if command -v apt-get >/dev/null; then
            apt-get update
            if apt-cache show docker-compose-plugin >/dev/null 2>&1; then
                DEBIAN_FRONTEND=noninteractive apt-get install -y docker-compose-plugin
            else
                DEBIAN_FRONTEND=noninteractive apt-get install -y docker-compose-v2
            fi
        elif installer=$(command -v dnf || command -v yum); then
            "$installer" install -y docker-compose-plugin
        fi
        compose_ready || die '当前软件源未提供支持 up --wait 的 Compose v2，请安装 Docker Compose 插件后重试'
    fi
fi
cron_unit() {
    local unit
    for unit in cron.service crond.service; do
        if [[ $(systemctl show -p LoadState "$unit") == LoadState=loaded ]]; then
            printf '%s\n' "$unit"
            return 0
        fi
    done
    return 1
}
command -v systemctl >/dev/null || die '请在使用 systemd 的 Docker 宿主机运行'
cron=$(cron_unit || true)
packages=()
command -v git >/dev/null || packages+=(git)
if [[ -z $cron ]] || ! command -v crontab >/dev/null; then
    if command -v apt-get >/dev/null; then packages+=(cron); else packages+=(cronie); fi
fi
if (( ${#packages[@]} )); then
    if command -v apt-get >/dev/null; then
        apt-get update
        DEBIAN_FRONTEND=noninteractive apt-get install -y "${packages[@]}"
    else
        installer=$(command -v dnf || command -v yum) || die '请安装 Git、crontab 和 cron 服务后重试'
        "$installer" install -y "${packages[@]}"
    fi
    systemctl daemon-reload
    cron=$(cron_unit) || die '安装后仍未找到 cron.service 或 crond.service'
fi
py=
for candidate in python3 python3.12 python3.11 python3.9 python3.8; do
    if "$candidate" -c 'import sys; sys.exit(sys.version_info < (3,8))' 2>/dev/null; then
        py=$(command -v "$candidate")
        break
    fi
done
[[ -n $py ]] || die '宿主机更新任务需要 Python 3.8 或更高版本'
systemctl enable --now "$cron"
systemctl is-active --quiet "$cron" || die "定时服务 $cron 尚未运行"
exec 9>/run/lock/jinli-60287-upgrade.lock
flock -n 9 || die '另一个升级脚本正在执行'

echo '1/4 正在核对线上实例'
ids=$(docker ps -q --filter label=com.docker.compose.service=web --filter publish=60287)
[[ -n $ids && $ids != *$'\n'* ]] || die '无法唯一识别 60287 端口上的 Web 容器'
web=$(docker inspect -f '{{.Id}}' "$ids")
project=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$web")
old=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' "$web")
files=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.config_files"}}' "$web")
[[ -s $old/.env && $files == "$old/compose.yml" ]] || die '现场使用定制配置或原 .env 缺失，需要核对挂载'
volume=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/app/runtime/config"}}{{.Name}}{{end}}{{end}}' "$web")
[[ -n $project && $volume == "${project}_db-config" ]] || die '实际配置卷与标准 Compose 部署不一致'
repo=/opt/jinli-console-git
url=https://github.com/Mrmocao/enterprise-llm-pool.git
new=$repo/hengguan
if [[ ! -e $repo ]]; then git clone --branch main "$url" "$repo"; fi
[[ $(git -C "$repo" remote get-url origin) == "$url" && $(git -C "$repo" branch --show-current 2>/dev/null || git -C "$repo" rev-parse --abbrev-ref HEAD) == main ]] || die '目标目录不是官方 main 检出'
[[ -z $(git -C "$repo" status --porcelain -- hengguan) ]] || die 'Git 部署目录有未提交的更改'
git -C "$repo" fetch --no-tags origin refs/heads/main
target=$(git -C "$repo" rev-parse FETCH_HEAD)
git -C "$repo" merge-base --is-ancestor HEAD "$target" || die '部署分支无法快进到 main'
if [[ $old != "$new" ]]; then
    normalize_compose() { sed -e 's/\r$//' -e '/^ *HG_BUILD_REVISION: /d' "$1"; }
    diff -q <(normalize_compose "$old/compose.yml") <(normalize_compose "$new/compose.yml") >/dev/null || die '旧 Compose 配置与标准版不同，请核对现场配置'
fi

echo '2/4 正在备份配置并准备 Git 部署目录'
backup=$(mktemp -d /var/backups/jinli-60287-XXXXXXXX)
install -m 600 "$old/.env" "$backup/production.env"
cp "$old/compose.yml" "$backup/compose.yml"
docker cp "$web:/app/runtime/config/." "$backup/config"
echo "配置备份位置：$backup"
if [[ $old != "$new" ]]; then install -m 600 "$old/.env" "$new/.env"; fi
cd "$new"
if ! grep -Fxq "COMPOSE_PROJECT_NAME=$project" .env; then
    printf '\nCOMPOSE_PROJECT_NAME=%s\n' "$project" >> .env
fi
unset COMPOSE_PROJECT_NAME
dc=(docker compose --project-directory "$new" -f "$new/compose.yml")
actual=$("${dc[@]}" ps -q web)
[[ -n $actual && $(docker inspect -f '{{.Id}}' "$actual") == "$web" ]] || die '新目录指向不同的 Compose 实例'
worker=$("${dc[@]}" ps -q worker)
[[ -n $worker ]] || die '原 worker 未运行，请先查看原服务日志'
# Compare the running settings to the configuration cron will actually use.
"$py" - "$web" "$new" <<'PY'
import json, subprocess, sys
web, base = sys.argv[1:]
def read(*args):
    return json.loads(subprocess.check_output(args))
old = read('docker','inspect',web)[0]
cfg = read('docker','compose','--project-directory',base,'-f',base+'/compose.yml','config','--format','json')
new = cfg['services']['web']
env = dict(v.split('=',1) for v in old['Config']['Env'] if '=' in v)
for k in env.keys() | new['environment'].keys():
    if k.startswith(('HG_','SUB2_')) and k != 'HG_BUILD_REVISION' and env.get(k) != new['environment'].get(k):
        sys.exit('现场运行配置与 .env 不一致，请核对变量 '+k)
ports = old['HostConfig']['PortBindings'].get('60287/tcp',[])
if len(ports)!=1 or len(new['ports'])!=1:
    sys.exit('请核对现场端口映射')
port = new['ports'][0]
if (str(port['published']),port.get('host_ip') or '0.0.0.0') != (ports[0]['HostPort'], ports[0]['HostIp'] or '0.0.0.0'):
    sys.exit('新配置会改变对外访问地址，已停止')
PY

echo '3/4 正在通过官方更新程序升级 Web 和 worker'
db_check='from hg.db import engine
with engine.connect() as c:
 print((engine.dialect.name,engine.url.host,engine.url.port,c.exec_driver_sql("SELECT DATABASE()").scalar_one()))'
before=$("${dc[@]}" exec -T web python -c "$db_check")
# Older ZIP images lack the updates module. Bootstrap from the host checkout
# using the same installer and image rollback as subsequent scheduled upgrades.
"$py" - "$target" <<'PY'
import fcntl, json, runpy, sys
u = runpy.run_path("scripts/online-update.py")
u["protect_checkout"]()
u["DATA"].mkdir(parents=True, exist_ok=True)
with (u["DATA"] / "lock").open("a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    state = json.loads(u["STATE"].read_text()) if u["STATE"].exists() else {}
    if "pending" in state:
        u["rollback"](state)
    if any(u["revision"](service) != sys.argv[1] for service in ("web","worker")):
        try:
            u["install"](state, sys.argv[1])
        except Exception:
            if "pending" in state:
                u["rollback"](state)
            raise
PY
after=$("${dc[@]}" exec -T web python -c "$db_check")
[[ $after == "$before" ]] || die '升级后连接的 MySQL 与升级前不同，请检查配置备份'
"${dc[@]}" exec -T web python -c 'from hg.updates import write; import uuid; write("check", uuid.uuid4().hex); write("auto", True)'
"$py" scripts/online-update.py --enable
after=$("${dc[@]}" exec -T web python -c "$db_check")
[[ $after == "$before" ]] || die '升级后连接的 MySQL 与升级前不同，请检查配置备份'

echo '4/4 正在验证运行提交、自动更新开关和定时任务'
for service in web worker; do
    id=$("${dc[@]}" ps -q "$service")
    revision=$(docker inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$id")
    [[ $revision == "$target" ]] || die "$service 运行提交与目标不一致，请重试并检查 runtime/online-update/updater.log"
done
"${dc[@]}" exec -T web python -c 'from hg.updates import read; import sys,time; s=read("status",{}); sys.exit(0 if read("auto",False) and s.get("latest")==s.get("current")==sys.argv[1] and time.time()-s.get("seen",0)<240 else 1)' "$target"
crontab -l | grep -F -- "$new/scripts/online-update.py" >/dev/null
echo "升级成功，自动更新已开启。当前提交：${target:0:12}"
