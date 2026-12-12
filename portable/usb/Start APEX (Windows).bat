@echo off
rem APEX portable launcher for Windows. Double-click to start; no install needed.
setlocal
cd /d "%~dp0"
set "PY=runtime\win-x64\python\python.exe"
if not exist "%PY%" (
  echo.
  echo   This stick has no Windows runtime yet. On a laptop with internet run:
  echo   python portable\prepare.py --dest "%~dp0." --platforms win-x64
  echo.
  if /i not "%~1"=="--check" pause
  exit /b 2
)
"%PY%" app\launch.py %*
set "CODE=%ERRORLEVEL%"
if not "%CODE%"=="0" if /i not "%~1"=="--check" pause
exit /b %CODE%
