@echo off
rem compaction-gate Windows launcher
setlocal
set "ROOT=%~dp0.."
where python >nul 2>nul
if errorlevel 1 (
  py -3 -X utf8 "%ROOT%\bin\compaction-gate" %*
) else (
  python -X utf8 "%ROOT%\bin\compaction-gate" %*
)
exit /b %ERRORLEVEL%
