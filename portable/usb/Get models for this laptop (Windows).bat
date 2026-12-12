@echo off
rem Downloads the best local models for this laptop's RAM onto the stick (one time, needs Wi-Fi).
rem Afterwards APEX runs them fully offline. Add a tier to choose: 8gb, 16gb, 32gb, all, all+extras.
setlocal
cd /d "%~dp0"
set "PY=runtime\win-x64\python\python.exe"
if not exist "%PY%" (
  echo   This stick has no Windows runtime yet.
  pause
  exit /b 2
)
set "TIER=%~1"
if "%TIER%"=="" set "TIER=auto"
"%PY%" app\launch.py --get-models %TIER%
pause
