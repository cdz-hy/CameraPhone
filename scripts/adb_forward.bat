@echo off
setlocal
cd /d "%~dp0"
where adb >nul 2>nul
if %ERRORLEVEL% neq 0 (
  echo adb not found in PATH.
  pause
  exit /b 1
)
set PORT=8888
if not "%~1"=="" set PORT=%~1
echo Running: adb forward tcp:%PORT% tcp:%PORT%
adb forward tcp:%PORT% tcp:%PORT%
adb forward --list
adb devices
pause
