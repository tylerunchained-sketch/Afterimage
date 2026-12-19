@echo off
setlocal
set "PYTHONUTF8=1"
set "PYTHONPATH=%~dp0;%PYTHONPATH%"
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo Install the project environment first. See README.md.
  exit /b 2
)
if "%~1"=="" (
  start "" /D "%~dp0" "%~dp0.venv\Scripts\pythonw.exe" -m afterimage gui
  exit /b 0
)
"%~dp0.venv\Scripts\python.exe" -m afterimage %*
exit /b %errorlevel%
