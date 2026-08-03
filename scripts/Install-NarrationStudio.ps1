[CmdletBinding()]
param(
    [string]$InstallDir,
    [switch]$EnableWatchdog,
    [switch]$NoShortcut,
    [switch]$NoLaunch
)
$ErrorActionPreference = 'Stop'
$packageRoot = Split-Path $PSScriptRoot -Parent
$upstreamCommit = 'cb22d3c09ae4f9c9b265462855f07279a5944dc5'

if (-not $InstallDir) {
    Add-Type -AssemblyName Microsoft.VisualBasic
    $default = if (Test-Path 'D:\') {'D:\NarrationStudio'} else {'C:\NarrationStudio'}
    $InstallDir = [Microsoft.VisualBasic.Interaction]::InputBox('Choose one folder for the app, models, cache, projects, temp and output:','Install Narration Studio',$default)
    if ([string]::IsNullOrWhiteSpace($InstallDir)) { exit 1 }
}
$root = [IO.Path]::GetFullPath($InstallDir.Trim().TrimEnd('\'))
if ($root -match '^[A-Za-z]:\\?$') { throw 'Choose a dedicated folder, not the root of a drive.' }
$data = Join-Path $root 'data'; $temp = Join-Path $data 'temp'
New-Item -ItemType Directory -Force -Path $root,$data,$temp,(Join-Path $root 'output'),(Join-Path $root 'projects') | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $root 'runtime') | Out-Null

$env:HOME = Join-Path $data 'home'; $env:USERPROFILE = $env:HOME
$env:APPDATA = Join-Path $data 'appdata\roaming'; $env:LOCALAPPDATA = Join-Path $data 'appdata\local'
$env:TEMP = $temp; $env:TMP = $temp; $env:PIP_CACHE_DIR = Join-Path $data 'pip-cache'
$env:HF_HOME = Join-Path $data 'huggingface'; $env:TORCH_HOME = Join-Path $data 'torch'

$python = $null; $pythonArgs = @()
$launcher = Get-Command 'py.exe' -ErrorAction SilentlyContinue
if ($launcher) { $python = $launcher.Source; $pythonArgs = @('-3') }
if (-not $python) {
    $launcher = Get-Command 'python.exe' -ErrorAction SilentlyContinue
    if ($launcher) { $python = $launcher.Source }
}
if (-not $python) { throw 'Python 3.11 or newer is required. Install Python, then run Install.cmd again.' }

$repo = Join-Path $root 'repo'
if (-not (Test-Path (Join-Path $repo 'app'))) {
    $zip = Join-Path $temp 'localtext2voice.zip'; $extract = Join-Path $temp 'upstream'
    Invoke-WebRequest "https://github.com/estebanstifli/LocalText2Voice/archive/$upstreamCommit.zip" -OutFile $zip
    Expand-Archive -LiteralPath $zip -DestinationPath $extract -Force
    $source = Get-ChildItem -LiteralPath $extract -Directory | Select-Object -First 1
    Move-Item -LiteralPath $source.FullName -Destination $repo
}
Copy-Item -Path (Join-Path $packageRoot 'overlay\*') -Destination $repo -Recurse -Force
$audioPipeline = Join-Path $repo 'app\core\audio_pipeline.py'
if (Test-Path -LiteralPath $audioPipeline) {
    $pipelineSource = Get-Content -LiteralPath $audioPipeline -Raw
    $adaptivePolicy = @'
        if engine == "chatterbox":
            # Honour the configured limit while retaining sentence-safe grouping.
            max_chars = max(160, min(int(options.chunk_size), 1200))
            target_chars = max(120, int(max_chars * 0.77))
            return (target_chars, max_chars, 45)
'@
    $fixedPolicyPattern = '(?m)^        if engine == "chatterbox":\r?\n            return \(230, 300, 45\)\r?$'
    if ([regex]::IsMatch($pipelineSource, $fixedPolicyPattern)) {
        [regex]::Replace($pipelineSource, $fixedPolicyPattern, $adaptivePolicy) |
            Set-Content -LiteralPath $audioPipeline -Encoding UTF8
    }
}
$studioTarget = Join-Path $root 'studio'
New-Item -ItemType Directory -Force -Path $studioTarget | Out-Null
Copy-Item -Path (Join-Path $packageRoot 'studio\*') -Destination $studioTarget -Recurse -Force
Copy-Item -Path (Join-Path $packageRoot 'runtime\*') -Destination (Join-Path $root 'runtime') -Recurse -Force

$configPath = Join-Path $repo 'config.json'
if (-not (Test-Path -LiteralPath $configPath)) {
    $configExample = Join-Path $repo 'config.example.json'
    if (Test-Path -LiteralPath $configExample) { Copy-Item -LiteralPath $configExample -Destination $configPath }
}
if (Test-Path -LiteralPath $configPath) {
    $config = Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json
    $config.storage.base_dir = $root.Replace('\','/')
    $config.output_dir = Join-Path $root 'output'
    $config.engine_chunk_sizes.chatterbox = 500
    $gpuMemory = 0
    if (Get-Command nvidia-smi.exe -ErrorAction SilentlyContinue) {
        $gpuMemory = [int]((nvidia-smi.exe --query-gpu=memory.total --format=csv,noheader,nounits | Select-Object -First 1).Trim())
    }
    if ($gpuMemory -ge 8000) {
        $config.chatterbox.device = 'cuda'
        $config.review.device = 'cuda'
        $config.review.compute_type = 'float16'
    }
    $config | ConvertTo-Json -Depth 100 | Set-Content -LiteralPath $configPath -Encoding UTF8
}

$venvPython = Join-Path $repo '.venv\Scripts\python.exe'
if (-not (Test-Path $venvPython)) { & $python @pythonArgs -m venv (Join-Path $repo '.venv') }
& $venvPython -m pip install --upgrade pip
& $venvPython -m pip install -r (Join-Path $repo 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'Python dependency installation failed.' }

if (-not $NoShortcut) {
    $desktop = [Environment]::GetFolderPath('Desktop')
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut((Join-Path $desktop 'Narration Studio.lnk'))
    $shortcut.TargetPath = 'powershell.exe'
    $shortcut.Arguments = '-NoProfile -ExecutionPolicy Bypass -File "' + (Join-Path $root 'runtime\Start-NarrationStudio.ps1') + '" -OpenBrowser'
    $shortcut.WorkingDirectory = $root; $shortcut.Save()
}

if ($EnableWatchdog) {
    $action = 'powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "' + (Join-Path $root 'runtime\Watchdog-NarrationStudio.ps1') + '"'
    schtasks.exe /Create /TN 'Narration Studio Watchdog' /SC ONLOGON /TR $action /F | Out-Null
}
if (-not $NoLaunch) { & (Join-Path $root 'runtime\Start-NarrationStudio.ps1') -OpenBrowser }
