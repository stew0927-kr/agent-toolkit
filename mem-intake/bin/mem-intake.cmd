@echo off
rem mem-intake Windows launcher
setlocal
set "PY=python"
where python >nul 2>nul
if errorlevel 1 set "PY=py -3"
%PY% -X utf8 "%~dp0mem-intake" %*
if errorlevel 9009 (
  echo mem-intake: Python 3.10+ is required 1>&2
  exit /b 1
)
exit /b %ERRORLEVEL%
