[CmdletBinding()]
param([int]$Port=60287, [string]$ListenAddress="127.0.0.1")
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
if (!(Test-Path -LiteralPath (Join-Path $root ".env"))) { throw "请先按 README 配置 .env" }
$python = (Get-Command python).Source
$runtime = Join-Path $root "runtime"
New-Item -ItemType Directory -Force $runtime | Out-Null
function Run-Service($name, $argsList, $signature) {
    $pidFile = Join-Path $runtime "$name.pid"
    if (Test-Path -LiteralPath $pidFile) {
        $oldId = [int](Get-Content -Raw -LiteralPath $pidFile)
        $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$oldId"
        if ($proc -and $proc.CommandLine.Contains($signature)) {
            Write-Output "$name 已在运行 (PID $oldId)"
            return
        }
    }
    if ($name -eq "web" -and (Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)) {
        throw "端口 $Port 已被使用"
    }
    $p = Start-Process $python -ArgumentList $argsList -WorkingDirectory $root -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $runtime "$name.log") -RedirectStandardError (Join-Path $runtime "$name-error.log")
    $p.Id | Set-Content $pidFile
    Write-Output "$name PID $($p.Id)"
}
Run-Service "web" @("-m","uvicorn","hg.main:app","--host",$ListenAddress,"--port",$Port,"--no-access-log") "hg.main:app"
$healthy=$false
for($i=0;$i -lt 30;$i++) {
    try {
        $target=if($ListenAddress -eq "0.0.0.0"){"127.0.0.1"}else{$ListenAddress}
        $health=Invoke-RestMethod "http://${target}:$Port/health" -TimeoutSec 3
        if($health.status -in @("ok","setup")){$healthy=$true;break}
    } catch { Start-Sleep -Milliseconds 500 }
}
if(!$healthy){throw "Web 服务启动失败，请检查 runtime/web-error.log"}
Run-Service "worker" @("-m","hg.worker") "-m hg.worker"
Write-Output "http://${target}:$Port/"

