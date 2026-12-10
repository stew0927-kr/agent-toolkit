@echo off
rem stream-guard(Windows) — py 런처가 있으면 py -3, 없으면 python.
setlocal
set "ROOT=%~dp0.."
if defined PYTHONPATH (
  set "PYTHONPATH=%ROOT%;%PYTHONPATH%"
) else (
  set "PYTHONPATH=%ROOT%"
)
rem 호출자가 준 PYTHON이 우선. %*는 괄호 블록 밖에서 한 번만 쓴다.
set "PY=python"
if defined PYTHON set "PY=%PYTHON%"
where py >nul 2>nul
if %ERRORLEVEL%==0 if not defined PYTHON set "PY=py -3"
%PY% -m stream_guard %*
exit /b %ERRORLEVEL%
