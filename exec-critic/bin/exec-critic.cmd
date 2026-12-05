@echo off
rem exec-critic launcher (Windows)
set "ROOT=%~dp0.."
python -c "import sys,os;sys.path.insert(0,os.path.abspath(r'%ROOT%'));from exec_critic.cli import main;sys.exit(main(sys.argv[1:]))" %*
exit /b %ERRORLEVEL%
