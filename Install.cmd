@echo off
title Install Narration Studio
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\Install-NarrationStudio.ps1"
if errorlevel 1 pause

