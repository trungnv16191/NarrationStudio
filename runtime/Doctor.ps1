$ErrorActionPreference = 'Continue'
$root = Split-Path $PSScriptRoot -Parent
$checks = [ordered]@{
    'Python environment' = Test-Path (Join-Path $root 'repo\.venv\Scripts\python.exe')
    'LocalText2Voice source' = Test-Path (Join-Path $root 'repo\app\tts\qwen_manager.py')
    'Narration Studio' = Test-Path (Join-Path $root 'studio\app.py')
    'VoiceDesign overlay' = Select-String -Quiet -LiteralPath (Join-Path $root 'repo\app\tts\qwen_manager.py') -Pattern 'VOICE_DESIGN_1_7B_MODEL_REPO'
}
try { $checks['Studio API'] = [bool](Invoke-RestMethod 'http://127.0.0.1:8776/api/status' -TimeoutSec 2) } catch { $checks['Studio API'] = $false }
$checks.GetEnumerator() | ForEach-Object { '{0,-28} {1}' -f $_.Key, $(if ($_.Value) {'OK'} else {'FAILED'}) }
if ($checks.Values -contains $false) { exit 1 }

