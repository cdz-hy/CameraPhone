"""CameraPhone Desktop - consumer-friendly UI (no manual ADB commands)."""
from __future__ import annotations

import os
import queue
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from typing import Optional

import customtkinter as ctk
from PIL import Image, ImageTk

from .native_vcam import NativeVirtualCamera, find_dll
from .receiver import StreamReceiver
from .settings import AppSettings, load_settings, save_settings
from . import usb_helper

RESOLUTIONS = [
    ("流畅 480p", 640, 480),
    ("均衡 720p", 1280, 720),
    ("清晰 1080p", 1920, 1080),
]
FPS_CHOICES = [15, 24, 30, 60]
# (label, protocol codec name)
CODEC_CHOICES = [
    ("硬件 H.264（推荐）", "H264"),
    ("软件 MJPEG（兼容）", "MJPEG"),
]
BITRATE_CHOICES = [2000, 4000, 6000, 8000, 12000, 16000, 20000, 30000]
# USB (adb forward) can sustain far more than Wi-Fi; floor H.264 so USB stays
# sharp and low-latency even if the stored setting is a conservative Wi-Fi value.
USB_H264_BITRATE_FLOOR_KBPS = 12000
WIFI_H264_BITRATE_FLOOR_KBPS = 6000
# Seconds without a new frame before the virtual camera re-pushes the last one
# to keep the DirectShow filter's sequence counter moving.
STALL_KEEPALIVE_S = 0.5
# The on-screen thumbnail runs below the stream rate on purpose: at 1080p the
# resize plus PhotoImage build costs more than the decode itself, and the
# virtual camera -- which is what OBS and 会议软件 actually show -- is fed
# separately at full rate. 24Hz is close enough to 30fps to read as smooth while
# leaving the Tk thread ~60% of its time for input and redraws.
PREVIEW_HZ = 24
# Clockwise rotation applied by the desktop. There is deliberately no "follow the
# phone" mode: the phone already emits an upright picture on both paths (CameraX
# target rotation for H.264, rotateNv21InPlace for MJPEG), so tracking its
# reported rotation would rotate the image a second time.
ROTATION_CHOICES = ["0", "90", "180", "270"]

# Align with Android CameraPhone Material teal, high-contrast readable text.
C = {
    "bg": ("#EEF7F2", "#121A17"),
    "panel": ("#DDEBE4", "#1A2421"),
    "card": ("#FFFFFF", "#24302C"),
    "preview": ("#C5D6CE", "#1E2A26"),
    "primary": ("#005248", "#7CDBC8"),
    "on_primary": ("#FFFFFF", "#04241E"),
    "primary_soft": ("#9EEADB", "#1A4A40"),
    "on_primary_soft": ("#001A12", "#E8FFF8"),
    "text": ("#0A1210", "#F2F8F5"),
    "muted": ("#1F2C27", "#D2E0DA"),
    "outline": ("#8FA89F", "#3A4C46"),
    "danger": ("#B3261E", "#FFB4AB"),
    "field": ("#F4FAF7", "#1A2421"),
}


def _apply_ctk_theme() -> None:
    """Force CTk widget defaults so unlabeled text stays high-contrast."""
    ctk.set_appearance_mode("light")
    try:
        theme = ctk.ThemeManager.theme
        theme["CTkLabel"]["text_color"] = [C["text"][0], C["text"][1]]
        theme["CTkButton"]["text_color"] = [C["on_primary"][0], C["on_primary"][1]]
        theme["CTkEntry"]["text_color"] = [C["text"][0], C["text"][1]]
        theme["CTkEntry"]["fg_color"] = [C["field"][0], C["field"][1]]
        theme["CTkOptionMenu"]["text_color"] = [C["text"][0], C["text"][1]]
        theme["CTkOptionMenu"]["fg_color"] = [C["field"][0], C["field"][1]]
        theme["CTkCheckBox"]["text_color"] = [C["text"][0], C["text"][1]]
        theme["CTkSwitch"]["text_color"] = [C["text"][0], C["text"][1]]
        theme["CTkSegmentedButton"]["text_color"] = [C["text"][0], C["text"][1]]
        theme["CTkSegmentedButton"]["selected_color"] = [C["primary_soft"][0], C["primary_soft"][1]]
        theme["CTkSegmentedButton"]["unselected_color"] = [C["preview"][0], C["preview"][1]]
        theme["CTkScrollableFrame"]["label_text_color"] = [C["text"][0], C["text"][1]]
        if "CTkTextbox" in theme:
            theme["CTkTextbox"]["text_color"] = [C["text"][0], C["text"][1]]
    except Exception:
        pass


def resource_path(*parts: str) -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        base = Path(sys._MEIPASS)  # type: ignore[attr-defined]
    else:
        base = Path(__file__).resolve().parents[1]
    return base.joinpath(*parts)


