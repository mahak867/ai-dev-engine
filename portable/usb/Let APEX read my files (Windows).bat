@echo off
rem Picks the folders APEX may read (read-only) and builds the offline search index.
rem The list and the index stay on this stick.
setlocal
cd /d "%~dp0"
set "PY=runtime\win-x64\python\python.exe"
if not exist "%PY%" (
  echo   This stick has no Windows runtime yet.
  pause
  exit /b 2
)
echo.
echo   APEX reads the folders you pick and never changes them. It always skips
echo   system folders, passwords, keys, .env files, browser profiles and
echo   git-ignored files. The list and the search index stay on this stick.
echo.
set "ANSWER="
set /p ANSWER=  Let APEX read your whole user folder (%USERPROFILE%)? [Y/N]: 
if /i "%ANSWER%"=="Y" goto home
set "FOLDER="
set /p FOLDER=  Paste the folder to add instead (for example C:\Users\you\code): 
if "%FOLDER%"=="" goto done
"%PY%" app\launch.py --apex folders add "%FOLDER%"
goto index
:home
"%PY%" app\launch.py --apex folders home
:index
echo.
echo   Building the search index (the first time can take a few minutes)...
"%PY%" app\launch.py --apex index
:done
echo.
echo   Run this again any time to add a folder or refresh the index.
pause