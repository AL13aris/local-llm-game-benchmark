@echo off
setlocal
cd /d "%~dp0"
python -X utf8 Tools\run_basalt_e0.py --mode measured
set RESULT=%ERRORLEVEL%
echo Exit code: %RESULT%
pause
exit /b %RESULT%
