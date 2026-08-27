@echo off
setlocal
cd /d "%~dp0"
set ANDROID_HOME=D:\Android Studio\Sdk
set JAVA_HOME=D:\Android Studio\android-studio-2025.1.3.7\jbr
set GRADLE=D:\Android Studio\android-studio-2025.1.3.7\Gradle\wrapper\dists\gradle-8.13-bin\5xuhj0ry160q40clulazy9h7d\gradle-8.13\bin\gradle.bat

if not exist "%GRADLE%" (
  echo Gradle not found. Open the project in Android Studio instead.
  pause
  exit /b 1
)

"%GRADLE%" -p "%~dp0..\android" :app:assembleDebug
echo.
echo APK output: android\app\build\outputs\apk\debug\app-debug.apk
pause
