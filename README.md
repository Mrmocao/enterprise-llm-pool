# 企业大模型池 · 锦鲤 AI 中控台

锦鲤 AI 中控台把多个 Sub2API 平台的模型调用按员工、工作室和 API Key 汇总。运营人员可以查看月度费用、追查用量突增，并从员工周期总结回到对应的审计证据。中控台通过只读 PostgreSQL 连接采集数据，将用量、员工归属和复核记录保存在自己的 MySQL 库中。

| 目录 | 用途 | 阅读入口 |
| --- | --- | --- |
| `hengguan/` | 中控台 Web、采集 worker、报表、审计和测试 | [部署与操作手册](hengguan/README.md) |
| `sub2api-main/` | Sub2API 网关源码快照，含 Go 后端、Vue 前端、提示词审计及数据库迁移 | [网关说明](sub2api-main/README_CN.md) · [许可证](sub2api-main/LICENSE) |
| `sub2-audit-simulator/` | 可单独启动的 OpenAI Moderations 兼容模拟端点，用于验证调用方的认证、请求格式和响应解析 | [服务入口](sub2-audit-simulator/app.py) |
| `衡观交付/2026-11-25-v4/` | v4 产品设计、冻结原型和模拟数据，可用于月报回归 | [产品原型说明](衡观交付/2026-11-25-v4/产品原型说明.md) |

## 首次运行中控台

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
