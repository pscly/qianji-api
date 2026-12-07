# 本机启动/停止钱迹账单接口
# 用法: .\start.ps1   或   .\start.ps1 -Stop
param(
    [switch]$Stop,
    [int]$Port = 50011
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Python = Join-Path (Split-Path -Parent $Root) ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { $Python = "python" }

# 已经用 Docker 部署时，这个脚本会和容器抢 50011，直接让路
$dockerRunning = (& docker ps --filter "name=qianji-api" --format "{{.Names}}" 2>$null) -eq "qianji-api"
if ($dockerRunning) {
    Write-Host "Docker 容器 qianji-api 正在运行并占用 50011。"
    Write-Host "请用 docker compose 管理：docker compose up -d / logs -f / down"
    exit 0
}

function Get-ServiceProc {
    Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like "*qianji_api*serve*" }
}

if ($Stop) {
    $procs = Get-ServiceProc
    if (-not $procs) { Write-Host "没有正在运行的钱迹接口进程"; exit 0 }
    foreach ($p in $procs) { Stop-Process -Id $p.ProcessId -Force }
    Write-Host "已停止: $($procs.ProcessId -join ', ')"
    exit 0
}

if (Get-ServiceProc) {
    Write-Host "已经在运行，端口 $Port"
    exit 0
}

$env:PYTHONPATH = $Root
# 与 Docker 部署共用同一份数据（./data/qianji.db）
$env:QIANJI_DB_PATH = Join-Path $Root "data\qianji.db"
$argList = @("-m", "qianji_api", "serve", "--port", "$Port")
$proc = Start-Process -FilePath $Python -ArgumentList $argList -WorkingDirectory $Root -WindowStyle Hidden -PassThru
Start-Sleep -Seconds 6

try {
    $h = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 10
    Write-Host "启动成功 (PID $($proc.Id)): $($h.Content)"
} catch {
    Write-Host "启动后健康检查失败: $($_.Exception.Message)"
}

# 顺带做一次增量同步，保证缓存是新的
try {
    $s = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/sync" -Method POST -TimeoutSec 90
    Write-Host "增量同步: $($s.Content)"
} catch {
    Write-Host "增量同步失败: $($_.Exception.Message)"
}
