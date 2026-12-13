@echo off
rem quota-pool-guard Windows launcher
setlocal
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "ROOT=%~dp0.."
python -X utf8 "%ROOT%\bin\quota-pool-guard" %*
exit /b %ERRORLEVEL%
