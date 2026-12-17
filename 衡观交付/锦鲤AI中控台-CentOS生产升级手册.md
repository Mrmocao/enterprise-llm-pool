# 锦鲤AI中控台 · CentOS 生产升级手册

适用于已有生产中控台，从随包 Docker Compose 部署升级到 **v4.7.2**。采用同机维护窗口，提前构建镜像，停写备份，先启动 Web 验证原库，再启动 worker。维护期间中控台页面和内置 Guard 接口会短时中断。如果 Sub2 依赖该节点，先在 Sub2 确认节点离线时的处理策略，有备用节点可先切过去。

| 你的现场情况 | 采用的路径 |
| --- | --- |
| 官方 Git 检出、单机标准 Compose、已启用在线更新 | 在「管理 → 版本与更新」点击「检查更新」，核对目标提交，点「更新并重启」。自动安装已开启时，宿主机每五分钟检查一次。更新后按第 5 节验收。[首次启用与日志位置](../hengguan/README.md#centos-在线更新) |
| 已运行 `hengguan` 的 Web、worker 和 MySQL 专库 | 按第 1 至 5 节升级，保留现有管理员、名册、历史用量和配置。 |
| 首次安装中控台，只有 Sub2 在运行 | 解压交付包，进入 `hengguan/` 执行 `bash scripts/deploy-centos.sh deploy`，在管理页填写中控台专用 MySQL，保存后执行 `bash scripts/deploy-centos.sh restart`，再按第 5 节验收。 |
| 审计地址指向独立的 `sub2-audit-simulator/app.py` | 独立模拟器需要从同一提交更新脚本并重启其进程。若使用中控台内置模拟器，随 Web 一起升级。两种部署都按第 5 节从 Sub2 所在网络测试。 |
| 现网用 systemd、定制镜像、外置密钥或多个副本 | 沿用原服务管理和密钥注入方式。先确认所有 Web、worker 写入者和实际配置目录，按相同的备份、单 Web 验收、恢复采集顺序切换。以下命令针对随包的单机 Compose。 |

## 1. 在停机前确认当前实例

在生产 CentOS 的同一个 Bash 会话逐段执行。需要 Docker Engine、Compose v2、Git 和足够空间存放发布文件及备份。先用 `docker compose ls` 找出线上项目名和配置文件路径。下列 `OLD`、`PROJECT` 均要换成实际值。若现网使用多个 `-f`、额外环境文件或自定义网络，旧版命令须使用原启动参数，新版须合并相应配置后继续。

```bash
set -euo pipefail
umask 077
OLD=/opt/hengguan
PROJECT=hengguan
STAMP=$(date +%Y%m%d-%H%M%S)
RELEASE=/opt/jinli-releases/v4.7.2-$STAMP
BACKUP=/var/backups/jinli/$STAMP
OLD_DC=(docker compose --project-directory "$OLD" -p "$PROJECT" -f "$OLD/compose.yml")
WEB=$("${OLD_DC[@]}" ps -q web)
WORKER=$("${OLD_DC[@]}" ps -q worker)
test -n "$WEB" && test -n "$WORKER" || { echo '请核对项目名和现网容器状态'; exit 1; }
test -s "$OLD/.env"
docker inspect --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' "$WEB"
docker port "$WEB"
CFG_VOL=$(docker inspect -f '{{range .Mounts}}{{if and (eq .Type "volume") (eq .Destination "/app/runtime/config")}}{{.Name}}{{end}}{{end}}' "$WEB")
test -n "$CFG_VOL" || { echo '请按现网实际配置挂载方式备份和部署'; exit 1; }
docker volume inspect "$CFG_VOL" --format '{{.Name}}'
```

核对输出的旧目录、监听 IP、端口和卷名。登录生产管理页记录**当前生效**的 MySQL 主机、端口、库名，以及一个已结算日期下某个 Key 的调用次数、Token 和费用。再记下平台最近采集时间。网页保存的 `mysql.enc` 优先于 `HG_DATABASE_URL`，只看环境文件可能备份错库。

## 2. 在旧服务运行期间准备新版

从 GitHub 的本次发布提交准备新目录。输入经确认的完整提交号，避免维护窗口内 main 又更新而部署其他版本。手动维护前先关闭自动安装，确认当前没有更新正在执行。使用内部交付 ZIP 时，请校验该包配套的摘要，并将其完整 hengguan 目录解压到下方 NEW 指定的位置。保留旧发布目录。

```bash
mkdir -p "$BACKUP" "$RELEASE"
read -rp '本次发布的 40 位 Git 提交号: ' TARGET
[[ "$TARGET" =~ ^[0-9a-f]{40}$ ]]
git clone --no-checkout https://github.com/Mrmocao/enterprise-llm-pool.git "$RELEASE/source"
git -C "$RELEASE/source" checkout --detach "$TARGET"
test "$(git -C "$RELEASE/source" rev-parse HEAD)" = "$TARGET"
export HG_BUILD_REVISION="$TARGET"
NEW=$RELEASE/source/hengguan
install -m 600 "$OLD/.env" "$BACKUP/production.env"
install -m 600 "$OLD/.env" "$NEW/.env"
cp -p "$OLD/compose.yml" "$BACKUP/compose.previous.yml"
docker tag "$(docker inspect -f '{{.Image}}' "$WEB")" "jinli-rollback/web:$STAMP"
docker tag "$(docker inspect -f '{{.Image}}' "$WORKER")" "jinli-rollback/worker:$STAMP"
docker image save "jinli-rollback/web:$STAMP" "jinli-rollback/worker:$STAMP" | gzip > "$BACKUP/previous-images.tar.gz"
gzip -t "$BACKUP/previous-images.tar.gz"
```

确认保留原 `HG_SECRET_KEY`、会话设置和实际使用的 `SUB2_MOCK_KEY`。如旧版未设置审计 Key，先核对生产节点凭据，再在新部署的受限环境文件中显式配置同一值。现场另有反向代理、Compose override、定制总结 skill 或宿主挂载时，一并保存旧版并将需要的改动合入新版。随包 Compose 默认对所有网卡发布 60287，原部署仅监听回环时须保留 `HG_LISTEN_ADDRESS=127.0.0.1` 和原发布端口。

将新服务显式绑定到上一步核实的**已有卷**，并保留本次使用的 Compose 参数。后续维护也使用该文件组合和相同项目名。

```bash
cat > "$NEW/compose.production.yml" <<EOF
volumes:
  db-config:
    external: true
    name: "$CFG_VOL"
EOF
NEW_DC=(docker compose --project-directory "$NEW" -p "$PROJECT" -f "$NEW/compose.yml" -f "$NEW/compose.production.yml")
"${NEW_DC[@]}" config --quiet
"${NEW_DC[@]}" build web worker
declare -p OLD NEW PROJECT STAMP BACKUP WEB WORKER CFG_VOL OLD_DC NEW_DC > "$BACKUP/release-context.sh"
```

若终端断开，在新的 Bash 中运行 `set -euo pipefail`，并用 `source /var/backups/jinli/<本次时间戳>/release-context.sh` 恢复发布变量。第 4 节需要重新填入升级前记录的 `DB_NAME`。构建失败时旧容器仍在运行。修复镜像源或依赖下载后重试，构建成功再进入维护窗口。

## 3. 停写并备份中控台专库

在管理页核实的 MySQL 上准备具有专库备份权限的账号和匹配服务端版本的 `mysql`、`mysqldump` 客户端。下面使用密码交互提示。只填写中控台的 `hengguan_*` 专库。Sub2 PostgreSQL 是采集源，此次升级无需对它执行停机、导入或迁移。

```bash
read -rp '生产 MySQL 主机: ' DB_HOST
read -rp '端口: ' DB_PORT
read -rp '中控台专库名: ' DB_NAME
read -rp '备份账号: ' DB_USER
[[ "$DB_NAME" =~ ^hengguan_[A-Za-z0-9_]+$ ]]
MYSQL_CONN=(--protocol=TCP --host="$DB_HOST" --port="$DB_PORT" --user="$DB_USER" -p)
mysql "${MYSQL_CONN[@]}" "$DB_NAME" -e 'SELECT DATABASE(), @@hostname; SELECT * FROM hg_migrations;'
```

确认输出与生产记录一致，再暂停其他同库任务或副本，停止本机服务并落盘备份。备份文件包含生产配置或业务数据，使用受限目录及现有备份保管策略。

```bash
"${OLD_DC[@]}" stop worker
"${OLD_DC[@]}" stop web
docker run --rm --user 0 --volumes-from "$WEB:ro" --entrypoint tar "jinli-rollback/web:$STAMP" \
  -C /app/runtime/config -cpf - . | gzip > "$BACKUP/config.tar.gz"
tar -tzf "$BACKUP/config.tar.gz"
mysqldump "${MYSQL_CONN[@]}" --single-transaction --quick --hex-blob \
  --default-character-set=utf8mb4 "$DB_NAME" | gzip > "$BACKUP/console.sql.gz"
gzip -t "$BACKUP/console.sql.gz"
zcat "$BACKUP/console.sql.gz" | awk '/CREATE TABLE.*hg_migrations/{seen=1} END{exit !seen}'
```

已有可恢复的整库快照流程也可替代逻辑导出，记录本次快照时间和恢复点。备份校验失败且新版尚未启动时，可用 `"${OLD_DC[@]}" start web`、`"${OLD_DC[@]}" start worker` 恢复原容器后重新安排窗口。不要使用 `docker compose down -v`，它可能删除配置卷。

## 4. 先切 Web，确认原库，再启 worker

Web 启动时会自动建表并检查索引迁移。v4.7.2 首次启动还会补齐 MySQL 专库的表和字段注释，并执行 v5、v6 迁移，分别增加 `hg_usage.duration_ms` 和 `hg_sql_prompts.model`。v6 会重置提问采集游标，让 worker 重新读取已有审计事件的模型名称。升级前确认应用账号在该库有 ALTER 权限。首次迁移可能耗时，期间观察 `"${NEW_DC[@]}" logs --tail=80 web`。下面的检查从容器内部读取健康接口，避免代理缓存或 DNS 指向旧机造成误判。

```bash
"${NEW_DC[@]}" up -d --no-deps --no-build web
"${NEW_DC[@]}" exec -T web python - "$DB_NAME" <<'PY'
import json, sys, time, urllib.request
from urllib.error import URLError
for _ in range(120):
    try:
        with urllib.request.urlopen("http://127.0.0.1:60287/health", timeout=3) as r:
            h = json.load(r)
        break
    except (URLError, TimeoutError):
        time.sleep(2)
else:
    raise SystemExit("Web 尚未就绪，请检查启动与迁移日志")
print(h)
if (h.get("status"), h.get("version"), h.get("storage")) != ("ok", "4.7.2", "mysql"):
    raise SystemExit("健康状态、版本或存储与预期不符")
from hg.db import engine
with engine.connect() as c:
    db = c.exec_driver_sql("SELECT DATABASE()").scalar_one()
if db != sys.argv[1]:
    raise SystemExit("当前库与升级前记录不符")
print("已连接预期专库", db)
PY
"${NEW_DC[@]}" exec -T web python - "$DB_NAME" <<'PY'
import sys
from hg.db import engine
from sqlalchemy import inspect
with engine.connect() as c:
    versions = {row[0] for row in c.exec_driver_sql("SELECT version FROM hg_migrations")}
    usage_columns = {row["name"]: row for row in inspect(c).get_columns("hg_usage")}
    prompt_columns = {row["name"]: row for row in inspect(c).get_columns("hg_sql_prompts")}
if not {4, 5, 6}.issubset(versions):
    raise SystemExit(f"迁移版本不完整: {sorted(versions)}")
if "duration_ms" not in usage_columns or not usage_columns["duration_ms"]["nullable"]:
    raise SystemExit("hg_usage.duration_ms 缺失或不是可空字段")
if "model" not in prompt_columns or not prompt_columns["model"]["nullable"]:
    raise SystemExit("hg_sql_prompts.model 缺失或不是可空字段")
print("已核对 v4、v5、v6 迁移和模型字段")
PY
```

用原管理员从**原生产访问地址**登录，核对「管理 → 中控台数据库」生效的主机、端口和库名，抽查第 1 节记录的历史 Key 和用量。若返回 `setup`、显示首次配置或历史数据为空，保持 worker 停止，检查项目名、卷、原密钥和连接。核对通过后继续。

```bash
"${NEW_DC[@]}" up -d --no-deps --no-build worker
"${NEW_DC[@]}" ps
"${NEW_DC[@]}" logs --tail=80 worker
```

## 5. 上线验收

| 验收项 | 通过条件 |
| --- | --- |
| 生产入口与历史数据 | 从原域名访问 `/health`，版本为 `4.7.2`、状态为 `ok`、存储为 `mysql`。原管理员能登录，名册及已结算日期的对账样本与升级前一致。 |
| 采集 | 只有一个预期 worker 在采集。等至少一个采集周期（通常约一分钟），查看 worker 日志及管理页最近采集状态；有新调用时，核对指定 Key 的增量及小时趋势。 |
| 短窗指标 | 在「用户与 API Key」展开同一员工、平台账号和 Key，核对近 5 分钟请求数、平均耗时、估算平均并发和 P95。源表没有 `duration_ms` 时，确认请求数仍可用，耗时指标显示为零或无值。管理员修改阈值后，状态颜色和「异常触发规则」中的数值一致。 |
| 登录与菜单授权 | 原管理员可打开「管理 → 用户管理」。用已有工作室查看者抽查同一月份，确认只看见本工作室数据。用仅获「月度报告」的普通测试账号核对跨工作室月报，并直接访问 `/api/consoleUsers` 确认返回 403。 |
| 未识别身份处理入口 | 用管理员账号打开「用户与 API Key → 处理未识别」，核对当前筛选范围与数据。有待处理条目时打开「绑定员工」，核对平台、Key 或账号 ID 以及可选员工后关闭窗口即可完成只读验收。当前范围无条目时应显示空状态。 |
| 提问采集与查询 | 使用「版本与更新」中的运行提交核对目标修订。同为 4.7.2 的提交可以包含不同的采集规则。管理员选一条用户名、Key 名称和正文符合规则的源事件，在「原始提交」按平台和日期核对，再在「去重提问」按同一组名称查询首次、最近出现时间和次数。若该平台配置了采集组合，样本须在清单内。 |
| 提问模型展示 | 在「去重提问」展开一条记录，核对模型名称。相同提问由多个模型产生时应合并显示并按名称排序，旧源没有模型字段时显示“未知”。 |
| Sub2 审计探测 | 在实际 Sub2 节点配置页填写从 Sub2 可达的中控台 Base URL、模型 `Qwen/Qwen3Guard-Gen-0.6B` 和本实例有效的 Guard 凭据，执行「测试连接」。 |
| Sub2 审计实际调用 | 从 Sub2 同一网络入口，用下方两个请求验收，随后走一条正常的合成业务请求并核对 Sub2 审计记录。模型列表命中就可能通过连接测试，因此还要验证 POST 路径。 |

现有实例省略 `SUB2_GUARD_KEY` 时沿用 `SUB2_MOCK_KEY`；配置非空值时使用该专用密钥；显式配置为空时，Guard 接受无认证请求。当前初始化脚本和示例配置采用空值。旧 Moderations 接口仍使用 `SUB2_MOCK_KEY`。默认对所有网卡发布端口的实例，请按预期访问范围选择 Guard 凭据。

以下命令在能够代表 Sub2 网络路径的 Bash 会话执行（curl 7.55 或更高版本支持从标准输入读取请求头），提示输入的 Key 不进入命令历史。将地址填到服务根路径。HTTPS 入口沿用生产证书校验。

```bash
read -rp '中控台 Base URL: ' GUARD_BASE
read -rsp '审计节点 API Key（免密节点按回车）: ' GUARD_KEY; echo
guard_curl() {
  if [[ -n "$GUARD_KEY" ]]; then
    printf 'Authorization: Bearer %s\n' "$GUARD_KEY" | curl -fsS -H @- "$@"
  else
    curl -fsS "$@"
  fi
}
guard_curl "${GUARD_BASE%/}/v1/models"
guard_curl -H 'Content-Type: application/json' \
  --data '{"model":"Qwen/Qwen3Guard-Gen-0.6B","messages":[{"role":"user","content":"Hello"}],"temperature":0,"max_tokens":64,"seed":42}' \
  "${GUARD_BASE%/}/v1/chat/completions"
unset GUARD_KEY
```

两个请求都应返回 HTTP 200。第一个的 `data[].id` 含配置的模型名；第二个的 `choices[0].message.content` 解码后应为两行 `Safety: Safe` 和 `Categories: None`。这个节点用于协议模拟，所有有效请求固定返回 Safe；生产如依赖风险拦截，继续使用实际执行推理的 Guard 节点。若 POST 返回 405，检查该地址是否仍指向旧独立模拟器或被反向代理转发到静态站点。

验收后记录新发布目录、项目名、两个 Compose 文件和备份位置，并更新现场运维入口。后续手动维护从新目录使用相同的 `-p`、`-f` 参数。这里使用固定提交和额外的生产 Compose 文件；宿主机在线更新任务适用于官方 main 分支及标准 compose.yml。迁移至标准部署后再重新启用在线更新，以免旧目录里的定时任务操作同一项目。

## 6. 回滚

**新版 Web 尚未启动**时，旧容器和数据库仍在原处。如已停服务，直接按第 3 节的 `start` 顺序恢复。

**新版 Web 已经启动**时，先摘除流量、停止新版 worker 和 Web，记录日志及切换后的人工写入。数据库迁移可能已经执行。如果已经确认旧版兼容当前表结构，保留数据库可以保住窗口内写入；兼容性未知或数据异常时，按升级前恢复点恢复。回退到备份时间点会撤销该时点之后的名册、复核和总结等写入，先留存故障现场快照并与业务方核对。

```bash
"${NEW_DC[@]}" stop worker web
cat > "$BACKUP/rollback-images.yml" <<EOF
services:
  web:
    image: jinli-rollback/web:$STAMP
  worker:
    image: jinli-rollback/worker:$STAMP
EOF
ROLLBACK_DC=("${OLD_DC[@]}" -f "$BACKUP/rollback-images.yml")
```

1. 核对旧发布目录、原 `.env` 与原配置卷。旧目录未修改时直接复用。如卷数据损坏，在服务停止时由运维将 `config.tar.gz` 恢复到空的替换卷，保留归档内的 UID、权限，并让旧版两项服务挂载同一恢复卷。原环境文件可从 `production.env` 恢复。若旧镜像已被清理，执行 `gzip -dc "$BACKUP/previous-images.tar.gz" | docker load`。
2. 如需恢复数据，请 DBA 在隔离的新建空 `hengguan_*` 专库恢复 `console.sql.gz`，校验迁移记录和历史样本，再按现场数据库恢复流程将升级前的生产连接指向恢复好的库。若采用同一地址及库名的专库快照恢复，可直接复用原配置。使用不同库名时须同步更新实际生效的连接；原卷中存在 `mysql.enc` 时仅改 `HG_DATABASE_URL` 无效。
3. 执行 `"${ROLLBACK_DC[@]}" up -d --no-deps --no-build web`。确认健康接口返回升级前版本，登录检查原库和历史样本后，执行 `"${ROLLBACK_DC[@]}" up -d --no-deps --no-build worker`。
4. 核对采集恢复，再恢复流量。如果已经切换 Sub2 节点，将节点地址、模型和凭据恢复为升级前记录并重新测试。保留故障日志及本次备份供复查。
