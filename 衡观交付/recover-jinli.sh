#!/usr/bin/env bash
# Recover an existing ZIP-to-Git migration, including when Web is stopped.
set -Eeuo pipefail
umask 077
die() { echo "停止：$*" >&2; exit 1; }
trap 'echo "第 $LINENO 行执行失败，请保留本次输出。" >&2' ERR
[[ $(id -u) == 0 ]] || die '请使用 sudo bash recover-jinli.sh'
cd /opt/jinli-console-git/hengguan
[[ -s .env && -f compose.yml ]] || die '找不到之前迁移的生产目录'
exec 9>/run/lock/jinli-60287-upgrade.lock
flock -n 9 || die '已有升级任务运行'
mkdir -p runtime/online-update
exec 8>runtime/online-update/lock
flock -n 8 || die '宿主机正在检查更新，请稍后重试'
dc=(docker compose -f compose.yml)
web=$("${dc[@]}" ps -a -q web)
worker=$("${dc[@]}" ps -a -q worker)
[[ -n $web && -n $worker ]] || die '该目录没有对应的生产 Web 和 worker 容器'
volume_of() { docker inspect -f '{{range .Mounts}}{{if eq .Destination "/app/runtime/config"}}{{.Name}}{{end}}{{end}}' "$1"; }
volume=$(volume_of "$web")
[[ -n $volume && $(volume_of "$worker") == "$volume" ]] || die '现有两个容器未共用生产配置卷'
project=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$web")
[[ $volume == "${project}_db-config" ]] || die '配置卷与原项目不符'

echo '1/3 正在修正构建用代码的读取权限，并重建镜像'
# A clone under umask 077 produces 0700 directories and 0600 files. Limit
# access changes to tracked application assets; leave .env and runtime private.
git ls-files -z -- hg web skills | xargs -0 -r chmod a+r --
find hg web skills -type d -exec chmod a+rx -- {} +
export HG_BUILD_REVISION
HG_BUILD_REVISION=$(git rev-parse HEAD)
"${dc[@]}" build web worker

echo '2/3 正在用容器服务账号验证代码、配置卷和数据库'
probe='import os; from pathlib import Path; import hg.main, hg.worker
from hg.db import engine
assert os.getuid()==10001
Path("/app/web/index.html").read_bytes()
assert engine.dialect.name=="mysql"
with engine.connect() as c: print("MySQL:", c.exec_driver_sql("SELECT DATABASE()").scalar_one())'
"${dc[@]}" run --rm --no-deps -T --entrypoint python web -B -c "$probe"
if ! "${dc[@]}" up -d --no-build --wait --wait-timeout 180 web worker; then
    "${dc[@]}" ps -a >&2
    "${dc[@]}" logs --no-color --tail 45 web worker >&2
    die '新容器未就绪，请保留上面的启动日志'
fi
for svc in web worker; do
    id=$("${dc[@]}" ps -q "$svc")
    [[ $(volume_of "$id") == "$volume" ]] || die "$svc 配置卷不一致"
    label=$(docker inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$id")
    [[ $label == "$HG_BUILD_REVISION" ]] || die "$svc 运行镜像版本不一致"
done
"${dc[@]}" exec -T web python -c 'import json,urllib.request; h=json.load(urllib.request.urlopen("http://127.0.0.1:60287/health",timeout=5)); assert (h["status"],h["storage"])==("ok","mysql")'
echo 'Web 和 worker 已恢复，MySQL 健康检查通过。'
echo '3/3 正在恢复自动更新任务'
py=
for p in python3 python3.12 python3.11 python3.9 python3.8; do
    if "$p" -c 'import sys; sys.exit(sys.version_info < (3,8))' 2>/dev/null; then py=$(command -v "$p"); break; fi
done
[[ -n $py ]] || die '服务已启动，自动更新需要 Python 3.8 或更高版本'
"$py" - <<'PY'
import json,os,runpy
u=runpy.run_path("scripts/online-update.py")
s=json.loads(u["STATE"].read_text()) if u["STATE"].exists() else {}
s.pop("pending",None)
s.update(current=os.environ["HG_BUILD_REVISION"],failed="",installing=False,rolled_back=False,checked=0)
u["save"](u["STATE"],s)
PY
# Complete initial repository check before permitting a newer commit to install.
"${dc[@]}" exec -T web python -c 'from hg.updates import write; write("auto", False); write("install", "")'
flock -u 8
"$py" scripts/online-update.py --enable
"${dc[@]}" exec -T web python -c 'from hg.updates import write; write("auto", True)'
crontab -l | grep -F -- "$PWD/scripts/online-update.py" >/dev/null
echo "恢复完成，自动更新已开启。运行提交：${HG_BUILD_REVISION:0:12}"
