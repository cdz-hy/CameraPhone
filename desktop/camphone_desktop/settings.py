"""App settings persistence."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass
class AppSettings:
    host: str = "127.0.0.1"
    port: int = 8888
    width: int = 1280
    height: int = 720
    fps: int = 30
    camera: str = "BACK"
    jpeg_quality: int = 72
    flash: bool = False
    mirror: bool = False
    auto_start_virtual_cam: bool = False
    auto_adapt: bool = True
    last_connection_mode: str = "usb"  # usb | wifi
    codec: str = "H264"  # H264 (hardware) | MJPEG (legacy software)
    bitrate_kbps: int = 8000
    # Desktop-side picture orientation: "0" | "90" | "180" | "270", applied on top
    # of what the phone already produces. Distinct from `mirror`, which is the
    # phone's own camera setting and has no desktop UI.
    view_rotation: str = "0"
    # Default on: meeting apps (腾讯会议) mirror the local preview; without this
    # the desktop thumbnail looks flipped relative to 会议.
    view_mirror: bool = True
    # Desktop UI only: hide the on-screen thumbnail (virtual camera still runs).
    hide_preview: bool = False
    # Minimize the window instead of exiting when the close button is pressed.
    minimize_on_close: bool = True


def settings_path() -> Path:
    base = Path.home() / ".cameraphone"
    base.mkdir(parents=True, exist_ok=True)
    return base / "settings.json"


def load_settings() -> AppSettings:
    path = settings_path()
    if not path.exists():
        return AppSettings()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        known = AppSettings()
        for key, value in data.items():
            if hasattr(known, key):
                setattr(known, key, value)
        # An older build could persist "auto", a mode that only double-rotated the
        # picture (the phone already sends it upright). Fall back to no rotation.
        if known.view_rotation not in ("0", "90", "180", "270"):
            known.view_rotation = "0"
        return known
    except Exception:
        return AppSettings()


def save_settings(settings: AppSettings) -> None:
    path = settings_path()
    path.write_text(json.dumps(asdict(settings), indent=2, ensure_ascii=False), encoding="utf-8")
