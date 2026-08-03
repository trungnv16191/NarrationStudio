param([int]$IntervalSeconds = 15)
$ErrorActionPreference = 'Continue'
$root = Split-Path $PSScriptRoot -Parent
$launcher = Join-Path $PSScriptRoot 'Start-NarrationStudio.ps1'
$logDir = Join-Path $root 'data\logs'
$log = Join-Path $logDir 'watchdog.log'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
while ($true) {
    $healthy = $false
    try { $healthy = [bool](Invoke-RestMethod 'http://127.0.0.1:8776/api/status' -TimeoutSec 3) } catch {}
    if (-not $healthy) {
        Add-Content -LiteralPath $log -Value "$(Get-Date -Format s) Studio unavailable; restarting."
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $launcher -NoBrowser
    }
    Start-Sleep -Seconds ([Math]::Max(5,$IntervalSeconds))
}

