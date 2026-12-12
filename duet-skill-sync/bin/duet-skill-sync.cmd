@echo off
rem Windows launcher: prefer the py launcher, fall back to python.
rem Set PYTHONPATH like the POSIX launcher so a bare checkout works too.
setlocal
set "ROOT=%~dp0.."
if defined PYTHONPATH (
  set "PYTHONPATH=%ROOT%;%PYTHONPATH%"
) else (
  set "PYTHONPATH=%ROOT%"
)
rem Interpreter is chosen first, then the module runs once outside any
rem parenthesised block: %* inside "if (...)" breaks on args containing ) or &.
set "PY=python"
where py >nul 2>nul
if %ERRORLEVEL%==0 set "PY=py -3 -X utf8"
%PY% -m duet_skill_sync %*
exit /b %ERRORLEVEL%
