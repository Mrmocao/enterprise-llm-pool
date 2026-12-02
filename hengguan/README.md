# 锦鲤AI中控台 v4.7.1

企业大模型池管理台。FastAPI 提供同源管理界面、统计 API 和 Sub2 审核模拟端点。独立 worker 从 PostgreSQL 的只读事务采集到应用专用 MySQL，按北京时间汇总。已在 Windows、Python 3.14、MySQL 5.6.51 和 PostgreSQL 18.7 实测。

生产与测试入口、初始化密码、已有库账号恢复和回退流程见[账号部署验收与密码策略](../docs/中控台部署验收与密码策略.md)。

新部署使用当前模板或 CentOS 初始化脚本时，`SUB2_GUARD_KEY=` 表示 Guard 模拟端点接受无密钥请求。需要 Bearer 鉴权的实例请在 `.env` 填入专用密钥，并在 Sub2 节点填入相同值。旧实例保留原 `.env` 且省略该变量时，Guard 继续使用原 `SUB2_MOCK_KEY`。修改 `.env` 后运行 `bash scripts/deploy-centos.sh restart` 让容器重新读取配置。

## CentOS 在线更新

管理员点击侧栏版本号或「管理 → 版本与更新」，可查看当前运行提交、GitHub 最新提交、上次检查时间和更新任务状态。当前发布渠道为私有仓库 `Mrmocao/enterprise-llm-pool` 的 `main` 分支，每个新提交都可部署。安装时会短暂重启 Web 和 worker。

**首次启用。** 适用于从官方仓库克隆、使用随包 Compose 配置的 CentOS 部署。宿主机需有 Python 3.8+、运行中的 crond、crontab、Git 和支持 `up --wait` 的 Docker Compose v2。使用原部署账号，确保其在无交互情况下可读私有仓库并访问 Docker。SSH 只读部署密钥或宿主机的 Git 凭据管理器均可。若生产项目用自定义 Compose 项目名，请把原 `COMPOSE_PROJECT_NAME` 保存在该实例的 `.env` 中，以便定时任务定位相同的容器和数据卷。

在原 Git 部署的 `hengguan/` 目录执行：

```bash
git pull --ff-only origin main
bash scripts/deploy-centos.sh deploy
python3 scripts/online-update.py --enable
```

启用命令为当前用户登记每分钟运行一次的任务。默认每五分钟检查 GitHub，自动安装初始关闭。管理员可点「更新并重启」安装页面显示的提交，或点「开启自动更新」，让后续新提交自动部署。页面在重启期间自动重连。ZIP 安装须先迁至 Git 检出目录，沿用原 Compose 项目名、配置卷和 `.env`，确认连接原业务库后再启用。首次迁移与备份步骤见[CentOS 生产升级手册](../衡观交付/锦鲤AI中控台-CentOS生产升级手册.md)。

**失败处理。** 构建完成后才替换容器。启动失败时任务尝试用保存的上一组镜像和 Compose 配置重建两个服务。同一提交自动安装失败后等待管理员重试或新的提交。镜像回退只涉及服务进程，涉及数据库结构变化的发布仍需事先备份。检查 `runtime/online-update/updater.log`、`crontab -l` 和 `docker compose ps` 可定位失败。要停止托管，在页面关闭自动更新；要停止检查，可用 `crontab -e` 移除本实例的 `online-update.py` 行。

## 本机使用

首次部署请先完成下一节的专库、依赖和环境变量配置。以下命令从仓库根目录执行。默认监听 `0.0.0.0:60287`，启动后可打开 `http://服务器IP:60287/#monthly`，使用配置的管理员账号登录。Web 与 worker 独立运行。

```powershell
cd hengguan
.\scripts\start.ps1
Invoke-RestMethod http://127.0.0.1:60287/health
```

重复启动会检查已有进程。修改配置或升级代码时执行 `.\scripts\stop.ps1`，再执行 `.\scripts\start.ps1`。运行日志和 PID 文件位于 `runtime`。Windows 脚本启动后台进程，机器重启后需再次启动。长期服务部署可使用随包的 Compose 配置及其自动重启策略。

## 管理中控台的 MySQL 连接

进入「管理 → 中控台数据库」，填写 MySQL 主机、端口、已创建的专库名、用户名和密码。首次部署留空 `HG_DATABASE_URL` 时会进入配置模式，使用部署管理员账号登录后直接打开此页。点击「测试连接」可验证登录与专库，点击「保存连接配置」会再次验证。密码输入原值即可。

