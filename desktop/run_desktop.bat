@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if %ERRORLEVEL%==0 (
  py -3 run_desktop.py
) else (
  python run_desktop.py
)
if %ERRORLEVEL% neq 0 (
  echo.
  echo Failed to start. Run install_desktop.bat first.
  pause
)
