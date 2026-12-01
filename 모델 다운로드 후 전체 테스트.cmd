@echo off
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0Tools\RunAllModels.ps1" -DownloadMissing
pause
