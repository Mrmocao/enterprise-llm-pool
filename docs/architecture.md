# 锦鲤 AI 中控台架构

系统有两套独立部署的应用。Sub2API 接受模型请求，执行网关策略，记录用户、Key、模型用量和审计事件。中控台消费这些记录，用自有名册和归属关系生成运营报表。已有兼容的 Sub2API 实例可以直接作为来源接入。

```mermaid
flowchart LR
    Client[模型客户端] --> Gateway[Sub2API 网关]
    Gateway --> Upstream[上游模型服务]
    Gateway --> PG[(来源 PostgreSQL)]
    Gateway --> Redis[(网关 Redis)]
    Browser[运营人员浏览器] --> Web[FastAPI 与静态页面]
    Web -->|查询、配置、人工操作| DB[(中控台 MySQL)]
    Web -->|测试连接、手动采集及对账| PG
    Worker[采集与调度 worker] -->|只读事务| PG
    Worker -->|事实、汇总和任务状态| DB
    Web -->|手动生成| LLM[配置的总结模型]
    Worker -->|定时生成| LLM
    Worker -->|开启邮件时| SMTP[SMTP 服务]
    Gateway -.审核联调.-> Mock[内置或独立的 Moderations 模拟端点]
```

## 从一次模型调用到月报

1. **源库记录。** 网关将调用写入 PostgreSQL 的 `usage_logs`。中控台读取 `public` 下的 `users`、`api_keys`、`groups` 和 `usage_logs`，按存在的列探测 `prompt_audit_events` 与 `prompt_audit_jobs`。平台连接测试同时报告只读状态和审计表可用性。网关的 Redis 不在中控台的采集路径上。[平台适配器](../hengguan/hg/source.py)
2. **增量采集。** worker 遍历启用的平台，在 PostgreSQL 的 `REPEATABLE READ, READ ONLY` 事务中刷新身份维表，并按源 ID 分批读取。每次用量写入以 `(platform_id, source_id)` 唯一定位，批内同时提交事实、日期修订号和游标。采集租约每批续期，进程中断后从已提交的游标续读。[采集实现](../hengguan/hg/source.py) · [worker 循环](../hengguan/hg/worker.py)
3. **汇总与对账。** 原始记录按 UTC 存放。worker 按平台和 UTC 日期，将变化日期的 `hg_hourly` 与其版本在同一事务中更新。常规统计可在汇总滞后时读取原始事实；趋势图读取已提交的小时表并显示覆盖状态。每日对账则按北京时间自然日比较源库与本地的请求、Token、金额，并单列审计事件数。[小时汇总](../hengguan/hg/rollup.py) · [趋势查询](../hengguan/hg/trends.py)
4. **员工归属。** 查询先按平台定位账号与 Key，优先采用显式 Key 绑定，其次采用账号绑定，最后连接员工当前工作室。共享账号下的 Key 可以分别计入不同员工。调整工作室后，历史月报按最新名册重新分组，待归属用量保留用于对账。[归属逻辑](../hengguan/hg/identity.py)
5. **展示和导出。** `GET /api/dashboard` 返回看板数据，`GET /api/export.csv` 导出筛选范围内的 Key 明细。每笔用量计一次请求，Token 取输入、输出、缓存创建与缓存读取之和，USD 采用 `actual_cost`。月报包含北京时间月初零点，截止下月月初零点。月报内点选工作室只筛选明细，占比分母仍为授权范围内的全月总量。[统计与导出](../hengguan/hg/analytics.py)

## 最近 5 分钟的指标

v4.7.2 的采集器从 `usage_logs` 读取调用时间、Token、费用和可选的 `duration_ms`。应用库的 `hg_usage.duration_ms` 由迁移 v5 增加，旧的源 PostgreSQL 没有这个字段时以空值采集，其他用量仍正常入库。[生产采集字段](../hengguan/hg/source.py) · [迁移入口](../hengguan/hg/main.py)

完成请求数按窗口内结束的调用计数。平均耗时和 P95 只纳入有 `duration_ms` 的完成请求。最新用户报表同时计算最近五分钟最高并发和北京时间当日最高并发，并记录首次达到当日峰值的时间。并发把每个请求的耗时区间与对应窗口重叠的毫秒数相加，再除以 300000 得到估算平均值，峰值则取同一时刻重叠区间的最大数量。Key 层级先计算指标，平台账号和员工层级对下属 Key 汇总请求数、耗时加权平均和重叠时长，P95 展示下属请求样本的分位值。

关注和明显异常阈值存放在运营规则中。默认关注条件为请求数达到 10、平均并发达到 2 或 P95 达到 30000 毫秒，明显异常条件为平均并发达到 5 或 P95 达到 60000 毫秒。管理员可以在「异常触发规则」中调整这些值，旧来源没有耗时记录时不会因为缺失耗时误报。

## 提示词审计、周期总结与模拟器

### 审计人员列表的汇总与详情读取

`prompt_extract` 每次替换某个平台的提问范围时，会把旧记录和新记录涉及的北京时间日期标记为未完成。worker 通过 `prompt_daily.rebuild` 从今天向前处理最多 60 天，每轮最多发布 8 天。`hg_prompt_daily` 保存日期、来源身份、Key 和当天次数，`hg_prompt_days.ready` 表示该日期是否可以直接用于列表统计。未完成日期会与实时明细合并，因此补采期间仍能看到结果。员工归属在读取时重新解析，改绑不会留下旧员工的列表计数。

