@echo off
setlocal
if "%~1"=="" (
  start "" /D "%~dp0" "%~dp0Afterimage.exe"
  exit /b 0
)
"%~dp0Afterimage-CLI.exe" %*
exit /b %errorlevel%
