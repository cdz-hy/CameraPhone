@echo off
setlocal
cd /d "%~dp0"
set ANDROID_HOME=D:\Android Studio\Sdk
set JAVA_HOME=D:\Android Studio\android-studio-2025.1.3.7\jbr
set GRADLE=D:\Android Studio\android-studio-2025.1.3.7\Gradle\wrapper\dists\gradle-8.13-bin\5xuhj0ry160q40clulazy9h7d\gradle-8.13\bin\gradle.bat

if not exist "%GRADLE%" (
  echo Gradle not found. Open the project in Android Studio instead.
  exit /b 1
)

echo Building CameraPhone release APK...
"%GRADLE%" -p "%~dp0..\android" :app:assembleRelease --console=plain
if errorlevel 1 (
  echo Release build failed.
  exit /b 1
)

echo.
echo Release APK:
dir /b "%~dp0..\android\app\build\outputs\apk\release\*.apk"
echo.
echo Full path:
for %%F in ("%~dp0..\android\app\build\outputs\apk\release\CameraPhone-v*-release.apk") do echo %%~fF