内容审计人员列表先返回每页 20 人和请求、去重提问、摘要状态，再按人员打开详情。详情首个请求使用轻量模式读取人员、周期内模型用量和是否存在提问，历史提问预览另行按每页 30 条加载。详情和提问预览可以并行请求，浏览器使用请求序号丢弃已过期响应。完整正文仍在用户展开单条记录时读取，避免首屏解密整批正文。[日汇总](../hengguan/hg/prompt_daily.py) · [审计周期查询](../hengguan/hg/period_audit.py) · [前端加载](../hengguan/web/operations.js)

| 环节 | 处理方式 | 实现 |
| --- | --- | --- |
| 网关请求审计 | Go 协调器接入原有内容审核与独立提示词审计。提示词引擎支持关闭、异步入队及同步判定。PostgreSQL 保存任务和事件，Redis 保存短期载荷。 | [协调器](../sub2api-main/backend/internal/securityaudit/coordinator.go) · [模块装配](../sub2api-main/backend/internal/securityaudit/prompt_module.go) |
| 中控台提问提取 | 普通审计流读取角色消息或脱敏预览。SQL 提取流 sql_prompts 按平台和事件 ID 分批扫描，在 PostgreSQL 中提取 full_prompt 分隔符前的非空文本，并过滤系统前缀，同时保存请求模型。默认处理用户名和 Key 名称快照均非空的事件，显式配置组合后按组合筛选。每批在同一应用库事务中替换范围内的首段、重算受影响的去重结果并推进增量游标。正文加密保存，员工归属在查询时关联。相同提问可能来自多个模型，查询结果合并模型名称并排序。 | [SQL 提取与范围签名](../hengguan/hg/prompt_extract.py) · [提问查询](../hengguan/hg/prompt_views.py) |
| 员工日、周、月总结 | 有提问时按证据分组生成，有用量而无提问时采用模型调用统计，两者皆为空时记录无证据。生成器对证据脱敏，按字符预算分批调用配置的模型并验证引用。归档保存输入依据、模型和结果，相同输入指纹可复用已有结果。管理员可开启完整周、月的自动归档。 | [周期任务与归档](../hengguan/hg/period_audit.py) · [生成与引用检查](../hengguan/hg/summary_engine.py) |
| Moderations 模拟器 | `GET /connection-info` 提供接入信息，`POST /v1/moderations` 校验 Bearer、Content-Type 和输入结构。合法样例的固定结果为 `flagged=false`。它用于联调，实际内容判定由启用的审核引擎负责。 | [内置端点](../hengguan/hg/moderation.py) · [独立服务](../sub2-audit-simulator/app.py) |

## 运行与权限边界

- **Web** 提供同源静态页面及 `/api/` 接口。登录使用 scrypt 校验密码，浏览器持有 12 小时的 HttpOnly 会话 Cookie，应用库存放令牌摘要。服务端结合 `hg_users` 的角色与 `hg_user_menus` 的授权菜单检查接口访问。普通用户在授权菜单内跨工作室操作，查看者的查询另按工作室过滤。编辑菜单和修改密码都会在同一事务内撤销该账号的会话。TLS 反向代理部署可启用 `HG_SECURE_COOKIE=1`。[应用入口](../hengguan/hg/main.py) · [身份验证](../hengguan/hg/auth.py)
- **Worker** 每轮完成后等待 60 秒。它采集启用的平台、核对昨日并滚动复查较早日期，每轮最多处理八个待重建的日期分组。运营规则和通知约每 15 分钟处理一次，周期总结使用单独的后台线程。Web 的 `/health` 检查应用库连接；判断数据新鲜度还需看平台水位、对账日期和 worker 日志。[调度入口](../hengguan/hg/worker.py)
- **存储与密钥** 分开备份。MySQL 中保存来源事实、名册、绑定、归档、会话及运营配置。`HG_SECRET_KEY` 用于解密来源密码、已保存的模型 Key 和已提取的提问正文。配置外部总结模型后，生成任务会将处理后的证据文本发送到该端点。[应用库初始化](../hengguan/hg/db.py) · [模型配置](../hengguan/hg/llm_settings.py)

## 故障定位与恢复

| 现象 | 优先检查 | 恢复动作 |
| --- | --- | --- |
| 可以登录，报表数据停在旧日期 | worker 进程、平台启用状态、`hg_progress` 的状态与水位、只读连接测试 | 恢复 worker 或来源连接，观察水位推进，再对账最近完整日 |
| 历史某天缺失或源端迟到数据未计入 | 平台按日对账结果及源端保留期 | 在平台管理中重放对应日期；首次全量接入或回补中断可重跑同一条 `hg.backfill` 命令 |
| 平台合计有用量，员工明细少于合计 | 待归属用量、账号绑定及优先级更高的 Key 绑定 | 补齐或纠正身份绑定，重查同一月份和权限范围 |
| 提问为空或总结失败 | 平台的 `sql_prompts` 游标、源事件的身份快照与正文格式、显式组合及查看者的工作室范围 | 核对后追补提问或重试生成；无提问的用量摘要仅能说明调用情况 |
| 应用库需整体恢复 | 一致性备份及配套 Fernet 密钥 | 停止 Web 与 worker，把备份还原到新专库，配置原密钥，启动后按平台抽取完整日对账 |

部署参数、账号管理和回补命令见[中控台操作手册](../hengguan/README.md)。v4 原型的预期行为及冻结数据见[原型验收依据](agent-doc-analysis.md)。
