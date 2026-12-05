@echo off
rem cron-guard 런처(Windows) — py 런처가 있으면 py -3, 없으면 python.
setlocal
set "ROOT=%~dp0.."
if defined PYTHON (
  set "PY=%PYTHON%"
) else (
  where py >nul 2>nul
  if not errorlevel 1 (
    set "PY=py -3"
  ) else (
    set "PY=python"
  )
)
set "PYTHONPATH=%ROOT%;%PYTHONPATH%"
%PY% -m cron_guard %*
exit /b %ERRORLEVEL%
