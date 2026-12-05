@echo off
rem Windows launcher for py-codegraph: prefer "py -3", fall back to python.
setlocal
set "PYTHONPATH=%~dp0..;%PYTHONPATH%"
py -3 -m py_codegraph %*
if errorlevel 1 (
  python -m py_codegraph %*
)
