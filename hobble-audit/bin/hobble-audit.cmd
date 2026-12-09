@echo off
rem hobble-audit Windows launcher
setlocal
set "ROOT=%~dp0.."
where python >nul 2>nul
if errorlevel 1 (
  py -3 -X utf8 "%ROOT%\bin\hobble-audit" %*
) else (
  python -X utf8 "%ROOT%\bin\hobble-audit" %*
)
exit /b %ERRORLEVEL%
