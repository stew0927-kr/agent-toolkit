@echo off
setlocal
set "ROOT=%~dp0.."
if defined PYTHONPATH (
  set "PYTHONPATH=%ROOT%;%PYTHONPATH%"
) else (
  set "PYTHONPATH=%ROOT%"
)
where python >nul 2>nul
if %ERRORLEVEL%==0 (
  python -m merge_gate %*
) else (
  py -3 -m merge_gate %*
)
exit /b %ERRORLEVEL%
