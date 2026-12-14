@echo off
rem Update APEX on this stick to the latest version from GitHub. Double-click; needs Wi-Fi.
rem Keeps models\, data\ and keys.env exactly as they are. Close APEX before you run it.
setlocal
cd /d "%~dp0"
set "PY=runtime\win-x64\python\python.exe"
if not exist "%PY%" (
  echo.
  echo   This stick has no Windows runtime yet, so there is nothing to update.
  echo   See README.txt on the stick to fill it first.
  echo.
  pause
  exit /b 2
)
set "WORK=data\update"
if exist "%WORK%" rmdir /s /q "%WORK%"
mkdir "%WORK%" || goto failed
echo.
echo   Downloading the latest APEX...
"%PY%" -I -c "import io,sys,urllib.request,zipfile;zipfile.ZipFile(io.BytesIO(urllib.request.urlopen(sys.argv[1],timeout=180).read())).extractall(sys.argv[2])" "https://codeload.github.com/mahak867/ai-dev-engine/zip/refs/heads/main" "%WORK%" || goto failed
"%PY%" -I "%WORK%\ai-dev-engine-main\portable\update.py" --stick "%~dp0." --source "%WORK%\ai-dev-engine-main" || goto failed
rmdir /s /q "%WORK%"
echo.
echo   Done. Start APEX again with APEX.vbs.
echo.
pause
exit /b 0
:failed
echo.
echo   The update didn't finish, and APEX on this stick is unchanged. Check the Wi-Fi and try again.
echo.
pause
exit /b 1
