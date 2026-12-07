@echo off
rem Windows: python3가 없으면 py -3으로 폴백한다.
setlocal
set "PYTHONPATH=%~dp0..;%PYTHONPATH%"
where python3 >nul 2>nul
if %ERRORLEVEL%==0 (
  python3 -m prefix_guard %*
) else (
  py -3 -m prefix_guard %*
)
exit /b %ERRORLEVEL%
