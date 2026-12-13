"""Settings propagation check.

The desktop UI owns resolution, frame rate, codec and quality. Mirror and torch
belong to the phone and have no desktop control at all. _collect() rebuilds
AppSettings from scratch, so anything it forgets is written back as a default --
which is how the phone's mirror kept switching itself off whenever any desktop
setting changed.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "desktop"))

from camphone_desktop import app as app_mod
from camphone_desktop.app import RESOLUTIONS, App
from camphone_desktop.settings import AppSettings


class InlineThread:
    """Starts its target immediately, so a push is deterministic under test."""

    def __init__(self, target=None, daemon=None, **_kw):
        self._target = target

    def start(self):
        self._target()


def fake_app(settings: AppSettings | None = None) -> App:
    """An App with just enough state for _collect() to run without Tk."""
    s = App.__new__(App)
    s.settings = settings if settings is not None else AppSettings()
    s._rotation = "0"
    s._mirror = False
    s._applying_remote_settings = False
    s._settings_push_job = None
    s.port_entry = SimpleNamespace(get=lambda: "8888")
    s.host_entry = SimpleNamespace(get=lambda: "127.0.0.1")
    s.mode_var = SimpleNamespace(get=lambda: "USB")
    s.mode_map = {"USB": "USB"}
    s.fps_var = SimpleNamespace(get=lambda: "30")
    s.camera_var = SimpleNamespace(get=lambda: "BACK")
    s.quality_slider = SimpleNamespace(get=lambda: 65)
    s.auto_vcam_var = SimpleNamespace(get=lambda: False)
    s.auto_adapt_var = SimpleNamespace(get=lambda: True)
    s.hide_preview_var = SimpleNamespace(get=lambda: False)
    s.res_var = SimpleNamespace(get=lambda: "均衡 720p")
    s.codec_var = SimpleNamespace(get=lambda: "硬件 H.264（推荐）")
    s.bitrate_var = SimpleNamespace(get=lambda: "6000")
    return s


def check_collect_keeps_phone_only_fields() -> None:
    """Mirror/torch have no widget; _collect() must carry them, not default them."""
    phone = AppSettings(mirror=True, flash=True)
    got = App._collect(fake_app(phone))
    assert got.mirror is True and got.flash is True, (
        f"_collect() reset phone-only settings: mirror={got.mirror} flash={got.flash}"
    )
    # The UI-owned fields must still come from the widgets.
    assert (got.width, got.height, got.fps) == (1280, 720, 30), (
        f"widget values lost: {got.width}x{got.height}@{got.fps}"
    )
    assert got.codec == "H264" and got.bitrate_kbps == 6000
    assert got.view_rotation == "0" and got.view_mirror is False
    print("  _collect() 保留手机侧 mirror/flash，UI 字段仍取自控件")


def check_res_label_describes_real_size() -> None:
    """The label must name a size we would actually ask for."""
    app = fake_app()
    for label, w, h in RESOLUTIONS:
        assert App._res_label_from(app, w, h) == label, f"{w}x{h} -> {label}"
    # A portrait stream reports the transpose of the request. Naming the right
    # mode matters: a hard-coded default here would be written into the settings
    # and then pushed back, silently changing the resolution.
    assert App._res_label_from(app, 720, 1280) == "均衡 720p"
    assert App._res_label_from(app, 1080, 1920) == "清晰 1080p"
    assert App._res_label_from(app, 480, 640) == "流畅 480p"
    print("  尺寸标签按真实宽高匹配（含竖屏转置），不再是写死的兜底值")


def check_push_targets_rotated_size() -> None:
    """A push must size the camera to what the publish path actually sends."""
    restarts: list[tuple[int, int, int]] = []
    sent: list[dict] = []
    saved: list[AppSettings] = []

    app = fake_app()
    app._rotation = "90"  # swaps the axes
    app.receiver = SimpleNamespace(
        connected=True,
        stream_width=1280,
        stream_height=720,
        send_settings=sent.append,
    )
    app._set_status = lambda text: None
    app._restart_vcam_async = lambda w, h, fps: restarts.append((w, h, fps))
    app.vcam = SimpleNamespace(enabled=True, size=(720, 1280))
    app._vcam_fps = 30

    def push() -> None:
        original_thread, original_save = app_mod.threading, app_mod.save_settings
        app_mod.threading = SimpleNamespace(Thread=InlineThread)
        app_mod.save_settings = saved.append
        try:
            App._push_settings_now(app)
        finally:
            app_mod.threading = original_thread
            app_mod.save_settings = original_save

    push()
    assert sent, "no settings were pushed to the phone"
    assert not restarts, f"a push restarted a camera that already matched: {restarts}"

    # Camera left at the pre-rotation size: the push has to correct it, otherwise
    # every frame gets squashed by vcam.send()'s BILINEAR resize.
    restarts.clear()
    app.vcam.size = (1280, 720)
    push()
    assert restarts == [(720, 1280, 30)], (
        f"expected a restart at the rotated size, got {restarts}"
    )

    # A frame-rate change is a real change and must restart.
    restarts.clear()
    app.vcam.size = (720, 1280)
    app.fps_var = SimpleNamespace(get=lambda: "15")
    push()
    assert restarts == [(720, 1280, 15)], f"fps change did not restart: {restarts}"
    print("  推送使用旋转后尺寸；尺寸/帧率未变时不重启虚拟摄像头")


def main() -> None:
    check_collect_keeps_phone_only_fields()
    check_res_label_describes_real_size()
    check_push_targets_rotated_size()
    print("\n✅ 设置同步与持久化验证通过")


if __name__ == "__main__":
    main()
