@echo off
setlocal
cd /d "%~dp0"
set GXX=D:\MinGW\MinGW-w64\mingw64\bin\g++.exe
if not exist "%GXX%" set GXX=g++

echo Building CameraPhoneVCam.dll (pure static, zero external MinGW deps) ...
"%GXX%" -shared -municode -O3 -std=c++17 ^
  -o CameraPhoneVCam.dll ^
  CameraPhoneVCam.cpp CameraPhoneVCam.def ^
  -static -static-libgcc -static-libstdc++ ^
  -lole32 -loleaut32 -lstrmiids -luuid -ladvapi32 -luser32 -lwinmm ^
  -Wl,--enable-stdcall-fixup
if errorlevel 1 (
  echo Build failed.
  exit /b 1
)
echo OK: %cd%\CameraPhoneVCam.dll
dir CameraPhoneVCam.dll

REM CameraPhoneDesktop.spec bundles desktop\CameraPhoneVCam.dll in preference to
REM this one, so keep them in sync -- otherwise rebuild here and the EXE ships
REM whatever stale copy is sitting in desktop\.
if exist "%~dp0..\..\desktop" (
  copy /Y CameraPhoneVCam.dll "%~dp0..\..\desktop\CameraPhoneVCam.dll" >nul
  echo Synced to desktop\CameraPhoneVCam.dll
)
