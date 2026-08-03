@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$app = Join-Path '%~dp0' 'app.py'; $targets = Get-CimInstance Win32_Process ^| Where-Object { $_.Name -eq 'LocalText2VoiceEngineHost.exe' -or ($_.Name -eq 'python.exe' -and $_.CommandLine -like ('*' + $app + '*')) }; $targets ^| ForEach-Object { Stop-Process -Id $_.ProcessId }; Write-Host 'AutoSound Director and LocalText2Voice EngineHost stopped.'"
pause
