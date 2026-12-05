@echo off
rem Windows launcher: prefer the py launcher, fall back to python.
where py >nul 2>nul
if %ERRORLEVEL%==0 (
  py -3 -m run_journal %*
) else (
  python -m run_journal %*
)