保存成功后重启 Web 和 worker。Windows 依次运行 `.\scripts\stop.ps1`、`.\scripts\start.ps1`，Compose 运行 `docker compose restart web worker`。新连接优先于环境变量。切换空专库会初始化新的应用表和部署管理员。已有业务数据需另行迁移，恢复备份的专库应使用匹配的 `HG_SECRET_KEY`。

网页配置加密保存在 `runtime/config/mysql.enc`，Compose 使用共享命名卷 `db-config`。备份配置时须另外保管部署加密密钥。连接配置无法启动时，可停机后移走此文件，重启后使用原环境配置，或在数据库地址留空时重新进入配置模式。

## 新环境部署与访问控制

1. 创建**新的**专用 MySQL 数据库，名称以 `hengguan_` 开头，字符集为 utf8mb4，排序规则为 utf8mb4_bin。仅向应用账号授予该库的建表及读写权限。MySQL 连接字符串中用户名和密码中的保留字符需要 URL 编码。
2. 用 `python -m pip install -r requirements.txt` 安装依赖。复制 `.env.example` 为 `.env`，填写至少 12 字符的管理员密码和模拟器密钥。可将 HG_DATABASE_URL 留空，登录后通过网页配置 MySQL。运行 `python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())"` 得到新的 `HG_SECRET_KEY`，用于加密来源连接密码。配置应存放于受限目录或宿主机密钥管理系统。
3. 执行启动脚本，或者在能够访问两个数据库的 Docker 宿主运行 `docker compose up --build -d`。首次启动创建应用表、运行 v2 员工用量索引升级，并在 hg_migrations 登记版本。Compose 默认监听 0.0.0.0:60287，可在 .env 设置 HG_LISTEN_ADDRESS=127.0.0.1 限制为本机，企业网络访问时由 TLS 反向代理提供入口，将 `HG_SECURE_COOKIE=1` 并保留原始 Host。4.6.2 已实测原生启动及 Compose 构建、健康检查与重建。
4. 在「平台管理」新增 PostgreSQL 来源，优先用具有 SELECT 权限的专用源账号和 `sslmode=verify-full`。在 PostgreSQL 内网环境可按实际证书配置选择连接模式。服务以只读事务检查 users、api_keys、groups、usage_logs 和审计表。暂停后历史数据仍可查询。
5. 首次完整回补执行 `python -m hg.backfill 平台ID`。可选 `--priority-month 2026-09`。中断后原命令重跑，会跳过已核对的完整日期，按平台与事实 ID 去重。worker 约每分钟续采，跨天核对昨日，并滚动复查较早日期。按月查看覆盖日期、已核对天数及未识别用量。
6. 用 `python -m hg.manage 账号 --role viewer --studio 工作室名称` 创建工作室只读账号，交互输入密码。用 `--role admin` 创建管理员；轮换已有账号密码使用 `--password-only`。轮换账号密码会注销旧会话。Web 管理员可修改来源、名册、归属及运营配置，查看者只能读取授权工作室的数据和导出。

## 归属、指标和审计

在「工作室归属」新增员工，将平台账号或单个 Key 绑定到工号。同一来源的显式 Key 绑定优先。上传 UTF-8 的「工号,工作室」CSV 后预览，整批确认时重新校验。最新归属即时重算历史。Key 昵称来自 api_keys.name，疑似密钥的昵称会隐藏。数据库记录保留平台 ID、账号 ID、Key ID。账号展示使用匿名编号。

费用采用 actual_cost，Token 是输入、输出、创建缓存和读取缓存的合计。小时表按数据版本重建，未完成重建的日期使用原始事实。周期看板使用包含当日在内的 7/14/30 个北京时间自然日。月报使用左闭右开的自然月区间，工作室筛选只作用于员工明细。

持有原交付格式的 9 月工作簿时，可运行 `python -m hg.september example-platform "工作簿路径"` 查看匹配结果，加 `--apply` 写入已确认的员工和 Key 归属。匹配使用工作簿中的 Key 昵称及所属账号邮箱，结合昵称中的工号和人员名前缀。工号或归属冲突、共有机器人和不唯一的 Key 单列待识别。已有人工归属优先。

月报默认显示当月有调用的已归属员工。点击姓名或待归属区域可查看当月逐 Key 的请求数、Token 及费用。「含零调用员工」可查看全部名册成员。重新核对名册时，导入命令可加 --include-related 纳入同一已确认源账号下、姓名和工号均吻合的个人模型 Key。

