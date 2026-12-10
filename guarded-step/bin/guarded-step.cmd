@echo off
rem Windows launcher: `py -3` first, then `python` (same as the other tools).
setlocal
set "HERE=%~dp0"
set "PYTHONPATH=%HERE%..;%PYTHONPATH%"
py -3 -m guarded_step %*
if errorlevel 9009 python -m guarded_step %*
