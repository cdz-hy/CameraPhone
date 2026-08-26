@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo === CameraPhone Desktop builder ===

set PY=
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo Python not found.
  pause
  exit /b 1
)

echo [1/4] Building virtual camera DLL if needed...
if not exist "%~dp0..\native\vcam\CameraPhoneVCam.dll" (
  call "%~dp0..\native\vcam\build_vcam.bat"
)

echo [2/4] Installing dependencies...
%PY% -m pip install "customtkinter>=5.2.2" "Pillow>=10.0.0" "numpy>=1.24.0" "pyinstaller>=6.3.0" -q

echo [3/4] Packaging EXE...
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist
%PY% -m PyInstaller --noconfirm --clean CameraPhoneDesktop.spec
if errorlevel 1 (
  echo Build failed.
  pause
  exit /b 1
)

echo [4/4] Copy sidecar DLL for easier registration...
if exist "%~dp0..\native\vcam\CameraPhoneVCam.dll" (
  copy /Y "%~dp0..\native\vcam\CameraPhoneVCam.dll" "dist\CameraPhoneVCam.dll" >nul
)

if exist "dist\CameraPhoneDesktop.exe" (
  for %%A in ("dist\CameraPhoneDesktop.exe") do echo EXE: %%~zA bytes
  dir dist
  echo.
  echo Done. Run dist\CameraPhoneDesktop.exe
) else (
  echo EXE missing
  pause
  exit /b 1
)
pause