在「系统配置」填写 OpenAI 兼容服务的 API 地址（如 https://example.com/v1）、模型名、API Key、超时秒数和单批证据字符上限。「测试 API 连接」会按当前表单发出一条合成提问，校验返回的主题及引用，保存后供 Web 和 worker 共同使用。首次配置可从环境变量 `HG_LLM_BASE_URL`、`HG_LLM_API_KEY`、`HG_LLM_MODEL`、`HG_LLM_TIMEOUT`、`HG_LLM_MAX_CHARS` 读取。保存的 Key 由 `HG_SECRET_KEY` 加密；同一地址留空保留，更换地址时需重新填写该地址的 Key。

「审计总结技能」可以编辑和恢复默认提示词。默认文件为 `skills/employee-work-summary/SKILL.md`。网页保存的版本存入应用专库，两端下次生成时都会读取。恢复默认后改用随包文件。

内容审计默认打开本周。选择「单日」并指定北京时间日期后，可以在员工行点击「归纳总结 · LLM」生成当日总结，在「归档历史 → 单日总结」复核。周、月视图支持生成对应周期的员工总结，列表悬停显示已保存的全文。提问来源为 Sub2 的 `full_prompt`，服务用 SQL 提取用户提问，按提问与来源身份归并重复记录。点击姓名可查看全部历史，或切换为本期。每条记录可展开核对用户 ID、用户名、API Key 名称、首次和末次出现时间、重复次数及完整提问。长正文点击时读取。

### 处理未识别的调用身份

1. 管理员打开「用户与 API Key」，选择要核对的平台和周期，点击「处理未识别」。列表显示当前筛选范围内待归属账号的请求数、Token 和费用。
2. 员工已在名册中时，点「绑定员工」，在「待绑定来源」核对平台、身份类型和 ID，再选择工号并保存。多人共用平台账号时，应选实际使用的 API Key。每次保存处理一个来源身份。
3. 员工尚未录入时，点「录入工作室」，选择来源，填写工号、姓名和工作室，点「录入并绑定」。系统先创建员工，再保存绑定。若第二步报错，请先在「工作室归属」核对工号；员工已存在时，返回「绑定员工」完成剩余操作。
4. 保持相同筛选条件，展开该员工核对账号、Key 和用量。绑定会影响历史和后续统计；显式 Key 绑定优先于账号绑定。若发现误绑，在「工作室归属」核对来源身份并更正。

### 审计查询与补采

- **查一组来源身份的历史提问。** 打开「内容审计 → 去重提问」，在「源用户名」「Key 名称」中分别填入审计事件保存的名称。两项都填时须同时精确匹配；只填一项即可单独筛选。关键词可搜索姓名、工号、账号、Key 名称或正文。列表按最近出现时间排序，次数覆盖已采集的历史。
- **核对单次提交。** 管理员进入「原始提交」，选择来源平台和北京时间日期，按事件 ID、账号、Key 或提交正文检索，点击记录可读完整 `full_prompt`。去重提问只保留符合提取规则的首段，因此一条原始提交可能没有对应的去重提问。
- **核对归属。** 管理员能按来源身份查询待归属记录。一个去重组的全部记录都归入同一员工时才显示该员工。查看者只能查询所属工作室的已绑定记录，列表和正文都检查权限。

worker 自动按源审计事件 ID 续采。平台没有显式配置采集组合时，会处理用户名快照和 Key 名称快照均非空且正文符合提取规则的事件。员工绑定用于查询归属。需要手动续采时，在原部署的 `hengguan/` 目录执行以下命令，将 `example-platform` 替换为实际平台 ID：

```bash
docker compose exec worker python -m hg.prompt_extract example-platform
```

如需把某个平台限制到指定来源组合，可在上述命令末尾加 `--include "源用户名" "Key 名称"`，多组可重复指定。配置非空清单后只采集精确匹配的组合。用 `--exclude` 移除最后一组会恢复自动范围。范围签名变化会从头扫描，重建期间列表可能暂时不完整。需要从头核对历史时可加 `--restart`。若平台采集任务正持有租约，等该批完成后重试。

