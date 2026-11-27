$ErrorActionPreference="Stop"
$runtime=Join-Path (Resolve-Path (Join-Path $PSScriptRoot "..")).Path "runtime"
foreach ($name in @("worker","web")) {
    $file=Join-Path $runtime "$name.pid"
    if(!(Test-Path -LiteralPath $file)){continue}
    $savedId=[int](Get-Content -LiteralPath $file -Raw)
    $p=Get-CimInstance Win32_Process -Filter "ProcessId=$savedId"
    $signature=if($name -eq "web"){"hg.main:app"}else{"-m hg.worker"}
    if($p -and $p.CommandLine.Contains($signature)){
        Stop-Process -Id $savedId
        Wait-Process -Id $savedId -Timeout 15 -ErrorAction SilentlyContinue
    }
    Remove-Item -LiteralPath $file
}

