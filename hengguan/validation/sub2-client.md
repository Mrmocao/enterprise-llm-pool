# Sub2 后台模拟审计联调

2026-11-25 使用 Go 1.27.4、交付目录附带的 Sub2 后端源码和运行在 `127.0.0.1:60287` 的衡观服务进行验证。测试程序构造内存设置仓库，在隔离的 Gin 路由调用管理端 `ContentModerationHandler.TestAPIKeys`。Sub2 的实际 Go 客户端通过 TCP 向衡观发送一条合成文本，解析结果并记录成功次数。

```text
Sub2 admin HTTP 200, moderation HTTP 200, successful calls 1, flagged false, categories 13
```

## 重跑

先启动衡观并给当前终端注入服务对应的 `SUB2_MOCK_KEY`。在 `hengguan` 目录运行以下 PowerShell，需安装 Go 1.27.4 并能下载 Sub2 的依赖。临时 overlay 让 Go 在参考工程的模块中编译测试程序。

```powershell
$probe = (Resolve-Path validation/sub2-client.go).Path
$module = (Resolve-Path ../sub2api-main/backend).Path
$scratch = New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) ('hengguan-sub2-' + [guid]::NewGuid()))
$target = Join-Path $module 'hengguan_smoke.go'
$overlay = Join-Path $scratch.FullName 'overlay.json'
$mapping = @{}
$mapping[$target] = $probe
[IO.File]::WriteAllText($overlay, (ConvertTo-Json -Depth 4 -InputObject @{Replace=$mapping}))
Push-Location $module
try { go run "-overlay=$overlay" $target } finally { Pop-Location }
```

## 接口回归

`python -m pytest -q tests/test_moderation.py` 通过 5 项测试。单文本、双文本批次和图文片段分别返回 1、2、1 项结果。无效 JSON、未授权、超出 32 MiB、超过 2048 个文本和不支持的内容类型分别覆盖 400、401、413 和 415。管理窗口连接不可达端口时返回 502。
