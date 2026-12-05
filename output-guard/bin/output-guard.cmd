@echo off
rem output-guard Windows launcher: py -3 -> python fallback
setlocal
set "HERE=%~dp0.."
set "PYTHONPATH=%HERE%;%PYTHONPATH%"
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 -m output_guard %*
) else (
  python -m output_guard %*
)
endlocal
