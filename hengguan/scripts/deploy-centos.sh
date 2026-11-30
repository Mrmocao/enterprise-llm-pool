#!/usr/bin/env bash
# Run from an extracted delivery package on a host with Docker Engine and Compose.
set -euo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

usage() {
    cat <<'HELP'
用法：bash scripts/deploy-centos.sh [deploy|restart|status|help]
  deploy   首次初始化 .env，构建并启动 Web 与采集服务（默认）
  restart  网页保存 MySQL 配置后，按顺序重启 Web 与采集服务
  status   查看容器和中控台健康状态
需要正在运行的 Docker Engine 以及 docker compose 插件。
HELP
}

action=${1:-deploy}
case "$action" in
    help|--help|-h) usage; exit 0 ;;
    deploy|restart|status) ;;
    *) usage >&2; exit 2 ;;
esac
[[ -f compose.yml && -f Dockerfile ]] || { echo '请从完整的 hengguan 交付目录运行。' >&2; exit 1; }
command -v docker >/dev/null && docker compose version >/dev/null || {
    echo '请先安装 Docker Engine 和 Docker Compose 插件。' >&2; exit 1;
}
docker info >/dev/null || { echo '请确认 Docker 服务已启动，且当前用户可以访问 Docker。' >&2; exit 1; }

init_env() {
    [[ ! -e .env ]] || return 0
    # The encryption key must survive upgrades. A missing file on an existing
    # installation should be restored instead of generating a different key.
    local project=${COMPOSE_PROJECT_NAME:-$(basename "$PWD")}
    if [[ -n "$(docker volume ls -q --filter "label=com.docker.compose.project=$project" --filter 'label=com.docker.compose.volume=db-config')" ]]; then
        echo '发现已有数据库配置卷，请先恢复对应的 .env（含原 HG_SECRET_KEY）。' >&2
        exit 1
    fi
    command -v openssl >/dev/null || { echo '首次初始化需要 openssl。' >&2; exit 1; }
    local key password simulator_key
    key=$(openssl rand -base64 32 | tr '+/' '-_')
    password=$(openssl rand -hex 20)
    simulator_key=$(openssl rand -hex 32)
    tmp_env=$(mktemp .env.setup.XXXXXX)
    trap 'rm -f -- "$tmp_env"' EXIT
    cat >"$tmp_env" <<ENV
HG_DATABASE_URL=
HG_SESSION_COOKIE_NAME=hg_$(openssl rand -hex 8)
HG_SECRET_KEY=$key
HG_ADMIN_USERNAME=admin
HG_ADMIN_PASSWORD=$password
SUB2_MOCK_KEY=$simulator_key
SUB2_GUARD_KEY=
ENV
    # Publish a complete file atomically; preserve a concurrent deploy's file.
    if ln -- "$tmp_env" .env; then
        echo '已创建仅当前用户可读写的 .env。登录名为 admin，初始密码见 HG_ADMIN_PASSWORD。请备份该文件。'
    elif [[ ! -f .env ]]; then
        exit 1
    fi
    rm -f -- "$tmp_env"
    trap - EXIT
}

compose=(docker compose -f compose.yml)
health() {
    "${compose[@]}" exec -T web python -c "import json,urllib.request; print(json.load(urllib.request.urlopen('http://127.0.0.1:60287/health',timeout=4))['status'])"
}

if [[ $action == deploy ]]; then init_env; fi
[[ -f .env ]] || { echo '请先执行 deploy。' >&2; exit 1; }
"${compose[@]}" config --quiet
case "$action" in
    deploy)
        if command -v git >/dev/null && git rev-parse --show-toplevel >/dev/null 2>&1 && [[ -z "$(git status --porcelain -- .)" ]]; then
            HG_BUILD_REVISION=$(git rev-parse HEAD)
            export HG_BUILD_REVISION
        fi
        "${compose[@]}" up --build -d ;;
    restart) "${compose[@]}" stop worker; "${compose[@]}" up -d --no-deps --force-recreate web ;;
    status) "${compose[@]}" ps; health; exit ;;
esac

for ((attempt=0; attempt<60; attempt++)); do
    state=$(health 2>/dev/null) || state=''
    if [[ $state == ok || $state == setup ]]; then
        if [[ $action == restart ]]; then "${compose[@]}" up -d --no-deps --force-recreate worker; fi
        "${compose[@]}" ps
        if [[ $state == setup ]]; then
            echo '请登录「管理 → 中控台数据库」保存 MySQL 专库连接，然后执行 bash scripts/deploy-centos.sh restart。'
        fi
        echo "服务器本机入口 http://$("${compose[@]}" port web 60287)/"
        exit 0
    fi
    sleep 2
done
echo 'Web 健康检查超时。请在项目目录执行 docker compose logs --tail=80 web worker 查看原因。' >&2
exit 1
