@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 "%~dp0openpath_cli.py" %*
  exit /b %errorlevel%
)
python "%~dp0openpath_cli.py" %*
exit /b %errorlevel%
