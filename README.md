# 企业大模型池 · 锦鲤 AI 中控台

锦鲤 AI 中控台把多个 Sub2API 平台的模型调用按员工、工作室和 API Key 汇总。运营人员可以查看月度费用、追查用量突增，并从员工周期总结回到对应的审计证据。中控台通过只读 PostgreSQL 连接采集数据，将用量、员工归属和复核记录保存在自己的 MySQL 库中。

| 目录 | 用途 | 阅读入口 |
| --- | --- | --- |
| `hengguan/` | 中控台 Web、采集 worker、报表、审计和测试 | [部署与操作手册](hengguan/README.md) |
| `sub2api-main/` | Sub2API 网关源码快照，含 Go 后端、Vue 前端、提示词审计及数据库迁移 | [网关说明](sub2api-main/README_CN.md) · [许可证](sub2api-main/LICENSE) |
| `sub2-audit-simulator/` | 可单独启动的 Qwen3Guard 和 OpenAI Moderations 兼容模拟端点，用于验证调用方的认证、请求格式和响应解析 | [服务入口](sub2-audit-simulator/app.py) |
| `衡观交付/2026-11-25-v4/` | v4 产品设计与演示原型。可回放月报，或在「用户与 API Key」查看最近 5 分钟的模拟指标 | [产品原型说明](衡观交付/2026-11-25-v4/产品原型说明.md) |

当前版本 **v4.7.2** 支持按自定义日期范围查询用量、导出月报，并在升级时补齐 MySQL 表和字段的中文注释。最新代码还优化了用户管理、报表加载、内容审计人员列表与详情加载、去重提问模型展示、局部失败恢复和用户与 API Key 的峰值并发查看。[本轮 PR 说明](docs/PR-用户管理与报表性能优化.md) · [审计查询与补采](hengguan/README.md#审计查询与补采)

管理员可在「用户与 API Key → 处理未识别」为已有员工绑定来源身份，也可录入员工和工作室后直接绑定。[未识别身份处理步骤](hengguan/README.md#处理未识别的调用身份)

管理员可按菜单给普通用户授权；需要把数据限制在单个工作室时，使用工作室查看者账号。[登录账号与菜单授权](hengguan/README.md#登录账号与菜单授权)

生产升级前请核对现有实例的监听地址、配置卷、MySQL 专库及节点凭据。[CentOS 生产升级手册](衡观交付/锦鲤AI中控台-CentOS生产升级手册.md) · [账号恢复与历史验收记录](docs/中控台部署验收与密码策略.md)

## 在 CentOS 上部署中控台

服务器需要 Git、Docker Engine、Compose 插件及 OpenSSL，并具备此私有仓库的读取权限。启动 Docker 后执行：

```bash
git clone https://github.com/Mrmocao/enterprise-llm-pool.git
cd enterprise-llm-pool/hengguan
bash scripts/deploy-centos.sh deploy
```

首次运行会生成 `.env`，管理员账号为 `admin`，随机密码在文件的 `HG_ADMIN_PASSWORD` 项。请备份此文件以保留加密密钥。服务默认监听 `0.0.0.0:60287`，可直接通过服务器 IP 和端口访问。需要限制为本机时，将 `.env` 中的 `HG_LISTEN_ADDRESS` 改为 `127.0.0.1`，再使用 SSH 隧道访问。

准备容器可访问的 MySQL 专库（库名以 `hengguan_` 开头，字符集 `utf8mb4`，排序规则 `utf8mb4_bin`）。登录后在「管理 → 中控台数据库」测试并保存连接，在服务器的 `hengguan/` 下执行 `bash scripts/deploy-centos.sh restart`。执行 `bash scripts/deploy-centos.sh status` 可检查状态：`setup` 表示等待配置，`ok` 表示 Web 已连接应用库。随后在「平台管理」登记 Sub2API 的只读 PostgreSQL 来源。

需要从网页检查并自动安装新版本时，请在首次升级后[启用 CentOS 在线更新](hengguan/README.md#centos-在线更新)。

已有 Git 部署在原 `hengguan/` 目录执行 `git pull --ff-only` 和 `bash scripts/deploy-centos.sh deploy` 即可更新。沿用原目录、`.env` 和 Compose 配置卷；切换服务器时还需迁移或重新连接原业务库。

## 在 Windows 上首次运行中控台

1. 准备可从 Web 和 worker 访问的 MySQL，创建名称以 `hengguan_` 开头的专库，使用 `utf8mb4` 和 `utf8mb4_bin`。应用账号需要该库的建表、索引及读写权限。Compose 启动的是应用进程，数据库由部署者提供。
2. 在仓库根目录执行以下 PowerShell 命令。Docker 镜像使用 Python 3.13，本地开发也可使用 Python 3.14。

   ```powershell
   cd hengguan
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   python -m pip install -r requirements.txt
   Copy-Item .env.example .env
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```

3. 在 `.env` 中填写 `HG_DATABASE_URL`、上一步生成的 `HG_SECRET_KEY`、至少 12 字符的 `HG_ADMIN_PASSWORD` 和自选的 `SUB2_MOCK_KEY`。使用容器时，数据库地址应能从容器内访问。
4. 在同一目录执行 `.\scripts\start.ps1`，或执行 `docker compose up --build -d`。打开 [本机中控台](http://127.0.0.1:60287/)，用 `HG_ADMIN_USERNAME`（默认 `admin`）和配置的密码登录。[健康检查](http://127.0.0.1:60287/health) 返回应用版本并验证应用库连接。
5. 在「平台管理」登记 Sub2API 的 PostgreSQL 只读账号并测试连接，再运行 `python -m hg.backfill <平台ID>` 回补历史（Compose 部署可在命令前加 `docker compose exec worker`）。在「工作室归属」绑定员工和账号或 Key，然后在月报中核对覆盖日期、待归属用量和工作室小计。

## 开发验证

在 `hengguan/` 目录运行以下命令。测试创建临时 SQLite、测试密钥和本机会话，通过合成数据覆盖采集、权限、用量统计、趋势、审计、模型配置和归档调度。

```powershell
python -m pip install -r requirements-test.txt
python -m pytest -q
```

要了解源库字段、小时汇总的更新时机、员工归属优先级及故障恢复，请参阅[系统架构](docs/architecture.md)。网关使用独立的构建与部署流程，详见 [Sub2API 开发指南](sub2api-main/DEV_GUIDE.md)。
