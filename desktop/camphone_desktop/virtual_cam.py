"""Virtual camera output via OBS Virtual Camera backend (pyvirtualcam)."""
from __future__ import annotations

import threading
from typing import Optional

from PIL import Image


class VirtualCamera:
    def __init__(self) -> None:
        self._cam = None
        self._np = None
        self._lock = threading.Lock()
        self._enabled = False
        self._size = (1280, 720)
        self._fps = 30
        self.last_error = ""
        self.backend_name = ""
        self.backend_hint = ""

    @property
    def enabled(self) -> bool:
        return self._enabled

    def start(self, width: int, height: int, fps: int) -> bool:
        with self._lock:
            self.stop_locked()
            try:
                import numpy as np
                import pyvirtualcam

                self._np = np
                self._cam = pyvirtualcam.Camera(
                    width=width,
                    height=height,
                    fps=fps,
                    fmt=pyvirtualcam.PixelFormat.BGR,
                )
                self._size = (width, height)
                self._fps = fps
                self._enabled = True
                self.backend_name = getattr(self._cam, "device", "OBS Virtual Camera")
                self.backend_hint = "使用系统中的 OBS Virtual Camera"
                self.last_error = ""
                return True
            except Exception as exc:  # noqa: BLE001
                self.last_error = str(exc)
                self.backend_hint = (
                    "未检测到 OBS Virtual Camera。请安装 OBS Studio，"
                    "打开 OBS 并点一次「启动虚拟摄像头」，然后重试。"
                )
                self._cam = None
                self._enabled = False
                return False

    def send(self, image_rgb: Image.Image) -> None:
        with self._lock:
            if not self._cam or not self._enabled or self._np is None:
                return
            tw, th = self._size
            if image_rgb.size != (tw, th):
                image_rgb = image_rgb.resize((tw, th), Image.Resampling.BILINEAR)
            # PIL RGB -> numpy BGR for pyvirtualcam
            arr = self._np.asarray(image_rgb, dtype=self._np.uint8)
            bgr = arr[:, :, ::-1].copy()
            try:
                self._cam.send(bgr)
                self._cam.sleep_until_next_frame()
            except Exception as exc:  # noqa: BLE001
                self.last_error = str(exc)

    def stop(self) -> None:
        with self._lock:
            self.stop_locked()

    def stop_locked(self) -> None:
        if self._cam is not None:
            try:
                self._cam.close()
            except Exception:
                pass
        self._cam = None
        self._enabled = False
