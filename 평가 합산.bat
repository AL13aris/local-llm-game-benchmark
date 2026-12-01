@echo off
chcp 65001 >nul
cd /d "%~dp0"
".\Runtime\Python\python.exe" -B ".\Tools\merge_dialogue_review.py"
set "RESULT=%ERRORLEVEL%"
echo.
pause
exit /b %RESULT%
