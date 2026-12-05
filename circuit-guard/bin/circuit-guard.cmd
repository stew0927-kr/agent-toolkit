@echo off
rem circuit-guard Windows launcher
setlocal
set "ROOT=%~dp0.."
python "%ROOT%\bin\circuit-guard" %*
exit /b %ERRORLEVEL%
