@echo off
rem fetch-sentry Windows launcher
setlocal
set "ROOT=%~dp0.."
set "PY=python"
where python >nul 2>nul
if errorlevel 1 set "PY=py -3"
%PY% -X utf8 "%ROOT%\bin\fetch-sentry" %*
exit /b %ERRORLEVEL%
