@echo off
rem agent-hooks 런처(Windows) — py 런처가 있으면 py -3, 없으면 python.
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
if defined PYTHONPATH (
  set "PYTHONPATH=%ROOT%;%PYTHONPATH%"
) else (
  set "PYTHONPATH=%ROOT%"
)
%PY% -m agent_hooks %*
exit /b %ERRORLEVEL%
