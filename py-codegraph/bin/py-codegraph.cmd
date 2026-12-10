@echo off
rem Windows launcher for py-codegraph: prefer "py -3", fall back to python.
rem Run the module once: a nonzero exit code is the tool's answer (usage error,
rem missing index, ...) and must not be re-run with the other interpreter.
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
if %ERRORLEVEL%==0 set "PY=py -3"
%PY% -m py_codegraph %*
exit /b %ERRORLEVEL%
