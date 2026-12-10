@echo off
rem Windows 래퍼: py -3 → python 순서로 시도한다.
setlocal
set HERE=%~dp0..
where py >nul 2>nul
if %ERRORLEVEL%==0 (
  py -3 "%HERE%\dg.py" %*
) else (
  python "%HERE%\dg.py" %*
)
exit /b %ERRORLEVEL%
