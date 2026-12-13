"""App settings persistence."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass
class AppSettings:
    host: str = "127.0.0.1"
    port: int = 8888
    width: int = 1920
    height: int = 1080
    fps: int = 60
    camera: str = "BACK"
    jpeg_quality: int = 75
    flash: bool = False
    mirror: bool = False
    auto_start_virtual_cam: bool = True
    auto_adapt: bool = True
    last_connection_mode: str = "usb"  # usb | wifi
    codec: str = "H264"  # H264 (hardware) | MJPEG (legacy software)
    bitrate_kbps: int = 16000
    # Desktop-side picture orientation: "0" | "90" | "180" | "270".
    view_rotation: str = "0"
    # Default on: align desktop/virtual camera preview with meeting apps.
    view_mirror: bool = True
    # Desktop UI only: hide the on-screen thumbnail (virtual camera still runs).
    hide_preview: bool = False
    # Legacy flag preserved for backward compatibility.
    minimize_on_close: bool = True
    # Window close behavior: "ask" | "minimize" | "quit"
    close_action: str = "ask"
    # Connect automatically on startup.
    auto_connect_on_launch: bool = False
    # Desktop preview refresh rate cap (Hz): 15 | 24 | 30 | 60
    preview_hz: int = 30
    # Material Design 3 appearance theme: "light" (default) | "dark"
    theme_mode: str = "light"
    # Optional Wi-Fi pairing PIN shown on phone screen (empty for USB loopback).
    wifi_pin: str = ""


def settings_path() -> Path:
    base = Path.home() / ".cameraphone"
    base.mkdir(parents=True, exist_ok=True)
    return base / "settings.json"


def _int_clamped(val, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(val)))
    except (TypeError, ValueError):
        return default


def load_settings() -> AppSettings:
    path = settings_path()
    if not path.exists():
        return AppSettings()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return AppSettings()
        known = AppSettings()
        for key, value in data.items():
            if hasattr(known, key):
                setattr(known, key, value)
        known.port = _int_clamped(known.port, 8888, 1024, 65535)
        known.width = _int_clamped(known.width, 1920, 160, 3840)
        known.height = _int_clamped(known.height, 1080, 120, 2160)
        known.fps = _int_clamped(known.fps, 60, 1, 60)
        known.jpeg_quality = _int_clamped(known.jpeg_quality, 75, 30, 95)
        known.bitrate_kbps = _int_clamped(known.bitrate_kbps, 16000, 300, 50000)
        if known.view_rotation not in ("0", "90", "180", "270"):
            known.view_rotation = "0"
        if known.theme_mode not in ("dark", "light"):
            known.theme_mode = "light"
        if known.close_action not in ("ask", "minimize", "quit"):
            known.close_action = "ask"
        if known.preview_hz not in (15, 24, 30, 60):
            known.preview_hz = 30
        if not isinstance(known.wifi_pin, str):
            known.wifi_pin = ""
        known.wifi_pin = "".join(ch for ch in known.wifi_pin if ch.isalnum())[:12]
        return known
    except Exception:
        return AppSettings()


def save_settings(settings: AppSettings) -> None:
    path = settings_path()
    path.write_text(json.dumps(asdict(settings), indent=2, ensure_ascii=False), encoding="utf-8")
