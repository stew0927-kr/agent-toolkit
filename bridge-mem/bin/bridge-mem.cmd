@echo off
rem bridge-mem Windows launcher
setlocal
set "ROOT=%~dp0.."
where python >nul 2>nul
if errorlevel 1 (
  py -3 -X utf8 "%ROOT%\bin\bridge-mem" %*
) else (
  python -X utf8 "%ROOT%\bin\bridge-mem" %*
)
exit /b %ERRORLEVEL%
