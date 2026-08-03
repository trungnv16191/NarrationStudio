param([switch]$OpenBrowser, [switch]$NoBrowser)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$appDir = Join-Path $root 'studio'
$python = Join-Path $root 'repo\.venv\Scripts\python.exe'
$app = Join-Path $appDir 'app.py'
$data = Join-Path $root 'data'
$temp = Join-Path $data 'temp'
$logs = Join-Path $data 'logs'
New-Item -ItemType Directory -Force -Path $temp,$logs | Out-Null

$env:LTV_ROOT = $root
$env:AUTOSOUND_NARRATION_ONLY = '1'
$env:LOCALTEXT2VOICE_ASSETS_BASE_DIR = $root
$env:HOME = Join-Path $data 'home'
$env:USERPROFILE = $env:HOME
$env:APPDATA = Join-Path $data 'appdata\roaming'
$env:LOCALAPPDATA = Join-Path $data 'appdata\local'
$env:TEMP = $temp; $env:TMP = $temp; $env:TMPDIR = $temp
$env:PIP_CACHE_DIR = Join-Path $data 'pip-cache'
$env:HF_HOME = Join-Path $data 'huggingface'
$env:HUGGINGFACE_HUB_CACHE = Join-Path $data 'huggingface\hub'
$env:TRANSFORMERS_CACHE = Join-Path $data 'huggingface\transformers'
$env:TORCH_HOME = Join-Path $data 'torch'
$env:XDG_CACHE_HOME = Join-Path $data 'cache'
$env:XDG_CONFIG_HOME = Join-Path $data 'config'
$env:XDG_DATA_HOME = Join-Path $data 'share'
$env:PYTHONPYCACHEPREFIX = Join-Path $data 'pycache'
$env:CUDA_CACHE_PATH = Join-Path $data 'cuda-cache'
$env:TORCHINDUCTOR_CACHE_DIR = Join-Path $data 'torchinductor'
$env:TRITON_CACHE_DIR = Join-Path $data 'triton'
$env:NUMBA_CACHE_DIR = Join-Path $data 'numba-cache'
$env:MPLCONFIGDIR = Join-Path $data 'matplotlib'

$url = 'http://127.0.0.1:8776/'
try { Invoke-RestMethod -Uri ($url + 'api/status') -TimeoutSec 1 | Out-Null }
catch {
    $studioProcess = Start-Process -FilePath $python -ArgumentList @($app) -WorkingDirectory $appDir -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $logs 'studio.stdout.log') `
        -RedirectStandardError (Join-Path $logs 'studio.stderr.log')
    try { $studioProcess.PriorityClass = 'AboveNormal' } catch {}
    for ($i=0; $i -lt 80; $i++) {
        Start-Sleep -Milliseconds 250
        try { Invoke-RestMethod -Uri ($url + 'api/status') -TimeoutSec 1 | Out-Null; break } catch {}
    }
}
if ($OpenBrowser -and -not $NoBrowser) { Start-Process $url }
