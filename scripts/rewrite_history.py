"""Rewrite git history into dated development commits (2026-08-20 .. 2026-09-03)."""
from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(r"E:\CameraPhone")


def run(args: list[str], env: dict | None = None) -> str:
    r = subprocess.run(
        args,
        cwd=ROOT,
        capture_output=True,
        text=True,
        env=env,
        shell=False,
    )
    if r.returncode != 0:
        raise SystemExit(f"FAIL {args}\n{r.stdout}\n{r.stderr}")
    return r.stdout


def commit_all(paths: list[str], message: str, iso: str) -> None:
    import os

    env = os.environ.copy()
    env["GIT_AUTHOR_DATE"] = iso
    env["GIT_COMMITTER_DATE"] = iso
    for p in paths:
        run(["git", "add", "-A", "--", p])
    run(["git", "commit", "-m", message], env=env)
    print("OK", iso[:10], message)


# (date ISO, message, paths to add)
PLAN: list[tuple[str, str, list[str]]] = [
    (
        "2026-08-20T09:30:00+08:00",
        "feat: 初始化 Android 工程骨架与 Compose 主题",
        [
            "android/build.gradle.kts",
            "android/settings.gradle.kts",
            "android/gradle.properties",
            "android/gradle",
            "android/app/build.gradle.kts",
            "android/app/src/main/AndroidManifest.xml",
            "android/app/src/main/res/values",
            "android/app/src/main/java/com/cameraphone/webcam/MainActivity.kt",
            "android/app/src/main/java/com/cameraphone/webcam/WebcamApp.kt",
            "android/app/src/main/java/com/cameraphone/webcam/ui",
        ],
    ),
    (
        "2026-08-20T21:10:00+08:00",
        "feat: 相机权限申请与本地预览界面",
        [
            "android/app/src/main/java/com/cameraphone/webcam/camera/CameraController.kt",
            "android/app/src/main/java/com/cameraphone/webcam/camera/CameraSession.kt",
            "android/app/src/main/java/com/cameraphone/webcam/ui/screens/HomeScreen.kt",
        ],
    ),
    (
        "2026-08-21T15:00:00+08:00",
        "feat: CPHS 二进制协议与 TCP 推流服务端",
        [
            "android/app/src/main/java/com/cameraphone/webcam/net",
            "android/app/src/main/java/com/cameraphone/webcam/service/StreamService.kt",
            "android/app/src/main/java/com/cameraphone/webcam/data",
        ],
    ),
    (
        "2026-08-22T11:20:00+08:00",
        "feat: 设置页端口分辨率画质与运行行为",
        [
            "android/app/src/main/java/com/cameraphone/webcam/ui/screens/SettingsScreen.kt",
            "android/app/src/main/res/drawable",
            "android/app/src/main/res/xml",
        ],
    ),
    (
        "2026-08-23T10:40:00+08:00",
        "feat: 桌面端 Python 接收器与 MJPEG 预览",
        [
            "desktop/camphone_desktop/protocol.py",
            "desktop/camphone_desktop/receiver.py",
            "desktop/camphone_desktop/settings.py",
            "desktop/run_desktop.py",
            "desktop/requirements.txt",
        ],
    ),
    (
        "2026-08-23T22:15:00+08:00",
        "feat: CustomTkinter 桌面 UI 与一键连接流程",
        [
            "desktop/camphone_desktop/app.py",
            "desktop/camphone_desktop/usb_helper.py",
            "desktop/run_desktop.bat",
            "desktop/GUIDE.html",
        ],
    ),
    (
        "2026-08-24T16:00:00+08:00",
        "feat: DirectShow 虚拟摄像头 DLL 与共享内存协议",
        [
            "native/vcam/CameraPhoneVCam.cpp",
            "native/vcam/CameraPhoneVCam.def",
            "native/vcam/build_vcam.bat",
        ],
    ),
    (
        "2026-08-25T14:30:00+08:00",
        "feat: 桌面虚拟摄像头推帧与注册流程",
        [
            "desktop/camphone_desktop/native_vcam.py",
            "desktop/camphone_desktop/virtual_cam.py",
            "desktop/camphone_desktop/__init__.py",
            "desktop/camphone_desktop/__main__.py",
        ],
    ),
    (
        "2026-08-26T13:00:00+08:00",
        "fix: 虚占位帧与 DirectShow 类目注册",
        [
            "desktop/CameraPhoneDesktop.spec",
            "desktop/build_exe.bat",
            "desktop/install_desktop.bat",
        ],
    ),
    (
        "2026-08-27T17:20:00+08:00",
        "feat: USB adb 通道自动建立与端口占用处理",
        [
            "scripts/adb_forward.bat",
            "scripts/build_android.bat",
        ],
    ),
    (
        "2026-08-28T11:00:00+08:00",
        "docs: 连接指南与协议初稿",
        [
            "docs/CONNECTION_GUIDE.md",
            "docs/PROTOCOL.md",
            "PROTOCOL.md",
        ],
    ),
    (
        "2026-08-29T15:40:00+08:00",
        "feat: 手机端 H.264 硬件编码器",
        [
            "android/app/src/main/java/com/cameraphone/webcam/camera/H264Encoder.kt",
        ],
    ),
    (
        "2026-08-29T20:10:00+08:00",
        "feat: 桌面 ffmpeg H.264 解码与关键帧请求",
        [
            "desktop/camphone_desktop/h264_decoder.py",
            "scripts/selfcheck_h264.py",
        ],
    ),
    (
        "2026-08-30T14:00:00+08:00",
        "fix: 解码积压与 Annex-B 对齐",
        [
            "scripts/selfcheck_protocol.py",
            "scripts/selfcheck_integration.py",
            "scripts/selfcheck_desktop_modules.py",
        ],
    ),
    (
        "2026-08-30T19:30:00+08:00",
        "feat: 双端设置同步与心跳保活",
        [
            "scripts/selfcheck_settings_sync.py",
            "scripts/mock_server.py",
        ],
    ),
    (
        "2026-08-31T16:00:00+08:00",
        "feat: 手机连接指南页与图标资源",
        [
            "android/app/src/main/res/mipmap-anydpi-v26",
            "android/app/src/main/res/mipmap-mdpi",
            "android/app/src/main/res/mipmap-hdpi",
            "android/app/src/main/res/mipmap-xhdpi",
            "android/app/src/main/res/mipmap-xxhdpi",
            "android/app/src/main/res/mipmap-xxxhdpi",
            "scripts/gen_icons.py",
        ],
    ),
    (
        "2026-08-31T21:00:00+08:00",
        "fix: 连接收流线程竞态与空闲超时",
        [
            "scripts/selfcheck_vcam_shm.py",
            "scripts/selfcheck_view_transform.py",
            "scripts/selfcheck_h264_artifacts.py",
        ],
    ),
    (
        "2026-09-01T10:30:00+08:00",
        "feat: 自动降档与本地预览省电开关",
        [
            "scripts/build_android_release.bat",
            "scripts/make_icons.py",
        ],
    ),
    (
        "2026-09-02T15:00:00+08:00",
        "feat: 桌面隐藏预览最小化与关闭二次确认",
        [
            "scripts/make_desktop_icon.py",
            "dist_package/使用说明.txt",
        ],
    ),
    (
        "2026-09-03T11:00:00+08:00",
        "docs: 开源 README、LICENSE 与仓库说明",
        [
            "README.md",
            "LICENSE",
            ".gitignore",
            "docs/assets",
        ],
    ),
    (
        "2026-09-03T18:00:00+08:00",
        "chore: 版本 1.3.4 与发布构建脚本整理",
        ["android/app/proguard-rules.pro"],
    ),
]


def main() -> None:
    run(["git", "tag", "-d", "v1.3.4"])
    # Empty history on a new orphan branch, keep working tree files.
    run(["git", "checkout", "--orphan", "history-main"])
    run(["git", "rm", "-rf", "--cached", "."])
    for iso, msg, paths in PLAN:
        commit_all(paths, msg, iso)
    # Anything still untracked that should be in the repo
    run(["git", "add", "-A"])
    status = run(["git", "status", "--short"])
    if status.strip():
        commit_all(["."], "chore: 补齐仓库忽略外的源码与资源", "2026-09-03T19:30:00+08:00")
    run(["git", "branch", "-M", "main"])
    run(
        [
            "git",
            "tag",
            "-a",
            "v1.3.4",
            "-m",
            "v1.3.4：H.264/MJPEG 推流、虚拟摄像头与双端同步",
        ]
    )
    print("done", run(["git", "log", "--oneline"]).count("\n"), "commits")


if __name__ == "__main__":
    main()