class App(ctk.CTk):
    def __init__(self) -> None:
        _apply_ctk_theme()

        super().__init__()
        self.title("CameraPhone")
        self.geometry("1180x760")
        self.minsize(1040, 680)
        self.configure(fg_color=C["bg"])
        self._apply_window_icon()

        self.settings = load_settings()
        self.receiver = StreamReceiver()
        self.vcam = NativeVirtualCamera()
        self.ui_queue: "queue.Queue[tuple]" = queue.Queue(maxsize=256)
        self.preview_photo: Optional[ImageTk.PhotoImage] = None
        self.preview_running = True
        self._busy = False
        self._last_device = ""
        self._applying_remote_settings = False
        self._settings_push_job: Optional[str] = None
        self._last_frame: Optional[Image.Image] = None
        self._last_frame_ts: float = 0.0
        self._vcam_resyncing = False
        self._vcam_resync_tried: Optional[tuple[int, int]] = None

        # Display transform. Plain attributes rather than the Tk variables: the
        # decoder thread reads them to publish to the virtual camera, and reading
        # a Tk variable off the main thread is not safe.
        self._rotation: str = getattr(self.settings, "view_rotation", "0")
        self._mirror: bool = bool(getattr(self.settings, "view_mirror", False))
        # Frame rate the virtual camera was last started with, so a settings push
        # only restarts it when something it actually cares about changed.
        self._vcam_fps: Optional[int] = None
        # Newest frame awaiting an on-screen build; the thumbnail runs slower than
        # the stream so most frames are never converted at all.
        self._pending_preview = None
        self._last_preview_build = 0.0

        # Newest decoded frame awaiting the virtual camera. The decoder's reader
        # thread hands frames over here instead of publishing inline: stalling it
        # stops ffmpeg's stdout draining, which backs the access-unit queue up
        # into a full resync ("H.264 解码落后于网络") and a visible freeze. A live
        # source has no reference frames to protect, so skipping ahead to the
        # newest frame -- rather than queueing -- is both correct and what bounds
        # latency.
        self._latest_raw: Optional[tuple[bytes, int, int]] = None
        self._published_raw: Optional[tuple[bytes, int, int]] = None
        self._raw_ready = threading.Event()

        self.receiver.on_status = lambda msg: self._ui_put(("status", msg))
        self.receiver.on_connected = lambda info: self._ui_put(("connected", info))
        self.receiver.on_disconnected = lambda: self._ui_put(("disconnected", None))
        self.receiver.on_frame = self._on_frame
        self.receiver.on_raw_frame = self._on_raw_frame
        self.receiver.on_settings = lambda data: self._ui_put(("remote_settings", data))

        self._build_ui()
        self._apply_settings()
        self._pump_ui()
        threading.Thread(target=self._publish_loop, daemon=True, name="vcamPublish").start()
        self.after(33, self._pump_preview)
        self.after(200, self._pump_vcam_keepalive)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        # First-run: register virtual camera silently
        self.after(400, self._bootstrap_vcam)

    def _apply_window_icon(self) -> None:
        for cand in (
            Path(__file__).resolve().parent / "camera.ico",
            Path(__file__).resolve().parents[1] / "camera.ico",
            Path(getattr(sys, "_MEIPASS", "")) / "camera.ico" if getattr(sys, "frozen", False) else None,
            Path(sys.executable).parent / "camera.ico" if getattr(sys, "frozen", False) else None,
        ):
            if cand and cand.exists():
                try:
                    self.iconbitmap(str(cand))
                    return
                except Exception:
                    pass

    def _bootstrap_vcam(self) -> None:
        def worker():
            ok, msg = self.vcam.ensure_registered()
            self._ui_put(("vcam_ready" if ok else "vcam_fail", msg))

        threading.Thread(target=worker, daemon=True).start()

    def _ui_put(self, item: tuple) -> None:
        """Drop-oldest UI enqueue so a status flood cannot grow RAM forever."""
        try:
            self.ui_queue.put_nowait(item)
            return
        except queue.Full:
            pass
        try:
            self.ui_queue.get_nowait()
        except queue.Empty:
            pass
        try:
            self.ui_queue.put_nowait(item)
        except queue.Full:
            pass

    # ------------------------------------------------------------------ UI
    def _card(self, parent, **kwargs) -> ctk.CTkFrame:
        return ctk.CTkFrame(
            parent,
            fg_color=C["card"],
            corner_radius=16,
            border_width=1,
            border_color=C["outline"],
            **kwargs,
        )

    def _section_title(self, parent, text: str) -> None:
        ctk.CTkLabel(
            parent,
            text=text,
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=C["primary"],
            anchor="w",
        ).pack(fill="x", padx=16, pady=(14, 6))

    def _label(self, parent, text: str, muted: bool = False, **kwargs) -> ctk.CTkLabel:
        return ctk.CTkLabel(
            parent,
            text=text,
            text_color=C["muted"] if muted else C["text"],
            **kwargs,
        )

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=0)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        side = ctk.CTkFrame(self, width=380, corner_radius=0, fg_color=C["panel"])
        side.grid(row=0, column=0, sticky="nsew")
        side.grid_propagate(False)
        side.grid_columnconfigure(0, weight=1)

        # Header
        header = ctk.CTkFrame(side, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=20, pady=(20, 8))
        ctk.CTkLabel(
            header,
            text="CameraPhone",
            font=ctk.CTkFont(size=22, weight="bold"),
            text_color=C["text"],
        ).pack(anchor="w")
        ctk.CTkLabel(
            header,
            text="把手机摄像头变成电脑摄像头",
            font=ctk.CTkFont(size=12),
            text_color=C["muted"],
        ).pack(anchor="w", pady=(2, 0))

        # Scrollable control column
        controls = ctk.CTkScrollableFrame(
            side, fg_color="transparent", corner_radius=0
        )
        controls.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 4))
        side.grid_rowconfigure(1, weight=1)
        side.grid_columnconfigure(0, weight=1)

        # --- Connection card ---
        conn = self._card(controls)
        conn.pack(fill="x", pady=(4, 10))
        self._section_title(conn, "连接")
        body = ctk.CTkFrame(conn, fg_color="transparent")
        body.pack(fill="x", padx=16, pady=(0, 14))

        # CTk 6.x has no unselected_text_color: one text_color for both states.
        # Use a light selected pill + dark ink so both segments stay readable.
        self.mode_map = {"USB 数据线": "USB", "无线 Wi-Fi": "无线"}
        saved_mode = self.settings.last_connection_mode
        self.mode_var = tk.StringVar(
            value="无线 Wi-Fi" if saved_mode == "wifi" else "USB 数据线"
        )
        ctk.CTkSegmentedButton(
            body,
            values=["USB 数据线", "无线 Wi-Fi"],
            variable=self.mode_var,
            command=self._on_mode_change,
            selected_color=C["primary_soft"],
            selected_hover_color=C["primary_soft"],
            unselected_color=C["preview"],
            unselected_hover_color=C["panel"],
            text_color=C["text"],
        ).pack(fill="x")

        self.hint_label = ctk.CTkLabel(
            body,
            text="",
            wraplength=320,
            justify="left",
            anchor="w",
            text_color=C["text"],
            font=ctk.CTkFont(size=12),
        )
        self.hint_label.pack(fill="x", pady=(10, 6))

        self.ip_frame = ctk.CTkFrame(body, fg_color="transparent")
        self.ip_frame.pack(fill="x", pady=(0, 2))
        ctk.CTkLabel(self.ip_frame, text="手机 IP", text_color=C["text"], anchor="w").pack(fill="x")
        self.host_entry = ctk.CTkEntry(
            self.ip_frame, placeholder_text="例如 192.168.1.23", height=36,
            fg_color=C["field"], border_color=C["outline"], text_color=C["text"],
            placeholder_text_color=C["muted"],
        )
        self.host_entry.pack(fill="x", pady=4)
        ctk.CTkLabel(self.ip_frame, text="端口", text_color=C["text"], anchor="w").pack(fill="x")
        self.port_entry = ctk.CTkEntry(
            self.ip_frame, placeholder_text="8888", height=36,
            fg_color=C["field"], border_color=C["outline"], text_color=C["text"],
            placeholder_text_color=C["muted"],
        )
        self.port_entry.pack(fill="x", pady=(0, 4))

        # --- Quality card ---
        quality = self._card(controls)
        quality.pack(fill="x", pady=(0, 10))
        self._section_title(quality, "画质")
        qbody = ctk.CTkFrame(quality, fg_color="transparent")
        qbody.pack(fill="x", padx=16, pady=(0, 14))

        self.res_labels = [r[0] for r in RESOLUTIONS]
        self.res_var = tk.StringVar(
            value=self._res_label_from(self.settings.width, self.settings.height)
        )
        ctk.CTkOptionMenu(
            qbody,
            values=self.res_labels,
            variable=self.res_var,
            height=36,
            fg_color=C["field"],
            button_color=C["primary"],
            button_hover_color=C["primary"],
            dropdown_fg_color=C["card"],
            text_color=C["text"],
            dropdown_text_color=C["text"],
        ).pack(fill="x", pady=(0, 8))

        row = ctk.CTkFrame(qbody, fg_color="transparent")
        row.pack(fill="x", pady=(0, 8))
        row.grid_columnconfigure(0, weight=1)
        row.grid_columnconfigure(1, weight=1)
        self.fps_var = tk.StringVar(value=str(self.settings.fps))
        ctk.CTkOptionMenu(
            row, values=[str(x) for x in FPS_CHOICES], variable=self.fps_var, height=36,
            fg_color=C["field"], button_color=C["primary"],
            text_color=C["text"], dropdown_fg_color=C["card"], dropdown_text_color=C["text"],
        ).grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.camera_var = tk.StringVar(value=self.settings.camera)
        ctk.CTkOptionMenu(
            row,
            values=["BACK", "FRONT"],
            variable=self.camera_var,
            height=36,
            fg_color=C["field"],
            button_color=C["primary"],
            text_color=C["text"],
            dropdown_fg_color=C["card"],
            dropdown_text_color=C["text"],
            command=lambda _v: self._push_settings_soon(),
        ).grid(row=0, column=1, sticky="ew", padx=(6, 0))

        codec_row = ctk.CTkFrame(qbody, fg_color="transparent")
        codec_row.pack(fill="x", pady=(0, 8))
        codec_row.grid_columnconfigure(0, weight=3)
        codec_row.grid_columnconfigure(1, weight=2)
        self.codec_labels = [c[0] for c in CODEC_CHOICES]
        self.codec_var = tk.StringVar(value=self._codec_label_from(self.settings.codec))
        ctk.CTkOptionMenu(
            codec_row, values=self.codec_labels, variable=self.codec_var, height=36,
            fg_color=C["field"], button_color=C["primary"],
            text_color=C["text"], dropdown_fg_color=C["card"], dropdown_text_color=C["text"],
        ).grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.bitrate_var = tk.StringVar(value=str(self.settings.bitrate_kbps))
        ctk.CTkOptionMenu(
            codec_row, values=[str(x) for x in BITRATE_CHOICES], variable=self.bitrate_var, height=36,
            fg_color=C["field"], button_color=C["primary"],
            text_color=C["text"], dropdown_fg_color=C["card"], dropdown_text_color=C["text"],
        ).grid(row=0, column=1, sticky="ew", padx=(6, 0))

        self.res_var.trace_add("write", lambda *_: self._push_settings_soon())
        self.fps_var.trace_add("write", lambda *_: self._push_settings_soon())
        self.codec_var.trace_add("write", lambda *_: self._push_settings_soon())
        self.bitrate_var.trace_add("write", lambda *_: self._push_settings_soon())

        self.quality_slider = ctk.CTkSlider(
            qbody,
            from_=40,
            to=95,
            number_of_steps=55,
            button_color=C["primary"],
            button_hover_color=C["primary"],
            progress_color=C["primary"],
            command=self._on_quality_changed,
        )
        self.quality_slider.set(self.settings.jpeg_quality)
        self.quality_slider.pack(fill="x", pady=(4, 4))
        self.quality_label = ctk.CTkLabel(
            qbody, text="", text_color=C["muted"], font=ctk.CTkFont(size=12), anchor="w"
        )
        self.quality_label.pack(fill="x")

        self.auto_vcam_var = tk.BooleanVar(value=True)
        ctk.CTkCheckBox(
            qbody,
            text="连接后自动启用虚拟摄像头",
            variable=self.auto_vcam_var,
            fg_color=C["primary"],
            hover_color=C["primary"],
            text_color=C["text"],
        ).pack(anchor="w", pady=(10, 4))

        self.auto_adapt_var = tk.BooleanVar(value=bool(getattr(self.settings, "auto_adapt", True)))
        ctk.CTkCheckBox(
            qbody,
            text="自动降档（帧率不足时降画质/分辨率）",
            variable=self.auto_adapt_var,
            fg_color=C["primary"],
            hover_color=C["primary"],
            text_color=C["text"],
            command=self._push_settings_soon,
        ).pack(anchor="w", pady=(0, 0))

        # --- Actions card ---
        actions = self._card(controls)
        actions.pack(fill="x", pady=(0, 10))
        self._section_title(actions, "操作")
        abody = ctk.CTkFrame(actions, fg_color="transparent")
        abody.pack(fill="x", padx=16, pady=(0, 14))

        self.connect_btn = ctk.CTkButton(
            abody,
            text="一键连接",
            height=48,
            font=ctk.CTkFont(size=15, weight="bold"),
            corner_radius=14,
            fg_color=C["primary"],
            hover_color=C["primary_soft"],
            text_color=C["on_primary"],
            command=self._on_primary_click,
        )
        self.connect_btn.pack(fill="x", pady=(0, 8))

        btn_row = ctk.CTkFrame(abody, fg_color="transparent")
        btn_row.pack(fill="x")
        self.vcam_btn = ctk.CTkButton(
            btn_row,
            text="启用虚拟摄像头",
            height=36,
            corner_radius=12,
            fg_color=C["primary_soft"],
            hover_color=C["primary"],
            text_color=C["on_primary_soft"],
            command=self._on_toggle_vcam,
        )
        self.vcam_btn.pack(side="left", expand=True, fill="x", padx=(0, 6))
        ctk.CTkButton(
            btn_row,
            text="指南",
            height=36,
            width=72,
            corner_radius=12,
            fg_color="transparent",
            border_width=1,
            border_color=C["outline"],
            text_color=C["text"],
            hover_color=C["preview"],
            command=self._open_guide,
        ).pack(side="left")

        view_row = ctk.CTkFrame(abody, fg_color="transparent")
        view_row.pack(fill="x", pady=(8, 0))
        self.hide_preview_var = tk.BooleanVar(
            value=bool(getattr(self.settings, "hide_preview", False))
        )
        ctk.CTkCheckBox(
            view_row,
            text="隐藏预览（虚拟摄像头仍工作）",
            variable=self.hide_preview_var,
            fg_color=C["primary"],
            hover_color=C["primary"],
            text_color=C["text"],
            command=self._on_hide_preview_toggled,
        ).pack(side="left")
        ctk.CTkButton(
            view_row,
            text="最小化",
            height=32,
            width=80,
            corner_radius=10,
            fg_color="transparent",
            border_width=1,
            border_color=C["outline"],
            text_color=C["text"],
            hover_color=C["preview"],
            command=self._minimize_window,
        ).pack(side="right")

        # --- Picture orientation card ---
        orient = self._card(controls)
        orient.pack(fill="x", pady=(0, 10))
        self._section_title(orient, "画面方向")
        obody = ctk.CTkFrame(orient, fg_color="transparent")
        obody.pack(fill="x", padx=16, pady=(0, 14))

        orow = ctk.CTkFrame(obody, fg_color="transparent")
        orow.pack(fill="x")
        ctk.CTkLabel(
            orow, text="旋转", width=40, anchor="w",
            font=ctk.CTkFont(size=12), text_color=C["text"],
        ).pack(side="left")
        self.rotation_seg = ctk.CTkSegmentedButton(
            orow,
            values=ROTATION_CHOICES,
            font=ctk.CTkFont(size=12),
            command=self._on_rotation_changed,
            selected_color=C["primary_soft"],
            selected_hover_color=C["primary_soft"],
            unselected_color=C["preview"],
            unselected_hover_color=C["panel"],
            text_color=C["text"],
        )
        self.rotation_seg.set(self._rotation)
        self.rotation_seg.pack(side="left", fill="x", expand=True, padx=(6, 0))

        self.view_mirror_var = tk.BooleanVar(value=self._mirror)
        ctk.CTkCheckBox(
            obody,
            text="水平镜像（对齐会议本地预览）",
            variable=self.view_mirror_var,
            fg_color=C["primary"],
            hover_color=C["primary"],
            text_color=C["text"],
            command=self._on_mirror_toggled,
        ).pack(anchor="w", pady=(10, 2))
        ctk.CTkLabel(
            obody,
            text="仅影响电脑端画面与虚拟摄像头输出；\n手机端已自动转正，此处用于手动摆正画面。",
            justify="left", anchor="w",
            font=ctk.CTkFont(size=11), text_color=C["text"],
        ).pack(fill="x")

        # --- Steps card ---
        steps = self._card(controls)
        steps.pack(fill="x", pady=(0, 10))
        self._section_title(steps, "三步开始")
        ctk.CTkLabel(
            steps,
            text=(
                "1. 手机打开 CameraPhone → 启动服务\n"
                "2. 选择 USB 或无线，点「一键连接」\n"
                "3. 在腾讯会议 / OBS 中选择\n"
                "   CameraPhone Virtual Camera"
            ),
            justify="left",
            anchor="w",
            font=ctk.CTkFont(size=12),
            text_color=C["muted"],
            wraplength=320,
        ).pack(fill="x", padx=16, pady=(0, 14))

        # Status footer
        status_wrap = ctk.CTkFrame(side, fg_color=C["panel"])
        status_wrap.grid(row=2, column=0, sticky="ew", padx=16, pady=(4, 14))
        self.status_pill = ctk.CTkFrame(
            status_wrap, fg_color=C["primary_soft"], corner_radius=12,
            border_width=1, border_color=C["outline"],
        )
        self.status_pill.pack(fill="x")
        self.status_label = ctk.CTkLabel(
            self.status_pill,
            text="就绪",
            wraplength=330,
            justify="left",
            anchor="w",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=C["on_primary_soft"],
        )
        self.status_label.pack(fill="x", padx=12, pady=10)

        # --- Preview pane ---
        right = ctk.CTkFrame(self, fg_color=C["bg"], corner_radius=0)
        right.grid(row=0, column=1, sticky="nsew")
        right.grid_rowconfigure(0, weight=1)
        right.grid_columnconfigure(0, weight=1)
        self._preview_pane = right

        preview_card = ctk.CTkFrame(
            right, fg_color=C["preview"], corner_radius=20, border_width=1,
            border_color=C["outline"],
        )
        preview_card.grid(row=0, column=0, sticky="nsew", padx=18, pady=(18, 8))
        preview_card.grid_rowconfigure(0, weight=1)
        preview_card.grid_columnconfigure(0, weight=1)

        # Overlay chips like phone status
        overlay = ctk.CTkFrame(preview_card, fg_color="transparent")
        overlay.grid(row=0, column=0, sticky="new", padx=12, pady=12)
        self.live_pill = ctk.CTkLabel(
            overlay,
            text="  待机  ",
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color=C["primary"],
            text_color=C["on_primary"],
            corner_radius=10,
        )
        self.live_pill.pack(anchor="w")

        self.preview_label = ctk.CTkLabel(
            preview_card,
            text="连接手机后，画面将显示在这里",
            font=ctk.CTkFont(size=14),
            text_color=C["muted"],
        )
        self.preview_label.grid(row=0, column=0, sticky="nsew")

        bottom = ctk.CTkFrame(right, fg_color="transparent")
        bottom.grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 16))
        self.fps_label = ctk.CTkLabel(
            bottom, text="帧率  --", font=ctk.CTkFont(size=13, weight="bold"),
            text_color=C["text"],
        )
        self.fps_label.pack(side="left")
        self.device_label = ctk.CTkLabel(
            bottom, text="", font=ctk.CTkFont(size=12), text_color=C["muted"]
        )
        self.device_label.pack(side="right")

        self._update_mode_ui()
        if getattr(self.settings, "hide_preview", False):
            self._set_preview_visible(False)

    def _minimize_window(self) -> None:
        self.iconify()

    def _on_hide_preview_toggled(self) -> None:
        hide = bool(self.hide_preview_var.get())
        self.settings.hide_preview = hide
        try:
            save_settings(self.settings)
        except Exception:
            pass
        self._set_preview_visible(not hide)

    def _set_preview_visible(self, visible: bool) -> None:
        pane = getattr(self, "_preview_pane", None)
        if pane is None:
            return
        if visible:
            pane.grid(row=0, column=1, sticky="nsew")
        else:
            pane.grid_remove()
        self.hide_preview_var.set(not visible)

    def _res_label_from(self, w: int, h: int) -> str:
        """Nearest listed resolution; the phone reports sizes we cannot name."""
        for label, rw, rh in RESOLUTIONS:
            if rw == w and rh == h:
                return label
        # A portrait stream reports the transpose of what was asked for, so match
        # on aspect first, then area. Returning a hard-coded default instead would
        # have made the next settings push overwrite the real resolution.
        target_ar = (w / h) if h else 0.0
        return min(
            RESOLUTIONS,
            key=lambda r: (
                abs(r[1] / r[2] - target_ar) > 0.02,
                abs(r[1] * r[2] - w * h),
            ),
        )[0]

    def _selected_res(self) -> tuple[int, int]:
        label = self.res_var.get()
        for name, w, h in RESOLUTIONS:
            if name == label:
                return w, h
        return 1280, 720

    def _stream_res(self) -> tuple[int, int]:
        """Resolution the phone actually streams at, so the virtual camera never rescales."""
        w = getattr(self.receiver, "stream_width", 0)
        h = getattr(self.receiver, "stream_height", 0)
        if w and h:
            return int(w), int(h)
        return self._selected_res()

    def _codec_label_from(self, codec: str) -> str:
        target = (codec or "H264").upper()
        for label, name in CODEC_CHOICES:
            if name == target:
                return label
        return CODEC_CHOICES[0][0]

    def _selected_codec(self) -> str:
        label = self.codec_var.get()
        for name, codec in CODEC_CHOICES:
            if name == label:
                return codec
        return "H264"

    def _selected_bitrate(self) -> int:
        try:
            return int(float(self.bitrate_var.get()))
        except (ValueError, AttributeError):
            return 6000

    def _on_quality(self, value) -> None:
        w, h = self._selected_res()
        try:
            fps = int(float(self.fps_var.get()))
        except ValueError:
            fps = 30
        est = int((w * h * fps * (0.04 + (float(value) / 100.0) * 0.20)) / 1000)
        self.quality_label.configure(text=f"画质 {int(value)}　约 {est} kbps")

    def _on_quality_changed(self, value) -> None:
        self._on_quality(value)
        self._push_settings_soon()

    def _push_settings_soon(self, delay_ms: int = 250) -> None:
        if self._applying_remote_settings:
            return
        if self._settings_push_job is not None:
            try:
                self.after_cancel(self._settings_push_job)
            except Exception:
                pass
        self._settings_push_job = self.after(delay_ms, self._push_settings_now)

    def _push_settings_now(self) -> None:
        self._settings_push_job = None
        if self._applying_remote_settings or not self.receiver.connected:
            return
        settings = self._collect()
        self.settings = settings
        save_settings(settings)
        self.receiver.send_settings(
            {
                "width": settings.width,
                "height": settings.height,
                "fps": settings.fps,
                "camera": settings.camera,
                "jpeg_quality": settings.jpeg_quality,
                "mirror": settings.mirror,
                "flash": settings.flash,
                "auto_adapt": settings.auto_adapt,
                "codec": settings.codec,
                "bitrate_kbps": settings.bitrate_kbps,
            }
        )
        self._set_status(
            f"已同步到手机 {settings.width}x{settings.height}@{settings.fps} "
            f"{settings.codec} {settings.bitrate_kbps}kbps"
        )
        if self.vcam.enabled:
            # The post-rotation size is the one the publish path actually sends.
            # Starting the camera at the raw stream size meant a 90/270 rotation
            # squashed every frame with BILINEAR until a resync caught up -- and
            # touching any setting, even the bitrate, was enough to trigger it.
            target = self._vcam_target_size()
            if target != self.vcam.size or settings.fps != self._vcam_fps:
                threading.Thread(
                    target=lambda: self._restart_vcam_async(*target, settings.fps),
                    daemon=True,
                ).start()

    def _apply_remote_settings(self, data: dict) -> None:
        """Apply settings pushed from the phone without echoing back."""
        self._applying_remote_settings = True
        try:
            w = int(data.get("width", 1280))
            h = int(data.get("height", 720))
            fps = int(data.get("fps", 30))
            camera = str(data.get("camera", "BACK")).upper()
            quality = int(data.get("jpeg_quality", 80))
            quality = max(30, min(95, quality))
            self.res_var.set(self._res_label_from(w, h))
            self.fps_var.set(str(fps))
            if camera in ("BACK", "FRONT"):
                self.camera_var.set(camera)
            self.quality_slider.set(quality)
            self._on_quality(quality)
            if "auto_adapt" in data:
                self.auto_adapt_var.set(bool(data.get("auto_adapt", True)))
            if "codec" in data:
                self.codec_var.set(self._codec_label_from(str(data.get("codec"))))
            if "bitrate_kbps" in data:
                self.bitrate_var.set(str(int(data.get("bitrate_kbps", 6000))))
            # Nothing in the desktop UI owns these two, so the phone's report is
            # the only source of truth. Recorded on the old settings before
            # _collect() rebuilds them, which would otherwise reset both to False
            # and push that back to the phone.
            if "mirror" in data:
                self.settings.mirror = bool(data.get("mirror", False))
            if "flash" in data:
                self.settings.flash = bool(data.get("flash", False))
            self.settings = self._collect()
            save_settings(self.settings)
            self._set_status(
                f"已同步手机设置 {w}x{h}@{fps} Q{quality}"
            )
        except Exception:
            pass
        finally:
            self._applying_remote_settings = False

    def _on_mode_change(self, _value=None) -> None:
        self._update_mode_ui()

    def _update_mode_ui(self) -> None:
        raw = self.mode_var.get()
        mode = self.mode_map.get(raw, raw)
        if mode == "USB":
            self.ip_frame.pack_forget()
            self.hint_label.configure(
                text="1. 用数据线连接手机并允许「USB 调试」\n2. 手机打开 CameraPhone → 启动服务\n3. 点下方「一键连接」，电脑会自动完成其余步骤"
            )
            self.connect_btn.configure(text="一键连接（USB）")
        else:
            self.ip_frame.pack(fill="x", pady=(0, 2))
            self.hint_label.configure(
                text="1. 手机与电脑连同一 Wi-Fi\n2. 手机打开 CameraPhone → 启动服务\n3. 填写手机首页显示的 IP，点「一键连接」"
            )
            self.connect_btn.configure(text="一键连接（无线）")

    def _apply_settings(self) -> None:
        self.host_entry.delete(0, "end")
        self.host_entry.insert(0, self.settings.host if self.settings.host != "127.0.0.1" else "")
        self.port_entry.delete(0, "end")
        self.port_entry.insert(0, str(self.settings.port))
        self.quality_slider.set(self.settings.jpeg_quality)
        self._on_quality(self.settings.jpeg_quality)

    def _collect(self) -> AppSettings:
        w, h = self._selected_res()
        try:
            port = int(self.port_entry.get().strip() or "8888")
        except ValueError:
            port = 8888
        host = self.host_entry.get().strip() or "127.0.0.1"
        raw = self.mode_map.get(self.mode_var.get(), "USB")
        return AppSettings(
            host=host,
            port=port,
            width=w,
            height=h,
            fps=int(self.fps_var.get()),
            camera=self.camera_var.get(),
            jpeg_quality=int(self.quality_slider.get()),
            last_connection_mode="usb" if raw == "USB" else "wifi",
            auto_start_virtual_cam=bool(self.auto_vcam_var.get()),
            auto_adapt=bool(self.auto_adapt_var.get()),
            codec=self._selected_codec(),
            bitrate_kbps=self._selected_bitrate(),
            view_rotation=self._rotation,
            view_mirror=bool(self._mirror),
            hide_preview=bool(self.hide_preview_var.get()),
            minimize_on_close=bool(getattr(self.settings, "minimize_on_close", True)),
            mirror=bool(getattr(self.settings, "mirror", False)),
            flash=bool(getattr(self.settings, "flash", False)),
        )

    # ------------------------------------------------------------------ Flow
    def _set_status(self, text: str) -> None:
        self.status_label.configure(text=text)
        if hasattr(self, "status_pill"):
            connected = bool(getattr(self.receiver, "connected", False))
            if connected:
                self.status_pill.configure(fg_color=C["primary_soft"], border_color=C["primary"])
                self.status_label.configure(text_color=C["on_primary_soft"])
            else:
                self.status_pill.configure(fg_color=C["card"], border_color=C["outline"])
                self.status_label.configure(text_color=C["text"])

    def _set_busy(self, busy: bool, btn_text: Optional[str] = None) -> None:
        self._busy = busy
        self.connect_btn.configure(state="disabled" if busy else "normal")
        if btn_text:
            self.connect_btn.configure(text=btn_text)

    def _on_primary_click(self) -> None:
        if self.receiver.connected:
            self._disconnect()
            return
        if self._busy:
            return
        settings = self._collect()
        self.settings = settings
        save_settings(settings)
        raw = self.mode_map.get(self.mode_var.get(), "USB")
        self._set_busy(True, "正在连接…")
        if raw == "USB":
            self._start_connect_worker(self._connect_usb_worker, settings)
        else:
            self._start_connect_worker(self._connect_wifi_worker, settings)

    def _start_connect_worker(self, worker, settings: AppSettings) -> None:
        """Run a connect worker in a thread, never leaving the button stuck on busy."""

        def runner() -> None:
            try:
                worker(settings)
            except Exception as exc:  # noqa: BLE001
                self._ui_put(("connect_fail", f"连接过程出错：{exc}"))

        threading.Thread(target=runner, daemon=True).start()

    def _connect_usb_worker(self, settings: AppSettings) -> None:
        self._ui_put(("status", "正在查找手机…"))
        adb = usb_helper.find_adb()
        if not adb:
            self._ui_put(("connect_fail", "未检测到 USB 调试工具。\n请安装 Android 手机助手/开发者驱动，或改用「无线 Wi-Fi」连接。"))
            return
        self._ui_put(("status", "正在启动调试服务…"))
        ok, detail = usb_helper.ensure_adb_server()
        if not ok:
            if detail == "no_adb":
                self._ui_put(("connect_fail", "未找到 adb。"))
            elif isinstance(detail, str) and ("没有发现" in detail or "未授权" in detail or "offline" in detail or "异常" in detail):
                self._ui_put(("connect_fail", detail))
            else:
                self._ui_put(("connect_fail", f"无法访问手机调试服务：{detail}\n请重新插拔数据线后重试。"))
            return
        self._last_device = detail
        self._ui_put(("status", f"已发现手机（{detail[:12]}），正在建立 USB 通道…"))
        ok, msg, host_port = usb_helper.forward_port(settings.port, device_port=settings.port)
        if not ok:
            self._ui_put((
                "connect_fail",
                f"建立 USB 通道失败。\n{msg}",
            ))
            return
        # adb forward makes the PC listen on host_port and relay to the phone's
        # settings.port, so the client dials 127.0.0.1:host_port.
        connect_settings = settings
        if host_port != settings.port:
            self._ui_put((
                "status",
                f"本机 {settings.port} 被占用，已用本机端口 {host_port} → 手机 {settings.port}",
            ))
        self._ui_put(("status", f"USB 通道就绪，正在接收画面…"))
        self._do_tcp_connect("127.0.0.1", connect_settings, host_port=host_port, via_usb=True)

    def _connect_wifi_worker(self, settings: AppSettings) -> None:
        host = (self.host_entry.get() or "").strip()
        if not host or host.startswith("请填"):
            self._ui_put(("connect_fail", "请先填写手机上的 IP 地址（在手机 App 首页可以看到）。"))
            return
        self._ui_put(("status", f"正在连接手机 {host}:{settings.port} …"))
        self._do_tcp_connect(host, settings)

    def _do_tcp_connect(self, host: str, settings: AppSettings, host_port: Optional[int] = None,
                        via_usb: bool = False) -> None:
        port = host_port if host_port is not None else settings.port
        bitrate = settings.bitrate_kbps
        if settings.codec.upper() == "H264":
            floor = USB_H264_BITRATE_FLOOR_KBPS if via_usb else WIFI_H264_BITRATE_FLOOR_KBPS
            if bitrate < floor:
                bitrate = floor
                self._ui_put((
                    "status",
                    f"USB/H.264 码率提升至 {bitrate} kbps（有线带宽充足，画面更清晰）"
                    if via_usb else f"H.264 码率提升至 {bitrate} kbps",
                ))
        try:
            self.receiver.connect(
                host=host,
                port=port,
                width=settings.width,
                height=settings.height,
                fps=settings.fps,
                camera=settings.camera,
                jpeg_quality=settings.jpeg_quality,
                bitrate_kbps=bitrate,
                codec=settings.codec,
                flash=settings.flash,
                mirror=settings.mirror,
                timeout=6.0,
            )
            self._ui_put(("connect_ok", settings))
        except Exception as exc:  # noqa: BLE001
            text = str(exc)
            if "refused" in text.lower() or "timed out" in text.lower() or "10061" in text:
                if via_usb:
                    # The adb tunnel is up, so the only remaining cause is that
                    # nothing on the phone listens on settings.port.
                    text = (
                        f"USB 通道已建立，但连不上手机（127.0.0.1:{port}）。\n"
                        f"多半是手机没有在 {settings.port} 端口监听，请确认：\n"
                        "1) 手机 App 已点「启动服务」\n"
                        f"2) 手机首页「连接信息」显示的端口与电脑端一致（当前电脑端 {settings.port}）\n"
                        "3) 数据线已连接且已允许「USB 调试」"
                    )
                else:
                    text = (
                        f"连不上手机（{host}:{port}）。\n"
                        "请确认：1) 手机 App 已点「启动服务」\n"
                        "2) 手机和电脑在同一 Wi-Fi（无线）\n"
                        "3) 数据线已连接且已允许调试（USB）"
                    )
            self._ui_put(("connect_fail", text))

    def _disconnect(self) -> None:
        self.receiver.send_stop()
        self.receiver.disconnect()
        self.vcam.stop()
        self.connect_btn.configure(text="一键连接")
        self._update_vcam_btn()
        self._set_status("已断开")

    def _rotation_degrees(self) -> int:
        """Clockwise rotation the user asked for, as a plain angle."""
        try:
            return int(self._rotation) % 360
        except (TypeError, ValueError):
            # Covers a settings file written by an older build, when this field
            # could hold "auto".
            return 0

    def _transform_active(self) -> bool:
        return self._mirror or self._rotation_degrees() != 0

    def _apply_transform(self, image: Image.Image) -> Image.Image:
        angle = self._rotation_degrees()
        # PIL's ROTATE_* are counter-clockwise, hence the inversion.
        if angle == 90:
            image = image.transpose(Image.Transpose.ROTATE_270)
        elif angle == 180:
            image = image.transpose(Image.Transpose.ROTATE_180)
        elif angle == 270:
            image = image.transpose(Image.Transpose.ROTATE_90)
        if self._mirror:
            image = image.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        return image

    def _frame_for_display_and_vcam(self, image: Image.Image) -> Image.Image:
        """
        One transform for both the on-screen preview and the virtual camera.

        Previously the thumbnail and the DirectShow pin could disagree (one
        flipped, one not), which looked like 会议软件和电脑端互为镜像.
        """
        return self._apply_transform(image)

    def _rotated_size(self, width: int, height: int) -> tuple[int, int]:
        """Applying a 90/270 rotation swaps the axes, so the camera must follow."""
        return (height, width) if self._rotation_degrees() % 180 else (width, height)

    def _on_rotation_changed(self, value: str) -> None:
        self._rotation = value
        self._refresh_transform()

    def _on_mirror_toggled(self) -> None:
        self._mirror = bool(self.view_mirror_var.get())
        self._refresh_transform()

    def _vcam_target_size(self) -> tuple[int, int]:
        """Published camera size once the current rotation is applied."""
        return self._rotated_size(*self._stream_res())

    def _refresh_transform(self) -> None:
        """Re-publish the camera when a transform change alters its shape."""
        self.settings.view_rotation = self._rotation
        self.settings.view_mirror = self._mirror
        try:
            save_settings(self.settings)
        except Exception:
            pass
        if not self.vcam.enabled:
            return
        target = self._vcam_target_size()
        if target == self.vcam.size:
            return
        # A deliberate change may legitimately retry a size the once-only guard
        # rejected while the stream was still settling.
        self._vcam_resync_tried = None
        self._resync_vcam(target)

    def _publish_raw(self, bgr: bytes, width: int, height: int) -> None:
        """Feed the virtual camera. Runs on the publisher thread."""
        if not self.vcam.enabled:
            return
        if not self._transform_active():
            # Already in the camera's layout -- straight through, no conversion.
            try:
                if self.vcam.send_bgr(bgr, width, height):
                    return
            except Exception:
                return
            # Size mismatch; the on-screen thread owns the camera lifecycle. Do
            # not return here -- that resync is attempted only once per size, so
            # a start() that could not honour it used to leave the camera frozen
            # on its last frame for the rest of the session. Falling through
            # publishes anyway, scaled, which is what the transform path below
            # has always done.
            self._ui_put(("resync_vcam", (width, height)))
        try:
            image = Image.frombytes("RGB", (width, height), bgr, "raw", "BGR")
        except Exception:
            return
        self._publish_image(image)

    def _publish_image(self, image: Image.Image) -> None:
        """Feed the virtual camera a frame that still needs the view transform."""
        if not self.vcam.enabled:
            return
        try:
            out = self._apply_transform(image)
        except Exception:
            return
        self._last_frame = out
        if out.size != self.vcam.size:
            self._ui_put(("resync_vcam", out.size))
        try:
            self.vcam.send(out)
        except Exception:
            pass

    def _on_frame(self, image: Image.Image) -> None:
        """MJPEG path: already decoded by Pillow."""
        self._pending_preview = image
        self._last_frame_ts = time.time()
        self._publish_image(image)

    def _on_raw_frame(self, bgr: bytes, width: int, height: int) -> None:
        """H.264 path: raw BGR24 straight from the decoder.

        Runs on the decoder's reader thread, which must keep draining ffmpeg's
        stdout -- so this only hands the frame over and returns. _publish_loop
        does the actual virtual-camera write.
        """
        self._pending_preview = (bgr, width, height)
        self._last_frame_ts = time.time()
        self._latest_raw = (bgr, width, height)
        self._raw_ready.set()

    def _publish_loop(self) -> None:
        """Feed the virtual camera the newest decoded frame, off the decoder thread."""
        last_report = 0.0
        while self.preview_running:
            self._raw_ready.wait(0.05)
            self._raw_ready.clear()
            frame = self._latest_raw
            if frame is None or frame is self._published_raw:
                continue
            self._published_raw = frame
            try:
                self._publish_raw(*frame)
            except Exception:
                pass
            # Still set means another frame landed while this one was being
            # published: the camera is being fed slower than the stream arrives,
            # so frames are being skipped. Worth saying out loud -- the remedy is
            # a smaller resolution, and skipping silently would hide that.
            if self._raw_ready.is_set():
                now = time.time()
                if now - last_report > 5.0:
                    last_report = now
                    self._ui_put(
                        ("status", "虚拟摄像头发布跟不上，已跳到最新帧（可尝试降低分辨率）")
                    )

    def _build_preview_image(self, pending):
        if isinstance(pending, Image.Image):
            return self._frame_for_display_and_vcam(pending)
        bgr, width, height = pending
        try:
            image = Image.frombytes("RGB", (width, height), bgr, "raw", "BGR")
        except Exception:
            return None
        return self._frame_for_display_and_vcam(image)

    def _pump_preview(self) -> None:
        if not self.preview_running:
            return
        pending = self._pending_preview
        self._pending_preview = None

        now = time.time()
        if pending is not None and now - self._last_preview_build >= 1.0 / PREVIEW_HZ:
            self._last_preview_build = now
            image = self._build_preview_image(pending)
            if image is not None:
                self._last_frame = image
                if self.receiver.connected:
                    max_w = max(self.preview_label.winfo_width() - 8, 360)
                    max_h = max(self.preview_label.winfo_height() - 8, 240)
                    # Never upscale: a bilinear blow-up looks like the stream
                    # itself is soft, and the frame is sharp at native size.
                    scale = min(max_w / image.width, max_h / image.height, 1.0)
                    display = image.resize(
                        (max(2, int(image.width * scale)), max(2, int(image.height * scale))),
                        Image.Resampling.BILINEAR,
                    )
                    self.preview_photo = ImageTk.PhotoImage(image=display)
                    self.preview_label.configure(image=self.preview_photo, text="")

        self.fps_label.configure(text=f"帧率  {self.receiver.measured_fps:.1f}")
        if hasattr(self, "live_pill"):
            if self.receiver.connected and self.receiver.measured_fps > 1:
                self.live_pill.configure(text=f"  推流中 {self.receiver.measured_fps:.0f} FPS  ")
            elif self.receiver.connected:
                self.live_pill.configure(text="  已连接  ")
            else:
                self.live_pill.configure(text="  待机  ")
        self.after(33, self._pump_preview)

    def _pump_ui(self) -> None:
        try:
            while True:
                kind, payload = self.ui_queue.get_nowait()
                if kind == "status":
                    self._set_status(str(payload))
                elif kind == "connected":
                    device = payload.get("device", "手机") if isinstance(payload, dict) else "手机"
                    self.device_label.configure(text=f"设备：{device}")
                    self._set_status(f"已连接 {device}，正在出画面…")
                elif kind == "disconnected":
                    self._set_busy(False)
                    self.connect_btn.configure(text="一键连接")
                    self.device_label.configure(text="")
                    self._set_status("连接已断开")
                    self.vcam.stop()
                    self._update_vcam_btn()
                    # Drop frame references so a long session cannot pin
                    # multiple 720p/1080p BGR buffers in RAM.
                    self._last_frame = None
                    self._pending_preview = None
                    self._latest_raw = None
                    self._published_raw = None
                elif kind == "connect_ok":
                    self._set_busy(False)
                    self.connect_btn.configure(text="断开连接")
                    self._set_status("连接成功。可在腾讯会议 / OBS / 直播姬中选择 CameraPhone Virtual Camera")
                    if self.auto_vcam_var.get():
                        w, h = self._vcam_target_size()
                        threading.Thread(
                            target=lambda: self._start_vcam_async(w, h, int(self.fps_var.get())),
                            daemon=True,
                        ).start()
                elif kind == "connect_fail":
                    self._set_busy(False)
                    self.connect_btn.configure(text="一键连接")
                    self._set_status(str(payload))
                elif kind == "vcam_ready":
                    self._set_status("电脑摄像头组件已就绪")
                elif kind == "vcam_fail":
                    self._set_status(str(payload))
                elif kind == "vcam_on":
                    self._set_status("虚拟摄像头已启用：在腾讯会议/OBS 中选择 CameraPhone Virtual Camera")
                    self._update_vcam_btn()
                elif kind == "vcam_off":
                    self._set_status("虚拟摄像头未启用：" + str(payload))
                    self._update_vcam_btn()
                elif kind == "remote_settings":
                    if isinstance(payload, dict):
                        self._apply_remote_settings(payload)
                elif kind == "resync_vcam":
                    # Posted by the decoder thread when a frame does not match the
                    # published size (a rotation change swaps the axes).
                    self._resync_vcam(payload)
        except queue.Empty:
            pass
        self.after(80, self._pump_ui)

    def _pump_vcam_keepalive(self) -> None:
        if not self.preview_running:
            return
        # _pump_preview already pushes every new frame, so re-sending at 20Hz just
        # burned CPU re-converting identical pixels. Only nudge shared memory when
        # the stream has actually stalled, so the DirectShow filter sees a live seq.
        if self.vcam.enabled and time.time() - self._last_frame_ts > STALL_KEEPALIVE_S:
            try:
                if self._last_frame is not None:
                    self.vcam.send(self._last_frame)
                else:
                    self.vcam.keepalive()
            except Exception:
                pass
        self.after(50, self._pump_vcam_keepalive)

    def _start_vcam_async(self, w: int, h: int, fps: int) -> None:
        ok = self.vcam.start(w, h, fps)
        if ok:
            self._vcam_fps = fps
        if ok and not self._vcam_resyncing:
            # A deliberate start clears the once-only guard so a later change of
            # stream resolution can still trigger a resync.
            self._vcam_resync_tried = None
        if ok:
            self._ui_put(("vcam_on", ""))
        else:
            self._ui_put(("vcam_off", self.vcam.backend_hint or self.vcam.last_error))

    def _restart_vcam_async(self, w: int, h: int, fps: int) -> None:
        self.vcam.stop()
        self._start_vcam_async(w, h, fps)

    def _resync_vcam(self, size: tuple[int, int]) -> None:
        """
        Republish the virtual camera at a resolution the stream changed to.

        Only ever tries each size once. If start() cannot honour it the sizes
        would stay mismatched and this would otherwise restart the camera on
        every tick, which spams the filter with empty mappings.
        """
        if self._vcam_resyncing or size == self._vcam_resync_tried:
            return
        self._vcam_resyncing = True
        self._vcam_resync_tried = size
        try:
            fps = int(float(self.fps_var.get()))
        except ValueError:
            fps = 30
        w, h = size
        self._set_status(f"画面尺寸变为 {w}x{h}，正在切换虚拟摄像头")
        threading.Thread(
            target=lambda: self._finish_vcam_resync(w, h, fps), daemon=True
        ).start()

    def _finish_vcam_resync(self, w: int, h: int, fps: int) -> None:
        try:
            self._restart_vcam_async(w, h, fps)
        finally:
            self._vcam_resyncing = False

    def _on_toggle_vcam(self) -> None:
        if self.vcam.enabled:
            self.vcam.stop()
            self._update_vcam_btn()
            self._set_status("虚拟摄像头已关闭")
            return
        w, h = self._vcam_target_size()
        try:
            fps = int(float(self.fps_var.get()))
        except ValueError:
            fps = 30
        threading.Thread(
            target=lambda: self._start_vcam_async(w, h, fps),
            daemon=True,
        ).start()

    def _update_vcam_btn(self) -> None:
        self.vcam_btn.configure(
            text="停止虚拟摄像头" if self.vcam.enabled else "启用虚拟摄像头"
        )

    def _open_guide(self) -> None:
        for path in (
            resource_path("GUIDE.html"),
            Path(__file__).resolve().parents[1] / "GUIDE.html",
        ):
            if path.exists():
                try:
                    os.startfile(str(path))  # type: ignore[attr-defined]
                    return
                except Exception:
                    pass
        self._show_dialog(
            "快速指南",
            "USB：数据线连接 → 手机打开 App 启动服务 → 电脑一键连接\n"
            "无线：同一 Wi-Fi → 手机启动服务 → 填 IP → 一键连接\n"
            "然后在腾讯会议/OBS/直播姬选择 CameraPhone Virtual Camera\n\n"
            "无需输入任何命令行。",
        )

    def _show_dialog(self, title: str, text: str) -> None:
        win = ctk.CTkToplevel(self)
        win.title(title)
        win.geometry("420x280")
        win.grab_set()
        ctk.CTkLabel(win, text=text, wraplength=380, justify="left").pack(
            padx=20, pady=20, fill="both", expand=True
        )
        ctk.CTkButton(win, text="知道了", command=win.destroy).pack(pady=12)

    def _on_close(self) -> None:
        """Always ask: minimize (keep streaming) vs quit."""
        if getattr(self, "_close_dialog_open", False):
            return
        self._close_dialog_open = True
        win = ctk.CTkToplevel(self)
        win.title("关闭 CameraPhone")
        win.geometry("360x180")
        win.resizable(False, False)
        try:
            win.iconbitmap(str(next(
                (p for p in (
                    Path(__file__).resolve().parent / "camera.ico",
                    Path(__file__).resolve().parents[1] / "camera.ico",
                ) if p.exists()),
                Path(__file__).resolve().parent / "camera.ico",
            )))
        except Exception:
            pass
        win.grab_set()
        win.protocol("WM_DELETE_WINDOW", lambda: self._finish_close_dialog(win, "cancel"))

        ctk.CTkLabel(
            win,
            text="关闭窗口时希望？\n最小化后推流与虚拟摄像头会继续工作。",
            wraplength=300,
            justify="center",
        ).pack(padx=20, pady=(24, 16), fill="x")

        row = ctk.CTkFrame(win, fg_color="transparent")
        row.pack(pady=8)

        def minimize() -> None:
            self._finish_close_dialog(win, "minimize")

        def quit_app() -> None:
            self._finish_close_dialog(win, "quit")

        ctk.CTkButton(
            row, text="最小化", width=120, height=36, command=minimize
        ).pack(side="left", padx=8)
        ctk.CTkButton(
            row,
            text="退出程序",
            width=120,
            height=36,
            fg_color="#B3261E",
            hover_color="#8C1D18",
            command=quit_app,
        ).pack(side="left", padx=8)

    def _finish_close_dialog(self, win, action: str) -> None:
        self._close_dialog_open = False
        try:
            win.destroy()
        except Exception:
            pass
        if action == "minimize":
            self.iconify()
            self._set_status("已最小化，推流继续")
        elif action == "quit":
            self._force_quit()

    def _force_quit(self) -> None:
        self.preview_running = False
        try:
            self.receiver.disconnect()
        except Exception:
            pass
        try:
            self.vcam.stop()
        except Exception:
            pass
        try:
            self.settings = self._collect()
            self.settings.hide_preview = bool(self.hide_preview_var.get())
            save_settings(self.settings)
        except Exception:
            pass
        self.destroy()


def main() -> None:
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
