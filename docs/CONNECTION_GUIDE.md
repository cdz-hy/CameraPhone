# CameraPhone 连接指南

将 Android 手机摄像头作为 Windows 系统摄像头使用。支持 USB 与无线。当前仅传输视频。

**版本：** 与 APK `versionName` 保持一致（见 `android/app/build.gradle.kts`）。

## 准备工作

1. **Android 端**：安装 `CameraPhone-vX.Y.Z-release.apk`，授予相机与通知权限。
2. **电脑端**：运行 `CameraPhoneDesktop.exe`。首次启动会注册 **CameraPhone Virtual Camera**。
3. **OBS（可选）**：仅当目标软件识别不到内置虚拟摄像头时再考虑 OBS Virtual Camera。

## USB 有线连接（推荐）

1. 开启开发者选项与 USB 调试，数据线连接并授权。
2. 手机打开 CameraPhone →「启动服务」（默认端口 8888）。
3. 电脑端选「USB 数据线」→「一键连接（USB）」。  
   软件自动完成 `adb forward`，无需手敲命令。
4. 若提示 **Address already in use**：是电脑本机端口被占用，软件会自动改用 8899 等其它本机端口；手机监听端口不必改。

手动排查命令：

```
adb devices
adb forward --list
adb forward tcp:8888 tcp:8888
```

## 无线 Wi-Fi

1. 手机与电脑同一 Wi-Fi（避免访客网络隔离）。
2. 手机「启动服务」，记下首页 IP（如 `192.168.1.23:8888`）。
3. 电脑选「无线 Wi-Fi」，填 IP 与端口，一键连接。
4. 卡顿时建议 **720p / 30FPS / 画质 60–70**。

## 双端设置同步

- 连接后，电脑端改分辨率/帧率/画质/摄像头会立即同步到手机。
- 点「一键连接」时以电脑端参数为准，并写回手机设置。
- 手机可关闭「本地预览」省电，推流不受影响。

## 在会议 / 直播软件中选用

| 软件 | 设置位置 |
|------|----------|
| 腾讯会议 | 设置 → 视频 → 摄像头 |
| OBS Studio | 来源 → 视频采集设备 |
| 哔哩哔哩直播姬 | 摄像头 / 视频源 |

均选择 **CameraPhone Virtual Camera**。列表为空时先在电脑端启用虚拟摄像头；若提示权限，请以管理员身份运行一次 EXE。

## 参数建议

| 场景 | 分辨率 | FPS | 画质 |
|------|--------|-----|------|
| 会议 | 1280x720 | 30 | 60-75 |
| 直播 | 720p / 1080p | 30 | 80-90 |
| 弱网 | 480p | 15-24 | 55-70 |

## 故障排查

- **USB 无设备**：`adb devices`、重新授权、换线/换口。
- **端口占用**：两端同时改端口。
- **无线连不上**：同网段、互 ping、防火墙。
- **无画面**：相机权限、关闭其它相机 App、保持 App 前台。
- **无虚拟摄像头**：电脑端启用；必要时管理员运行 EXE 写 HKLM。
- **卡顿**：USB 优先；720p30；画质 60-75；可关手机本地预览。

## 版本与打包

- Android：`scripts/build_android_release.bat`  
  产物：`android/app/build/outputs/apk/release/CameraPhone-v{version}-release.apk`
- 桌面：`desktop/build_exe.bat` → `desktop/dist/CameraPhoneDesktop.exe`

## 协议

详见 [PROTOCOL.md](PROTOCOL.md)。