人员详情顶部按请求次数列出前三个模型。「显示全部」可打开完整排行及逐次调用。周期内有提取的提问时，归纳主题引用相应提问编号。只有调用记录时，用量摘要按生成时保存的模型、请求数、Token 和费用展示。请求数显示整数，Token 在一万以下保留整数，达到一万或一亿时分别换算为万、亿并保留两位小数，USD 金额保留一位小数。归档表可悬停查看对应精确值。旧归档保留当时的提问或审计片段及来源标注。

管理员可在「管理 → 异常触发规则」配置小时请求突增、模型费用异常和夜间连续调用，也可从「异常中心 → 配置触发规则」进入。请求数及模型费用同时比较绝对下限与过去四周有记录的同星期同小时均值倍数。

「系统配置」可分别开启自动归档周报、月报，初始均关闭。开启后 worker 先处理最近结束的完整周期，随后在北京时间周一、每月一日进入新周期后，逐人处理上一周期。开启期间停机错过的周期会在重启后补排。结果在「内容审计 → 归档历史」按周期、日期和工号查询，可核对模型、生成时间、主题和引用依据。

异常包括连续小时请求突增、模型费用偏高和连续夜间调用。配置可调整预算、异常倍数、最低请求/金额及夜间时段。预测以月内实际费用加近 7 日日均费用乘剩余天数计算。邮件投递使用 `HG_SMTP_HOST/PORT/MODE/FROM/TO/USER/PASSWORD` 以及管理台开关。SMTP 已发送但回执不确定时保留待核查状态，避免重复投递。此次测试使用本机协议收件端，企业邮箱尚未接入。

在「用户与 API Key」点击员工、账号或 Key 行的「查看折线图」，或在「用量分析」查看整体趋势。图表从应用库 hg_hourly 读取后台已提交的小时汇总，按北京时间查看最近 7、14、30 天，点击日期进入逐小时明细。橙色点标记相邻完整时段中最大的正增量。正在汇总的日期保留上一次结果并标记，覆盖待核对的空桶留空。

## Sub2 模拟审核

Sub2 Guard 节点的 Base URL 填从 Sub2 可达的中控台根地址，协议选 `openai_compatible`，模型填 `Qwen/Qwen3Guard-Gen-0.6B`，总超时填 3000 毫秒，单片上限填 4000 个 Unicode 字符。要按无密钥节点接入，在服务环境中显式设置 `SUB2_GUARD_KEY=`，重建容器或重启进程后，在 Sub2 将节点 API Key 留空。需要鉴权时可设置非空 Guard 密钥。已有中控台省略这项会沿用 `SUB2_MOCK_KEY`。旧的 `POST /v1/moderations` 继续使用原有密钥。

Sub2 的「测试连接」读取 `GET /v1/models`。实际扫描会调用 `POST /v1/chat/completions`，模拟器固定返回两行 `Safety: Safe` 和 `Categories: None`，用于验证调用链路。管理页的「发送 Guard 请求」可以验证扫描响应。独立部署可运行 `python -m uvicorn hg.moderation:app --host 0.0.0.0 --port 8765` 或启动仓库的 `sub2-audit-simulator/app.py`。将中控台的 `HG_SIMULATOR_BASE_URL` 指向独立服务，`SUB2_PUBLIC_BASE_URL` 填其对 Sub2 可达的地址，两端使用相同的 Guard 鉴权设置。

## 恢复和验收

备份时用 MySQL 的一致性备份覆盖整个应用专库（包括身份绑定、复核记录、采集进度、session 和小时表），并独立保管匹配的 Fernet 密钥。恢复时停止 Web 和 worker，把备份载入一个新的专用库，配置其 URL 和原密钥，然后启动。按平台选一个已经结算的日期在管理台执行对账，必要时指定日期重放。单纯重新采集源库只能重建来源事实，人工名册、配置与复核历史需要从业务库备份恢复。

```powershell
python -m pip install -r requirements-test.txt
python -m pytest -q
python -m playwright install chromium
python validation/replay_m4.py "../衡观交付/2026-11-25-v4/原型/index.html"
```

自动化测试使用隔离的临时 SQLite。月报回放另需 Chromium 和随仓库提供的冻结原型。对账脚本 `validation/check_prompt_projection.py` 需要已配置的只读来源和本机中控台，参数见 `python -m validation.check_prompt_projection --help`。Sub2 客户端联调方法见[验证说明](validation/sub2-client.md)。真实员工工作簿、现场验证输出和本机配置仅保留在本地。

组件关系、归属规则及汇总延迟的排查方法见[系统架构](../docs/architecture.md)。
