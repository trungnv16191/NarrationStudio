Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$root = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
$appDir = Join-Path $root 'tools\autosound'
$python = Join-Path $root 'runtimes\python311\python\python.exe'
$app = Join-Path $appDir 'app.py'
$url = 'http://127.0.0.1:8776/'
$createdNew = $false
$mutex = New-Object System.Threading.Mutex($true, 'Global\AutoSoundDirectorControl', [ref]$createdNew)
if (-not $createdNew) { Start-Process $url; exit }

function Test-AutoSound {
    try { $null = Invoke-RestMethod -Uri ($url + 'api/status') -TimeoutSec 1; return $true } catch { return $false }
}
function Start-AutoSound {
    if (Test-AutoSound) { return }
    $env:PYTHONPYCACHEPREFIX = Join-Path $root 'data\autosound\cache\pycache'
    $env:TEMP = Join-Path $root 'data\autosound\cache\temp'
    $env:TMP = $env:TEMP
    New-Item -ItemType Directory -Force -Path $env:TEMP | Out-Null
    Start-Process -FilePath $python -ArgumentList ('"' + $app + '"') -WorkingDirectory $appDir -WindowStyle Hidden
    for ($i=0; $i -lt 40; $i++) { if (Test-AutoSound) { return }; Start-Sleep -Milliseconds 250 }
    throw 'AutoSound Director did not start.'
}
function Invoke-AutoSound($path, $body = @{}) {
    Start-AutoSound
    return Invoke-RestMethod -Method Post -Uri ($url + $path) -ContentType 'application/json' -Body ($body | ConvertTo-Json) -TimeoutSec 360
}
function Open-AutoSound { Start-AutoSound; Start-Process $url }

$tray = New-Object System.Windows.Forms.NotifyIcon
$tray.Icon = [System.Drawing.SystemIcons]::Application
$tray.Text = 'AutoSound Director'
$tray.Visible = $true
$menu = New-Object System.Windows.Forms.ContextMenuStrip
$open = $menu.Items.Add('Open AutoSound Director')
$start = $menu.Items.Add('Start Voice Engine')
$stop = $menu.Items.Add('Stop Voice Engine && Free GPU')
$menu.Items.Add('-') | Out-Null
$exit = $menu.Items.Add('Stop Everything && Exit')
$tray.ContextMenuStrip = $menu

$open.Add_Click({ Open-AutoSound })
$tray.Add_DoubleClick({ Open-AutoSound })
$start.Add_Click({
    try { $tray.ShowBalloonTip(1200,'AutoSound Director','Loading Chatterbox…',[System.Windows.Forms.ToolTipIcon]::Info); Invoke-AutoSound 'api/ltv/start' | Out-Null; Invoke-AutoSound 'api/ltv/preload' @{engine='chatterbox'} | Out-Null; $tray.ShowBalloonTip(1800,'AutoSound Director','Chatterbox is ready.',[System.Windows.Forms.ToolTipIcon]::Info) }
    catch { $tray.ShowBalloonTip(2500,'AutoSound error',$_.Exception.Message,[System.Windows.Forms.ToolTipIcon]::Error) }
})
$stop.Add_Click({
    try { Invoke-AutoSound 'api/ltv/unload' @{engine='all'} | Out-Null; $tray.ShowBalloonTip(1800,'AutoSound Director','All idle voice engines stopped. GPU memory released.',[System.Windows.Forms.ToolTipIcon]::Info) }
    catch { $tray.ShowBalloonTip(2500,'AutoSound error',$_.Exception.Message,[System.Windows.Forms.ToolTipIcon]::Error) }
})
$exit.Add_Click({
    $forceExit = $false
    try { if (Test-AutoSound) { Invoke-AutoSound 'api/ltv/unload' @{engine='all'} | Out-Null } }
    catch {
        $choice = [System.Windows.Forms.MessageBox]::Show('A generation job may still be running. Stop everything anyway?','AutoSound Director',[System.Windows.Forms.MessageBoxButtons]::YesNo,[System.Windows.Forms.MessageBoxIcon]::Warning)
        if ($choice -ne [System.Windows.Forms.DialogResult]::Yes) { return }
        $forceExit = $true
    }
    Get-CimInstance Win32_Process | Where-Object {
        $_.Name -eq 'LocalText2VoiceEngineHost.exe' -or
        ($_.Name -eq 'python.exe' -and $_.CommandLine -like ("*" + $app + "*"))
    } | ForEach-Object { Stop-Process -Id $_.ProcessId }
    $tray.Visible = $false
    [System.Windows.Forms.Application]::Exit()
})

try { Start-AutoSound; $tray.ShowBalloonTip(1500,'AutoSound Director','Control is ready in the system tray.',[System.Windows.Forms.ToolTipIcon]::Info) }
catch { $tray.ShowBalloonTip(3000,'AutoSound error',$_.Exception.Message,[System.Windows.Forms.ToolTipIcon]::Error) }
[System.Windows.Forms.Application]::Run()
$tray.Dispose()
$mutex.ReleaseMutex()
$mutex.Dispose()
