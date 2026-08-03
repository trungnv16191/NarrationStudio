$ErrorActionPreference = 'Stop'
$root = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
throw 'Run Install.cmd from a newer NarrationStudio release to perform an in-place update. Project and data folders are preserved.'

