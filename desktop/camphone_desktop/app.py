"""CameraPhone Studio Desktop — Material Design 3 Light/Dark UI with zero emojis."""
from __future__ import annotations

import ctypes
import io
import math
import os
import queue
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from typing import Optional

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageTk

from . import __version__, usb_helper
from .icons import icon, mono_icon
from .native_vcam import (
    NativeVirtualCamera,
    nv12_to_rgb24_resize,
    transform_nv12,
)
from .receiver import StreamReceiver
from .settings import AppSettings, load_settings, save_settings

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
CAMERA_CHOICES = [
    ("后置主摄", "BACK"),
    ("前置镜头", "FRONT"),
]
BITRATE_CHOICES = [2000, 4000, 6000, 8000, 12000, 16000, 20000, 30000]
PREVIEW_HZ_CHOICES = [15, 24, 30, 60]
CLOSE_ACTION_CHOICES = [
    ("每次询问", "ask"),
    ("最小化后台", "minimize"),
    ("直接退出", "quit"),
]
USB_H264_BITRATE_FLOOR_KBPS = 12000
WIFI_H264_BITRATE_FLOOR_KBPS = 6000
STALL_KEEPALIVE_S = 0.5
ROTATION_CHOICES = ["0", "90", "180", "270"]

# Professional Windows UI sans-serif font (prevents Tk falling back to SimSun serif for bold CJK)
UI_FONT = "Microsoft YaHei UI" if os.name == "nt" else "Sans"

# Refined Studio MD3 Emerald-Slate palette: (light, dark)
C = {
    "bg": ("#F4F7F6", "#0C1110"),
    "rail": ("#EDF3F0", "#101715"),
    "divider": ("#DCE6E1", "#1C2925"),
    "surface": ("#FFFFFF", "#141D1B"),
    "surface_tonal": ("#EFF5F2", "#1A2623"),
    "surface_dim": ("#E4ECE8", "#0F1715"),
    "viewfinder": ("#0C1210", "#070B0A"),
    "primary": ("#059669", "#10B981"),
    "primary_hover": ("#047857", "#059669"),
    "on_primary": ("#FFFFFF", "#042119"),
    "primary_container": ("#DCFCE9", "#12382E"),
    "primary_container_hover": ("#C2F5DA", "#184A3D"),
    "on_primary_container": ("#065F46", "#86EFAC"),
    "secondary_container": ("#E3EFEA", "#1C2D28"),
    "on_secondary_container": ("#0F2620", "#D5E8E1"),
    "text": ("#111C19", "#EEF4F2"),
    "muted": ("#596D66", "#8BA39B"),
    "outline": ("#DCE5E1", "#23332F"),
    "field": ("#F4F8F6", "#0F1715"),
    "field_btn": ("#E4EDE9", "#1C2A26"),
    "field_btn_hover": ("#D4E2DC", "#263833"),
    "seg_bg": ("#E6EEEA", "#0F1715"),
    "seg_active": ("#FFFFFF", "#20312C"),
    "seg_active_hover": ("#FAFCFB", "#273B35"),
    "seg_hover": ("#DAE5E0", "#182421"),
    "switch_off": ("#CBD8D3", "#273833"),
    "scroll_thumb": ("#C7D5CF", "#263833"),
    "scroll_hover": ("#9EB5AC", "#385049"),
    "danger": ("#DC2626", "#EF4444"),
    "danger_hover": ("#B91C1C", "#DC2626"),
    "warn_bg": ("#FEF6E0", "#30240C"),
    "warn_border": ("#EAB308", "#A16207"),
    "warn_text": ("#92400E", "#FDE047"),
    "err_bg": ("#FEF2F2", "#351416"),
    "err_border": ("#FCA5A5", "#7F1D1D"),
    "err_text": ("#B91C1C", "#FCA5A5"),
    "info_bg": ("#E0F2FE", "#0E2D40"),
    "info_fg": ("#0369A1", "#7DD3FC"),
    "idle_pill": ("#EEF4F1", "#1B2824"),
    "idle_text": ("#3A4E47", "#BFD1CB"),
    "toast_bg": ("#FFFFFF", "#1B2724"),
    "toast_border": ("#D0DDD7", "#2F433D"),
    "toast_fg": ("#111C19", "#EEF4F2"),
}


def _f(size: int = 12, bold: bool = False) -> ctk.CTkFont:
    """Create a crisp sans-serif UI font (eliminates Windows SimSun serif fallback)."""
    return ctk.CTkFont(family=UI_FONT, size=size, weight="bold" if bold else "normal")


_SWITCH_IMG_CACHE: dict[bool, ctk.CTkImage] = {}


def _render_switch_bitmap(checked: bool, dark: bool) -> Image.Image:
    """Render a 4x-supersampled HiDPI rounded pill switch (84x48 -> 42x24 logical px)."""
    ss = 4
    w, h = 42 * ss, 24 * ss
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    pad = 1 * ss
    tx0, ty0, tx1, ty1 = pad, pad, w - pad, h - pad
    r = (ty1 - ty0) // 2

    if checked:
        track = (16, 185, 129, 255) if dark else (5, 150, 105, 255)
        border = (52, 211, 153, 90) if dark else (4, 120, 87, 110)
        d.rounded_rectangle([tx0, ty0, tx1, ty1], radius=r, fill=track, outline=border, width=ss)
    else:
        track = (38, 55, 50, 255) if dark else (206, 218, 213, 255)
        border = (58, 80, 74, 255) if dark else (182, 198, 191, 255)
        d.rounded_rectangle([tx0, ty0, tx1, ty1], radius=r, fill=track, outline=border, width=ss)

    # Inner circular thumb (sits cleanly inside track with subtle depth shadow)
    knob_d = 16 * ss
    inset = 4 * ss
    kx0 = (w - inset - knob_d) if checked else inset
    ky0 = (h - knob_d) // 2
    kx1, ky1 = kx0 + knob_d, ky0 + knob_d

    # Subtle 1px drop shadow beneath thumb
    sh_alpha = 55 if dark else 34
    d.ellipse([kx0, ky0 + ss, kx1, ky1 + ss], fill=(0, 0, 0, sh_alpha))
    knob = (242, 248, 246, 255) if (dark and not checked) else (255, 255, 255, 255)
    d.ellipse([kx0, ky0, kx1, ky1], fill=knob)

    return im.resize((84, 48), Image.Resampling.LANCZOS)


def _switch_ctk_image(checked: bool) -> ctk.CTkImage:
    cached = _SWITCH_IMG_CACHE.get(checked)
    if cached is None:
        cached = ctk.CTkImage(
            light_image=_render_switch_bitmap(checked, dark=False),
            dark_image=_render_switch_bitmap(checked, dark=True),
            size=(42, 24),
        )
        _SWITCH_IMG_CACHE[checked] = cached
    return cached


def _set_win32_redraw(widget: tk.Misc, allow: bool) -> None:
    """Freeze/thaw Win32 painting for single-pass atomic repaint (zero UI flicker)."""
    if os.name != "nt":
        return
    try:
        hwnd = widget.winfo_id()
        if not hwnd:
            return
        user32 = ctypes.windll.user32
        user32.SendMessageW(hwnd, 0x000B, 1 if allow else 0, 0)  # WM_SETREDRAW
        if allow:
            # RDW_ERASE | RDW_INVALIDATE | RDW_ALLCHILDREN | RDW_UPDATENOW
            user32.RedrawWindow(hwnd, None, None, 0x0004 | 0x0001 | 0x0080 | 0x0100)
    except Exception:
        pass


def _mix_hex(c1: str, c2: str, t: float) -> str:
    """Linear RGB blend of two hex colors for 60fps UI animations."""
    t = max(0.0, min(1.0, t))
    h1, h2 = c1.lstrip("#"), c2.lstrip("#")
    r1, g1, b1 = int(h1[0:2], 16), int(h1[2:4], 16), int(h1[4:6], 16)
    r2, g2, b2 = int(h2[0:2], 16), int(h2[2:4], 16), int(h2[4:6], 16)
    r = int(r1 + (r2 - r1) * t)
    g = int(g1 + (g2 - g1) * t)
    b = int(b1 + (b2 - b1) * t)
    return f"#{r:02x}{g:02x}{b:02x}"


def _apply_ctk_theme(mode: str = "light") -> None:
    """Apply refined Studio MD3 light/dark defaults across CustomTkinter widgets."""
    ctk.set_appearance_mode("dark" if mode == "dark" else "light")
    try:
        theme = ctk.ThemeManager.theme
        if "CTkFont" in theme:
            theme["CTkFont"]["family"] = UI_FONT
        theme["CTkLabel"]["text_color"] = [C["text"][0], C["text"][1]]
        theme["CTkButton"]["text_color"] = [C["on_primary"][0], C["on_primary"][1]]
        theme["CTkEntry"]["text_color"] = [C["text"][0], C["text"][1]]
        theme["CTkEntry"]["fg_color"] = [C["field"][0], C["field"][1]]
        theme["CTkOptionMenu"]["text_color"] = [C["text"][0], C["text"][1]]
        theme["CTkOptionMenu"]["fg_color"] = [C["field"][0], C["field"][1]]
        theme["CTkOptionMenu"]["button_color"] = [C["field_btn"][0], C["field_btn"][1]]
        theme["CTkOptionMenu"]["button_hover_color"] = [
            C["field_btn_hover"][0],
            C["field_btn_hover"][1],
        ]
        theme["CTkCheckBox"]["text_color"] = [C["text"][0], C["text"][1]]
        theme["CTkSwitch"]["text_color"] = [C["text"][0], C["text"][1]]
        theme["CTkSegmentedButton"]["text_color"] = [C["text"][0], C["text"][1]]
        theme["CTkSegmentedButton"]["fg_color"] = [C["seg_bg"][0], C["seg_bg"][1]]
        theme["CTkSegmentedButton"]["selected_color"] = [C["seg_active"][0], C["seg_active"][1]]
        theme["CTkSegmentedButton"]["unselected_color"] = [C["seg_bg"][0], C["seg_bg"][1]]
        theme["CTkScrollableFrame"]["label_text_color"] = [C["text"][0], C["text"][1]]
        if "CTkScrollbar" in theme:
            theme["CTkScrollbar"]["button_color"] = [C["scroll_thumb"][0], C["scroll_thumb"][1]]
            theme["CTkScrollbar"]["button_hover_color"] = [
                C["scroll_hover"][0],
                C["scroll_hover"][1],
            ]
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
        self.settings = load_settings()
        self._theme_mode = getattr(self.settings, "theme_mode", "light")
        if self._theme_mode not in ("light", "dark"):
            self._theme_mode = "light"
        _apply_ctk_theme(self._theme_mode)

        super().__init__()
        self.title(f"CameraPhone v{__version__}")
        self.geometry("1220x770")
        self.minsize(1060, 680)
        self.configure(fg_color=C["bg"])
        self._apply_window_icon()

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
        self._vcam_op_lock = threading.Lock()

        # Plain attributes safe to read from publisher/decoder threads.
        self._rotation: str = getattr(self.settings, "view_rotation", "0")
        self._mirror: bool = bool(getattr(self.settings, "view_mirror", True))
        self._preview_hz: int = int(getattr(self.settings, "preview_hz", 30) or 30)
        self._vcam_fps: Optional[int] = None
        self._pending_preview = None
        self._last_preview_build = 0.0
        self._preview_has_image = False

        self._latest_raw = None
        self._published_raw = None
        self._raw_ready = threading.Event()

        # Navigation, HUD state-diff cache & animation state
        self._active_tab = "home"
        self._pulse_phase = 0.0
        self._connect_dot_step = 0
        self._toast_hide_job: Optional[str] = None
        self._page_anim_job: Optional[str] = None
        self._vcam_status_dict: dict = {}
        self._hud_cache: dict = {}
        self._live_dot_color: str = ""

        self.receiver.on_status = lambda msg: self._ui_put(("status", msg))
        self.receiver.on_connected = lambda info: self._ui_put(("connected", info))
        self.receiver.on_disconnected = lambda: self._ui_put(("disconnected", None))
        self.receiver.on_frame = self._on_frame
        self.receiver.on_mjpeg_frame = self._on_mjpeg_frame
        self.receiver.on_nv12_frame = self._on_nv12_frame
        self.receiver.on_raw_frame = self._on_raw_frame
        self.receiver.on_settings = lambda data: self._ui_put(("remote_settings", data))

        self._build_ui()
        self._apply_settings()
        self._select_tab("home", animate=False, force=True)
        self._pump_ui()
        threading.Thread(target=self._publish_loop, daemon=True, name="vcamPublish").start()
        self.after(30, self._pump_preview)
        self.after(45, self._pump_animations)
        self.after(200, self._pump_vcam_keepalive)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        # Register virtual camera silently and auto-connect if enabled.
        self.after(260, self._bootstrap_vcam)
        if getattr(self.settings, "auto_connect_on_launch", False):
            self.after(650, self._on_primary_click)

    # ------------------------------------------------------------------ Icons & Palette Helpers
    def _find_icon_path(self) -> Optional[Path]:
        for cand in (
            Path(getattr(sys, "_MEIPASS", "")) / "camera.ico" if getattr(sys, "frozen", False) else None,
            Path(sys.executable).parent / "camera.ico" if getattr(sys, "frozen", False) else None,
            Path(__file__).resolve().parent / "camera.ico",
            Path(__file__).resolve().parents[1] / "camera.ico",
        ):
            if cand and cand.exists():
                return cand
        return None

    def _apply_window_icon(self) -> None:
        ico = self._find_icon_path()
        if ico:
            try:
                self.iconbitmap(str(ico))
            except Exception:
                pass

    def _load_brand_image(self, size: int) -> Optional[ctk.CTkImage]:
        ico = self._find_icon_path()
        if not ico:
            return None
        try:
            im = Image.open(ico).convert("RGBA")
            return ctk.CTkImage(light_image=im, dark_image=im, size=(size, size))
        except Exception:
            return None

    def _c(self, key: str) -> str:
        """Resolve theme hex color for the currently active mode."""
        pair = C[key]
        return pair[1] if self._theme_mode == "dark" else pair[0]

    def _ico(self, name: str, size: int = 18, key: str = "text") -> ctk.CTkImage:
        pair = C[key]
        return icon(name, size=size, light_color=pair[0], dark_color=pair[1])

    # ------------------------------------------------------------------ Widgets Builders
    def _card(self, parent, **kwargs) -> ctk.CTkFrame:
        return ctk.CTkFrame(
            parent,
            fg_color=C["surface"],
            corner_radius=16,
            border_width=1,
            border_color=C["outline"],
            **kwargs,
        )

    def _card_header(
        self,
        parent,
        icon_name: str,
        title: str,
        badge: Optional[str] = None,
    ) -> ctk.CTkFrame:
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=(14, 10))
        ctk.CTkLabel(
            row,
            text="",
            image=self._ico(icon_name, size=17, key="primary"),
        ).pack(side="left", padx=(0, 8))
        ctk.CTkLabel(
            row,
            text=title,
            font=_f(13, bold=True),
            text_color=C["text"],
            anchor="w",
        ).pack(side="left")
        if badge:
            chip = ctk.CTkFrame(
                row,
                fg_color=C["surface_tonal"],
                corner_radius=7,
                border_width=1,
                border_color=C["outline"],
            )
            chip.pack(side="right")
            ctk.CTkLabel(
                chip,
                text=badge,
                font=_f(10, bold=True),
                text_color=C["muted"],
            ).pack(padx=8, pady=2)
        return row

    def _field_label(self, parent, text: str) -> ctk.CTkLabel:
        return ctk.CTkLabel(
            parent,
            text=text,
            font=_f(11),
            text_color=C["muted"],
            anchor="w",
        )

    def _option_menu(self, parent, values, variable, height: int = 34, command=None) -> ctk.CTkOptionMenu:
        return ctk.CTkOptionMenu(
            parent,
            values=values,
            variable=variable,
            height=height,
            corner_radius=9,
            font=_f(12),
            dropdown_font=_f(12),
            fg_color=C["field"],
            button_color=C["field_btn"],
            button_hover_color=C["field_btn_hover"],
            dropdown_fg_color=C["surface"],
            dropdown_hover_color=C["surface_tonal"],
            text_color=C["text"],
            dropdown_text_color=C["text"],
            command=command,
        )

    def _segmented(
        self,
        parent,
        values,
        variable=None,
        command=None,
        height: int = 34,
        font_size: int = 12,
    ) -> ctk.CTkSegmentedButton:
        return ctk.CTkSegmentedButton(
            parent,
            values=values,
            variable=variable,
            command=command,
            height=height,
            corner_radius=10,
            border_width=3,
            fg_color=C["seg_bg"],
            font=_f(font_size, bold=True),
            selected_color=C["seg_active"],
            selected_hover_color=C["seg_active_hover"],
            unselected_color=C["seg_bg"],
            unselected_hover_color=C["seg_hover"],
            text_color=C["text"],
        )

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=0)
        self.grid_columnconfigure(1, weight=0)
        self.grid_columnconfigure(2, weight=1)
        self.grid_rowconfigure(0, weight=1)

        # ==================== Column 0: Studio Navigation Rail ====================
        rail = ctk.CTkFrame(self, width=82, corner_radius=0, fg_color=C["rail"])
        rail.grid(row=0, column=0, sticky="nsew")
        rail.grid_propagate(False)
        rail.grid_columnconfigure(0, weight=1)

        # Crisp 1px vertical rail divider
        ctk.CTkFrame(self, width=1, corner_radius=0, fg_color=C["divider"]).grid(
            row=0, column=1, sticky="ns"
        )

        # App unified logo at top of rail
        top_brand = ctk.CTkFrame(rail, fg_color="transparent")
        top_brand.pack(fill="x", pady=(18, 16))
        self._rail_logo = self._load_brand_image(40)
        if self._rail_logo is not None:
            ctk.CTkLabel(top_brand, text="", image=self._rail_logo).pack()
        ctk.CTkLabel(
            top_brand,
            text=f"v{__version__}",
            font=_f(10, bold=True),
            text_color=C["muted"],
        ).pack(pady=(5, 0))

        # MD3 Nav Destinations
        self._nav_pills: dict[str, ctk.CTkButton] = {}
        self._nav_labels: dict[str, ctk.CTkLabel] = {}
        for tab_id, title, ico_name in (
            ("home", "监控台", "videocam"),
            ("settings", "设置", "settings"),
            ("guide", "指南", "guide"),
        ):
            wrap = ctk.CTkFrame(rail, fg_color="transparent")
            wrap.pack(fill="x", pady=6)
            btn = ctk.CTkButton(
                wrap,
                text="",
                image=self._ico(ico_name, size=19, key="muted"),
                width=52,
                height=34,
                corner_radius=12,
                fg_color="transparent",
                hover_color=C["seg_hover"],
                command=lambda t=tab_id: self._select_tab(t, animate=True),
            )
            btn.pack()
            lbl = ctk.CTkLabel(
                wrap,
                text=title,
                font=_f(11, bold=True),
                text_color=C["muted"],
            )
            lbl.pack(pady=(3, 0))
            self._nav_pills[tab_id] = btn
            self._nav_labels[tab_id] = lbl

        # Bottom Rail Utilities (Theme switch & Minimize)
        rail_bottom = ctk.CTkFrame(rail, fg_color="transparent")
        rail_bottom.pack(side="bottom", fill="x", pady=16)

        self.theme_rail_btn = ctk.CTkButton(
            rail_bottom,
            text="",
            image=self._ico("moon" if self._theme_mode == "light" else "sun", size=18, key="text"),
            width=44,
            height=34,
            corner_radius=10,
            fg_color="transparent",
            hover_color=C["seg_hover"],
            command=self._toggle_theme,
        )
        self.theme_rail_btn.pack(pady=(0, 3))
        self.theme_rail_lbl = ctk.CTkLabel(
            rail_bottom,
            text="浅色" if self._theme_mode == "light" else "深色",
            font=_f(10),
            text_color=C["muted"],
        )
        self.theme_rail_lbl.pack(pady=(0, 10))

        ctk.CTkButton(
            rail_bottom,
            text="",
            image=self._ico("minimize", size=17, key="muted"),
            width=44,
            height=32,
            corner_radius=10,
            fg_color="transparent",
            hover_color=C["seg_hover"],
            command=self._minimize_window,
        ).pack()

        # ==================== Column 2: Main View Container ====================
        self._page_host = ctk.CTkFrame(self, fg_color=C["bg"], corner_radius=0)
        self._page_host.grid(row=0, column=2, sticky="nsew")
        self._page_host.grid_columnconfigure(0, weight=1)
        self._page_host.grid_rowconfigure(1, weight=1)

        # Native 2px double-buffered accent indicator strip (zero CTk redraw flicker)
        self._anim_canvas = tk.Canvas(
            self._page_host,
            height=2,
            bg=self._c("bg"),
            highlightthickness=0,
            bd=0,
        )
        self._anim_bar_id = self._anim_canvas.create_rectangle(
            0, 0, 0, 2, fill=self._c("primary"), outline=""
        )
        self._anim_canvas.grid(row=0, column=0, sticky="ew")

        self._pages: dict[str, ctk.CTkFrame] = {}
        self._build_home_page()
        self._build_settings_page()
        self._build_guide_page()

        # Shared variables used across pages (always created cleanly)
        self._wire_variable_traces()

        # Refined top-right studio notification card (subtle, non-intrusive, theme-harmonious)
        self._toast_frame = ctk.CTkFrame(
            self._page_host,
            fg_color=C["toast_bg"],
            bg_color=C["bg"],
            corner_radius=12,
            border_width=1,
            border_color=C["toast_border"],
        )
        toast_inner = ctk.CTkFrame(self._toast_frame, fg_color="transparent")
        toast_inner.pack(padx=(10, 8), pady=8)
        self._toast_badge = ctk.CTkFrame(
            toast_inner,
            fg_color=C["primary_container"],
            corner_radius=7,
            width=24,
            height=24,
        )
        self._toast_badge.pack(side="left", padx=(0, 9))
        self._toast_badge.pack_propagate(False)
        self._toast_icon = ctk.CTkLabel(
            self._toast_badge,
            text="",
            image=self._ico("check", 14, "on_primary_container"),
        )
        self._toast_icon.place(relx=0.5, rely=0.5, anchor="center")
        self._toast_label = ctk.CTkLabel(
            toast_inner,
            text="",
            font=_f(12),
            text_color=C["toast_fg"],
        )
        self._toast_label.pack(side="left", padx=(0, 8))
        self._toast_close_btn = ctk.CTkButton(
            toast_inner,
            text="",
            image=self._ico("x", 13, "muted"),
            width=22,
            height=22,
            corner_radius=6,
            fg_color="transparent",
            hover_color=C["surface_tonal"],
            command=self._dismiss_toast,
        )
        self._toast_close_btn.pack(side="left")

        # Map ONLY the initial active page (single mapped HWND subtree eliminates
        # z-order fighting and Win32 child-window flashing during tab switches).
        self._pages["home"].grid(row=1, column=0, sticky="nsew")
        self.update_idletasks()

    # ------------------------------------------------------------------ Page 1: Home / Monitor
    def _build_home_page(self) -> None:
        page = ctk.CTkFrame(self._page_host, fg_color=C["bg"], corner_radius=0)
        self._pages["home"] = page
        page.grid_columnconfigure(0, weight=0)
        page.grid_columnconfigure(1, weight=1)
        page.grid_rowconfigure(0, weight=1)

        # Left Quick Panel (scrollable card column + pinned bottom status strip)
        left_col = ctk.CTkFrame(page, width=358, fg_color=C["bg"], corner_radius=0)
        left_col.grid(row=0, column=0, sticky="nsew", padx=(14, 6), pady=14)
        left_col.grid_propagate(False)
        left_col.grid_columnconfigure(0, weight=1)
        left_col.grid_rowconfigure(0, weight=1)
        left_col.grid_rowconfigure(1, weight=0)

        qpanel = ctk.CTkScrollableFrame(
            left_col,
            fg_color="transparent",
            corner_radius=0,
            scrollbar_button_color=C["scroll_thumb"],
            scrollbar_button_hover_color=C["scroll_hover"],
        )
        qpanel.grid(row=0, column=0, sticky="nsew")
        qpanel.grid_columnconfigure(0, weight=1)
        self._home_scroll = qpanel

        # --- Card A: Connection ---
        conn_card = self._card(qpanel)
        conn_card.pack(fill="x", padx=(0, 6), pady=(0, 9))
        cbody = ctk.CTkFrame(conn_card, fg_color="transparent")
        cbody.pack(fill="x", padx=15, pady=12)

        self.mode_map = {"USB 有线": "USB", "无线 Wi-Fi": "无线"}
        saved_mode = self.settings.last_connection_mode
        self.mode_var = tk.StringVar(
            value="无线 Wi-Fi" if saved_mode == "wifi" else "USB 有线"
        )
        self._segmented(
            cbody,
            values=["USB 有线", "无线 Wi-Fi"],
            variable=self.mode_var,
            command=self._on_mode_change,
            height=34,
            font_size=12,
        ).pack(fill="x")

        self.ip_frame = ctk.CTkFrame(cbody, fg_color="transparent")
        self.ip_frame.grid_columnconfigure(0, weight=3)
        self.ip_frame.grid_columnconfigure(1, weight=1)
        self._field_label(self.ip_frame, "手机 IP").grid(row=0, column=0, sticky="w", pady=(6, 2))
        self._field_label(self.ip_frame, "端口").grid(row=0, column=1, sticky="w", padx=(8, 0), pady=(6, 2))
        self.host_entry = ctk.CTkEntry(
            self.ip_frame,
            placeholder_text="192.168.x.x",
            height=32,
            corner_radius=9,
            font=_f(12),
            fg_color=C["field"],
            border_color=C["outline"],
            text_color=C["text"],
        )
        self.host_entry.grid(row=1, column=0, sticky="ew")
        self.port_entry = ctk.CTkEntry(
            self.ip_frame,
            placeholder_text="8888",
            height=32,
            corner_radius=9,
            font=_f(12),
            fg_color=C["field"],
            border_color=C["outline"],
            text_color=C["text"],
        )
        self.port_entry.grid(row=1, column=1, sticky="ew", padx=(8, 0))
        self._field_label(
            self.ip_frame, "Wi-Fi 配对码（手机首页查看 · 旧版可留空）"
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 2))
        self.pin_entry = ctk.CTkEntry(
            self.ip_frame,
            placeholder_text="6 位数字配对码",
            height=32,
            corner_radius=9,
            font=_f(12),
            fg_color=C["field"],
            border_color=C["outline"],
            text_color=C["text"],
        )
        self.pin_entry.grid(row=3, column=0, columnspan=2, sticky="ew")

        self.connect_btn = ctk.CTkButton(
            cbody,
            text="一键连接",
            image=mono_icon("play", 16, "#FFFFFF"),
            compound="left",
            height=40,
            corner_radius=12,
            font=_f(14, bold=True),
            fg_color=C["primary"],
            hover_color=C["primary_hover"],
            text_color=C["on_primary"],
            command=self._on_primary_click,
        )
        self.connect_btn.pack(fill="x", pady=(10, 6))

        self.hint_label = ctk.CTkLabel(
            cbody,
            text="",
            wraplength=286,
            justify="left",
            anchor="w",
            text_color=C["muted"],
            font=_f(11),
        )
        self.hint_label.pack(fill="x")

        # --- Card B: Quick Video Controls ---
        quick_card = self._card(qpanel)
        quick_card.pack(fill="x", padx=(0, 6), pady=(0, 9))
        qhdr = self._card_header(quick_card, "aperture", "画面规格")
        ctk.CTkButton(
            qhdr,
            text="更多",
            image=self._ico("arrow_right", 13, "muted"),
            compound="right",
            width=54,
            height=24,
            corner_radius=8,
            font=_f(11),
            fg_color="transparent",
            hover_color=C["surface_tonal"],
            text_color=C["muted"],
            command=lambda: self._select_tab("settings", animate=True),
        ).pack(side="right")

        qgrid = ctk.CTkFrame(quick_card, fg_color="transparent")
        qgrid.pack(fill="x", padx=16, pady=(0, 14))
        qgrid.grid_columnconfigure(0, weight=3)
        qgrid.grid_columnconfigure(1, weight=2)

        self._field_label(qgrid, "分辨率").grid(row=0, column=0, sticky="w", pady=(0, 3))
        self._field_label(qgrid, "帧率").grid(row=0, column=1, sticky="w", padx=(8, 0), pady=(0, 3))

        self.res_labels = [r[0] for r in RESOLUTIONS]
        self.res_var = tk.StringVar(
            value=self._res_label_from(self.settings.width, self.settings.height)
        )
        self._option_menu(qgrid, self.res_labels, self.res_var).grid(row=1, column=0, sticky="ew")

        self.fps_var = tk.StringVar(value=str(self.settings.fps))
        self._option_menu(qgrid, [str(x) for x in FPS_CHOICES], self.fps_var).grid(
            row=1, column=1, sticky="ew", padx=(8, 0)
        )

        self._field_label(qgrid, "镜头").grid(row=2, column=0, sticky="w", pady=(8, 3))
        self._field_label(qgrid, "编码").grid(row=2, column=1, sticky="w", padx=(8, 0), pady=(8, 3))

        self.camera_var = tk.StringVar(value=self._camera_label_from(self.settings.camera))
        self._option_menu(
            qgrid,
            [c[0] for c in CAMERA_CHOICES],
            self.camera_var,
            command=lambda _v: self._push_settings_soon(),
        ).grid(row=3, column=0, sticky="ew")

        self.codec_labels = [c[0] for c in CODEC_CHOICES]
        self.codec_var = tk.StringVar(value=self._codec_label_from(self.settings.codec))
        self._option_menu(qgrid, self.codec_labels, self.codec_var).grid(
            row=3, column=1, sticky="ew", padx=(8, 0)
        )

        # Quick pill toggles (mirror / rotate / flash / hide preview)
        trow = ctk.CTkFrame(qgrid, fg_color="transparent")
        trow.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        trow.grid_columnconfigure(0, weight=1)
        trow.grid_columnconfigure(1, weight=1)

        self.view_mirror_var = tk.BooleanVar(value=self._mirror)
        self.hide_preview_var = tk.BooleanVar(
            value=bool(getattr(self.settings, "hide_preview", False))
        )
        self.flash_var = tk.BooleanVar(value=bool(getattr(self.settings, "flash", False)))

        self.quick_mirror_btn = ctk.CTkButton(
            trow,
            text="水平镜像",
            image=self._ico("flip", 15, "text"),
            compound="left",
            height=32,
            corner_radius=9,
            font=_f(11),
            command=self._toggle_mirror_quick,
        )
        self.quick_mirror_btn.grid(row=0, column=0, sticky="ew", padx=(0, 4), pady=(0, 6))

        self.quick_rotate_btn = ctk.CTkButton(
            trow,
            text=f"旋转 {self._rotation}°",
            image=self._ico("rotate", 15, "text"),
            compound="left",
            height=32,
            corner_radius=9,
            font=_f(11),
            fg_color=C["surface_tonal"],
            hover_color=C["seg_hover"],
            text_color=C["text"],
            command=self._cycle_rotation_quick,
        )
        self.quick_rotate_btn.grid(row=0, column=1, sticky="ew", padx=(4, 0), pady=(0, 6))

        self.quick_flash_btn = ctk.CTkButton(
            trow,
            text="手机补光",
            image=self._ico("flash_off", 15, "text"),
            compound="left",
            height=32,
            corner_radius=9,
            font=_f(11),
            command=self._toggle_flash_quick,
        )
        self.quick_flash_btn.grid(row=1, column=0, sticky="ew", padx=(0, 4))

        self.quick_hide_btn = ctk.CTkButton(
            trow,
            text="隐藏预览",
            image=self._ico("eye", 15, "text"),
            compound="left",
            height=32,
            corner_radius=9,
            font=_f(11),
            command=self._toggle_hide_preview_quick,
        )
        self.quick_hide_btn.grid(row=1, column=1, sticky="ew", padx=(4, 0))

        # --- Card C: Virtual Camera Status & Output ---
        vcam_card = self._card(qpanel)
        vcam_card.pack(fill="x", padx=(0, 6), pady=(0, 4))
        self._card_header(vcam_card, "monitor", "虚拟摄像头", badge="NV12 直通")
        vbody = ctk.CTkFrame(vcam_card, fg_color="transparent")
        vbody.pack(fill="x", padx=16, pady=(0, 14))

        self.vcam_reg_pill = ctk.CTkFrame(
            vbody,
            fg_color=C["surface_tonal"],
            corner_radius=9,
            border_width=1,
            border_color=C["outline"],
        )
        self.vcam_reg_pill.pack(fill="x", pady=(0, 10))
        pill_inner = ctk.CTkFrame(self.vcam_reg_pill, fg_color="transparent")
        pill_inner.pack(fill="x", padx=10, pady=7)
        self.vcam_reg_icon = ctk.CTkLabel(
            pill_inner, text="", image=self._ico("shield", 15, "muted")
        )
        self.vcam_reg_icon.pack(side="left", padx=(0, 7))
        self.vcam_reg_label = ctk.CTkLabel(
            pill_inner,
            text="正在检查系统注册状态…",
            font=_f(11),
            text_color=C["muted"],
            anchor="w",
        )
        self.vcam_reg_label.pack(side="left", fill="x", expand=True)

        vbtn_row = ctk.CTkFrame(vbody, fg_color="transparent")
        vbtn_row.pack(fill="x")
        vbtn_row.grid_columnconfigure(0, weight=1)
        vbtn_row.grid_columnconfigure(1, weight=1)
        self.vcam_btn = ctk.CTkButton(
            vbtn_row,
            text="启用输出",
            image=self._ico("monitor", 15, "on_primary_container"),
            compound="left",
            height=36,
            corner_radius=10,
            font=_f(12, bold=True),
            fg_color=C["primary_container"],
            hover_color=C["primary_container_hover"],
            text_color=C["on_primary_container"],
            command=self._on_toggle_vcam,
        )
        self.vcam_btn.grid(row=0, column=0, sticky="ew", padx=(0, 5))

        self.repair_btn = ctk.CTkButton(
            vbtn_row,
            text="管理员修复",
            image=self._ico("shield", 15, "text"),
            compound="left",
            height=36,
            corner_radius=10,
            font=_f(12),
            fg_color="transparent",
            border_width=1,
            border_color=C["outline"],
            text_color=C["text"],
            hover_color=C["surface_tonal"],
            command=self._on_repair_vcam,
        )
        self.repair_btn.grid(row=0, column=1, sticky="ew", padx=(5, 0))

        # --- Pinned Quiet Footer Status Strip (always visible below scrollable cards) ---
        self.status_pill = ctk.CTkFrame(
            left_col,
            fg_color=C["surface_tonal"],
            corner_radius=10,
            border_width=0,
            border_color=C["outline"],
        )
        self.status_pill.grid(row=1, column=0, sticky="ew", padx=(6, 20), pady=(8, 0))
        st_inner = ctk.CTkFrame(self.status_pill, fg_color="transparent")
        st_inner.pack(fill="x", padx=11, pady=8)
        self.status_icon_lbl = ctk.CTkLabel(
            st_inner, text="", image=self._ico("info", 14, "muted")
        )
        self.status_icon_lbl.pack(side="left", padx=(0, 7))
        self.status_label = ctk.CTkLabel(
            st_inner,
            text="就绪 · 等待手机接入",
            wraplength=266,
            justify="left",
            anchor="w",
            font=_f(11),
            text_color=C["muted"],
        )
        self.status_label.pack(side="left", fill="x", expand=True)

        # ==================== Right Studio Viewfinder ====================
        right = ctk.CTkFrame(page, fg_color="transparent")
        right.grid(row=0, column=1, sticky="nsew", padx=(4, 16), pady=14)
        right.grid_rowconfigure(0, weight=0)
        right.grid_rowconfigure(1, weight=1)
        right.grid_rowconfigure(2, weight=0)
        right.grid_columnconfigure(0, weight=1)
        self._preview_pane = right

        # Top HUD Bar
        top_hud = self._card(right)
        top_hud.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        hud_left = ctk.CTkFrame(top_hud, fg_color="transparent")
        hud_left.pack(side="left", padx=14, pady=9)

        self.live_pill_frame = ctk.CTkFrame(
            hud_left,
            fg_color=C["idle_pill"],
            corner_radius=13,
            border_width=1,
            border_color=C["outline"],
            height=28,
        )
        self.live_pill_frame.pack(side="left")
        # Lightweight native Canvas oval (updates color via itemconfig with zero flicker)
        self.live_dot = tk.Canvas(
            self.live_pill_frame,
            width=8,
            height=8,
            bg=self._c("idle_pill"),
            highlightthickness=0,
            bd=0,
        )
        self._live_dot_oval = self.live_dot.create_oval(
            1, 1, 7, 7, fill=self._c("muted"), outline=""
        )
        self.live_dot.pack(side="left", padx=(10, 6), pady=9)
        self.live_pill = ctk.CTkLabel(
            self.live_pill_frame,
            text="待机",
            font=_f(11, bold=True),
            text_color=C["idle_text"],
        )
        self.live_pill.pack(side="left", padx=(0, 11), pady=3)

        self.vcam_pill_frame = ctk.CTkFrame(
            hud_left,
            fg_color=C["surface_tonal"],
            corner_radius=13,
            border_width=1,
            border_color=C["outline"],
            height=28,
        )
        self.vcam_pill_frame.pack(side="left", padx=(8, 0))
        self.vcam_pill_icon = ctk.CTkLabel(
            self.vcam_pill_frame,
            text="",
            image=self._ico("monitor", 13, "muted"),
        )
        self.vcam_pill_icon.pack(side="left", padx=(9, 5), pady=3)
        self.vcam_live_pill = ctk.CTkLabel(
            self.vcam_pill_frame,
            text="VCam 未开启",
            font=_f(11, bold=True),
            text_color=C["muted"],
        )
        self.vcam_live_pill.pack(side="left", padx=(0, 10), pady=3)

        self.device_box = ctk.CTkFrame(hud_left, fg_color="transparent")
        ctk.CTkLabel(
            self.device_box, text="", image=self._ico("phone", 14, "primary")
        ).pack(side="left", padx=(0, 5))
        self.device_label = ctk.CTkLabel(
            self.device_box,
            text="",
            font=_f(12, bold=True),
            text_color=C["text"],
        )
        self.device_label.pack(side="left")

        hud_right = ctk.CTkFrame(top_hud, fg_color="transparent")
        hud_right.pack(side="right", padx=12, pady=8)
        ctk.CTkButton(
            hud_right,
            text="旋转",
            image=self._ico("rotate", 14, "text"),
            compound="left",
            width=66,
            height=30,
            corner_radius=9,
            font=_f(11),
            fg_color=C["surface_tonal"],
            hover_color=C["seg_hover"],
            text_color=C["text"],
            command=self._cycle_rotation_quick,
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            hud_right,
            text="设置",
            image=self._ico("settings", 14, "text"),
            compound="left",
            width=66,
            height=30,
            corner_radius=9,
            font=_f(11),
            fg_color=C["surface_tonal"],
            hover_color=C["seg_hover"],
            text_color=C["text"],
            command=lambda: self._select_tab("settings", animate=True),
        ).pack(side="left")

        # Main Viewfinder Frame (studio cinema monitor aesthetic)
        preview_card = ctk.CTkFrame(
            right,
            fg_color=C["viewfinder"],
            corner_radius=18,
            border_width=1,
            border_color=C["outline"],
        )
        preview_card.grid(row=1, column=0, sticky="nsew", pady=(0, 10))
        preview_card.grid_rowconfigure(0, weight=1)
        preview_card.grid_columnconfigure(0, weight=1)
        self._preview_card = preview_card

        # Native double-buffered Canvas for 30/60Hz live video (zero background erase flicker)
        self.preview_canvas = tk.Canvas(
            preview_card,
            bg=self._c("viewfinder"),
            highlightthickness=0,
            bd=0,
        )
        self.preview_canvas.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)
        self._preview_img_id = self.preview_canvas.create_image(0, 0, anchor="center")
        self._preview_msg_id = self.preview_canvas.create_text(
            0, 0, text="", fill="#8FA8A1", font=(UI_FONT, 11), anchor="center"
        )
        # Subtle broadcast-monitor corner framing ticks (auto-hidden when live video streams)
        self._vf_guides: list[int] = [
            self.preview_canvas.create_line(0, 0, 0, 0, fill="#223530", width=1)
            for _ in range(8)
        ]
        self.preview_canvas.bind("<Configure>", self._on_preview_canvas_resize)
        self.preview_label = self.preview_canvas

        # Clean studio empty-state hero inside viewfinder
        self._empty_card = ctk.CTkFrame(
            preview_card,
            fg_color="#121B19",
            corner_radius=18,
            border_width=1,
            border_color="#23342F",
        )
        self._empty_card.place(relx=0.5, rely=0.5, anchor="center")
        self._empty_icon = self._load_brand_image(52)
        if self._empty_icon is not None:
            ctk.CTkLabel(self._empty_card, text="", image=self._empty_icon).pack(pady=(24, 10))
        ctk.CTkLabel(
            self._empty_card,
            text="CameraPhone Studio",
            font=_f(18, bold=True),
            text_color="#EEF6F3",
        ).pack(padx=34)
        ctk.CTkLabel(
            self._empty_card,
            text="1080P 60FPS 高清超低延迟虚拟摄像头",
            font=_f(12),
            text_color="#89A69D",
        ).pack(padx=34, pady=(4, 20))

        steps_row = ctk.CTkFrame(self._empty_card, fg_color="transparent")
        steps_row.pack(padx=24, pady=(0, 24))
        for step_no, ico_name, title, sub in (
            ("01", "phone", "手机启动服务", "授予相机权限"),
            ("02", "usb", "电脑一键连接", "支持 USB 与 Wi-Fi"),
            ("03", "monitor", "软件选用设备", "OBS / 直播姬 / 会议"),
        ):
            box = ctk.CTkFrame(
                steps_row,
                fg_color="#172420",
                corner_radius=13,
                border_width=1,
                border_color="#253933",
                width=156,
            )
            box.pack(side="left", padx=5)
            top_row = ctk.CTkFrame(box, fg_color="transparent")
            top_row.pack(fill="x", padx=12, pady=(12, 8))
            ico_chip = ctk.CTkFrame(
                top_row, fg_color="#18332B", corner_radius=8, width=30, height=30
            )
            ico_chip.pack(side="left")
            ico_chip.pack_propagate(False)
            ctk.CTkLabel(
                ico_chip, text="", image=mono_icon(ico_name, 16, "#5EEAD4")
            ).place(relx=0.5, rely=0.5, anchor="center")
            ctk.CTkLabel(
                top_row,
                text=step_no,
                font=_f(10, bold=True),
                text_color="#537269",
            ).pack(side="right", anchor="n")
            ctk.CTkLabel(
                box,
                text=title,
                font=_f(12, bold=True),
                text_color="#EFF6F4",
            ).pack(anchor="w", padx=12)
            ctk.CTkLabel(
                box,
                text=sub,
                font=_f(10),
                text_color="#88A49B",
            ).pack(anchor="w", padx=12, pady=(2, 12))

        # Bottom Telemetry Strip
        bottom = self._card(right)
        bottom.grid(row=2, column=0, sticky="ew")
        self.fps_label = ctk.CTkLabel(
            bottom,
            text="待机中 · 等待视频流",
            font=_f(12, bold=True),
            text_color=C["text"],
        )
        self.fps_label.pack(side="left", padx=16, pady=9)
        self.vcam_telemetry_label = ctk.CTkLabel(
            bottom,
            text="虚拟摄像头：未开启",
            font=_f(11),
            text_color=C["muted"],
        )
        self.vcam_telemetry_label.pack(side="right", padx=16, pady=9)

    # ------------------------------------------------------------------ Page 2: Settings (MD3)
    def _build_settings_page(self) -> None:
        page = ctk.CTkFrame(self._page_host, fg_color=C["bg"], corner_radius=0)
        self._pages["settings"] = page
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(1, weight=1)

        # Page Top Header
        hdr = ctk.CTkFrame(page, fg_color="transparent")
        hdr.grid(row=0, column=0, sticky="ew", padx=28, pady=(20, 8))
        ctk.CTkLabel(
            hdr,
            text="系统与推流设置",
            font=_f(20, bold=True),
            text_color=C["text"],
        ).pack(anchor="w")
        ctk.CTkLabel(
            hdr,
            text="参数调整后自动保存，并在连接手机时实时双向同步",
            font=_f(12),
            text_color=C["muted"],
        ).pack(anchor="w", pady=(3, 0))

        scroll = ctk.CTkScrollableFrame(
            page,
            fg_color="transparent",
            scrollbar_button_color=C["scroll_thumb"],
            scrollbar_button_hover_color=C["scroll_hover"],
        )
        scroll.grid(row=1, column=0, sticky="nsew", padx=22, pady=(4, 16))
        scroll.grid_columnconfigure(0, weight=1)
        scroll.grid_columnconfigure(1, weight=1)

        # --- Column 0: Video Encoding & Phone Control ---
        col0 = ctk.CTkFrame(scroll, fg_color="transparent")
        col0.grid(row=0, column=0, sticky="new", padx=(0, 8), pady=4)

        enc_card = self._card(col0)
        enc_card.pack(fill="x", pady=(0, 12))
        self._card_header(enc_card, "tune", "编码与码率", badge="H.264 / MJPEG")
        ebody = ctk.CTkFrame(enc_card, fg_color="transparent")
        ebody.pack(fill="x", padx=16, pady=(0, 16))

        # Fixed slot so dynamic H.264 bitrate / MJPEG slider stays above switches
        self._codec_slot = ctk.CTkFrame(ebody, fg_color="transparent")
        self._codec_slot.pack(fill="x", pady=(0, 6))

        # Dynamic H.264 bitrate selector
        self._bitrate_frame = ctk.CTkFrame(self._codec_slot, fg_color="transparent")
        self._field_label(
            self._bitrate_frame, "目标码率 (kbps) · USB 有线自动保障 >= 12 Mbps"
        ).pack(anchor="w", pady=(0, 4))
        self.bitrate_var = tk.StringVar(value=str(self.settings.bitrate_kbps))
        self._option_menu(
            self._bitrate_frame,
            [str(x) for x in BITRATE_CHOICES],
            self.bitrate_var,
            height=36,
        ).pack(fill="x")

        # Dynamic MJPEG slider
        self._jpeg_frame = ctk.CTkFrame(self._codec_slot, fg_color="transparent")
        self.quality_label = ctk.CTkLabel(
            self._jpeg_frame,
            text="",
            text_color=C["muted"],
            font=_f(11),
            anchor="w",
        )
        self.quality_label.pack(fill="x", pady=(0, 4))
        self.quality_slider = ctk.CTkSlider(
            self._jpeg_frame,
            from_=40,
            to=95,
            number_of_steps=55,
            button_color=C["primary"],
            button_hover_color=C["primary_hover"],
            progress_color=C["primary"],
            command=self._on_quality_changed,
        )
        self.quality_slider.set(self.settings.jpeg_quality)
        self.quality_slider.pack(fill="x", pady=(2, 6))

        self.auto_adapt_var = tk.BooleanVar(value=bool(getattr(self.settings, "auto_adapt", True)))
        self._switch_row(
            ebody,
            "弱网自动降档保护",
            "帧率不足或网络波动时自动调整以保持流畅",
            self.auto_adapt_var,
            command=self._push_settings_soon,
        )

        # Phone & Display Transform card
        disp_card = self._card(col0)
        disp_card.pack(fill="x", pady=(0, 12))
        self._card_header(disp_card, "rotate", "画面方向与手机控制")
        dbody = ctk.CTkFrame(disp_card, fg_color="transparent")
        dbody.pack(fill="x", padx=16, pady=(0, 16))

        self._field_label(dbody, "桌面与虚拟摄像头旋转角度（顺时针）").pack(anchor="w", pady=(0, 4))
        self.rotation_seg = self._segmented(
            dbody,
            values=ROTATION_CHOICES,
            command=self._on_rotation_changed,
            height=34,
            font_size=12,
        )
        self.rotation_seg.set(self._rotation)
        self.rotation_seg.pack(fill="x", pady=(0, 12))

        self._switch_row(
            dbody,
            "电脑端与虚拟摄像头水平镜像",
            "对齐微信 / 腾讯会议本地画面方向",
            self.view_mirror_var,
            command=self._on_mirror_toggled,
        )

        self.phone_mirror_var = tk.BooleanVar(value=bool(getattr(self.settings, "mirror", False)))
        self._switch_row(
            dbody,
            "手机端采集镜像（远端同步）",
            "直接在手机推流画面应用水平翻转",
            self.phone_mirror_var,
            command=self._push_settings_soon,
        )

        self._switch_row(
            dbody,
            "开启手机补光灯",
            "需手机设备具备后置闪光灯",
            self.flash_var,
            command=self._push_settings_soon,
        )

        self._field_label(dbody, "电脑预览窗刷新率上限 (Hz)").pack(anchor="w", pady=(10, 4))
        self.preview_hz_var = tk.StringVar(value=str(self._preview_hz))
        self._segmented(
            dbody,
            values=[str(x) for x in PREVIEW_HZ_CHOICES],
            variable=self.preview_hz_var,
            command=self._on_preview_hz_changed,
            height=32,
            font_size=12,
        ).pack(fill="x")

        # --- Column 1: Appearance, App Behavior & VCam Diagnostics ---
        col1 = ctk.CTkFrame(scroll, fg_color="transparent")
        col1.grid(row=0, column=1, sticky="new", padx=(8, 0), pady=4)

        app_card = self._card(col1)
        app_card.pack(fill="x", pady=(0, 12))
        self._card_header(app_card, "sun", "外观与窗口行为")
        abody = ctk.CTkFrame(app_card, fg_color="transparent")
        abody.pack(fill="x", padx=16, pady=(0, 16))

        self._field_label(abody, "界面主题配色").pack(anchor="w", pady=(0, 4))
        self.theme_var = tk.StringVar(
            value="深色模式" if self._theme_mode == "dark" else "浅色模式（推荐）"
        )
        self._segmented(
            abody,
            values=["浅色模式（推荐）", "深色模式"],
            variable=self.theme_var,
            command=self._on_theme_seg_changed,
            height=34,
            font_size=12,
        ).pack(fill="x", pady=(0, 12))

        self._field_label(abody, "点击关闭按钮时").pack(anchor="w", pady=(0, 4))
        self.close_action_var = tk.StringVar(
            value=self._close_label_from(getattr(self.settings, "close_action", "ask"))
        )
        self._segmented(
            abody,
            values=[c[0] for c in CLOSE_ACTION_CHOICES],
            variable=self.close_action_var,
            command=self._on_app_pref_changed,
            height=32,
            font_size=11,
        ).pack(fill="x", pady=(0, 10))

        self.auto_connect_var = tk.BooleanVar(
            value=bool(getattr(self.settings, "auto_connect_on_launch", False))
        )
        self._switch_row(
            abody,
            "启动程序时自动尝试连接",
            "适合固定 USB 直播机位开箱即用",
            self.auto_connect_var,
            command=self._on_app_pref_changed,
        )

        self._switch_row(
            abody,
            "隐藏主预览画面（省电）",
            "仅隐藏监控预览框，虚拟摄像头仍全速输出",
            self.hide_preview_var,
            command=self._on_hide_preview_toggled,
        )

        # VCam System Diagnostics card
        sys_card = self._card(col1)
        sys_card.pack(fill="x", pady=(0, 12))
        self._card_header(sys_card, "shield", "虚拟摄像头系统诊断", badge="DirectShow")
        sbody = ctk.CTkFrame(sys_card, fg_color="transparent")
        sbody.pack(fill="x", padx=16, pady=(0, 16))

        self.auto_vcam_var = tk.BooleanVar(
            value=bool(getattr(self.settings, "auto_start_virtual_cam", True))
        )
        self._switch_row(
            sbody,
            "连接手机后自动开启虚拟摄像头",
            "推荐保持开启，连上即被 OBS 与会议软件读取",
            self.auto_vcam_var,
            command=self._on_app_pref_changed,
        )

        diag_box = ctk.CTkFrame(
            sbody,
            fg_color=C["surface_tonal"],
            corner_radius=10,
            border_width=1,
            border_color=C["outline"],
        )
        diag_box.pack(fill="x", pady=(8, 12))
        self.settings_vcam_detail = ctk.CTkLabel(
            diag_box,
            text="正在读取系统注册详情…",
            font=_f(11),
            text_color=C["muted"],
            justify="left",
            anchor="w",
            wraplength=400,
        )
        self.settings_vcam_detail.pack(fill="x", padx=12, pady=10)

        sbtn_row = ctk.CTkFrame(sbody, fg_color="transparent")
        sbtn_row.pack(fill="x")
        ctk.CTkButton(
            sbtn_row,
            text="重新检测",
            image=self._ico("refresh", 14, "text"),
            compound="left",
            height=34,
            corner_radius=10,
            font=_f(12),
            fg_color=C["surface_tonal"],
            hover_color=C["seg_hover"],
            text_color=C["text"],
            command=self._recheck_vcam_status,
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            sbtn_row,
            text="管理员修复注册",
            image=self._ico("shield", 14, "on_primary_container"),
            compound="left",
            height=34,
            corner_radius=10,
            font=_f(12, bold=True),
            fg_color=C["primary_container"],
            hover_color=C["primary_container_hover"],
            text_color=C["on_primary_container"],
            command=self._on_repair_vcam,
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            sbtn_row,
            text="恢复默认",
            image=self._ico("reset", 14, "danger"),
            compound="left",
            height=34,
            corner_radius=10,
            font=_f(12),
            fg_color="transparent",
            border_width=1,
            border_color=C["outline"],
            hover_color=C["err_bg"],
            text_color=C["danger"],
            command=self._reset_defaults,
        ).pack(side="right")

    def _switch_row(
        self,
        parent,
        title: str,
        subtitle: str,
        var: tk.BooleanVar,
        command=None,
    ) -> ctk.CTkFrame:
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", pady=7)
        txt = ctk.CTkFrame(row, fg_color="transparent")
        txt.pack(side="left", fill="x", expand=True, padx=(0, 12))
        ctk.CTkLabel(
            txt,
            text=title,
            font=_f(12, bold=True),
            text_color=C["text"],
            anchor="w",
        ).pack(fill="x")
        ctk.CTkLabel(
            txt,
            text=subtitle,
            font=_f(11),
            text_color=C["muted"],
            anchor="w",
            wraplength=340,
            justify="left",
        ).pack(fill="x", pady=(1, 0))

        # Crisp 4x-supersampled HiDPI pill toggle (zero overhang/clipping on light cards)
        sw = ctk.CTkLabel(
            row,
            text="",
            image=_switch_ctk_image(bool(var.get())),
            cursor="hand2",
        )
        sw.pack(side="right")

        def _sync(*_args) -> None:
            try:
                sw.configure(image=_switch_ctk_image(bool(var.get())))
            except Exception:
                pass

        def _toggle(_event=None) -> None:
            var.set(not bool(var.get()))
            if command is not None:
                command()

        var.trace_add("write", _sync)
        sw.bind("<Button-1>", _toggle)
        return row

    # ------------------------------------------------------------------ Page 3: Guide (MD3)
    def _build_guide_page(self) -> None:
        page = ctk.CTkFrame(self._page_host, fg_color=C["bg"], corner_radius=0)
        self._pages["guide"] = page
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(1, weight=1)

        hdr = ctk.CTkFrame(page, fg_color="transparent")
        hdr.grid(row=0, column=0, sticky="ew", padx=28, pady=(20, 8))
        hdr_left = ctk.CTkFrame(hdr, fg_color="transparent")
        hdr_left.pack(side="left")
        ctk.CTkLabel(
            hdr_left,
            text="连接与软件使用指南",
            font=_f(20, bold=True),
            text_color=C["text"],
        ).pack(anchor="w")
        ctk.CTkLabel(
            hdr_left,
            text="点击下方卡片即可展开或收起详细步骤",
            font=_f(12),
            text_color=C["muted"],
        ).pack(anchor="w", pady=(3, 0))

        ctk.CTkButton(
            hdr,
            text="打开网页完整说明",
            image=self._ico("external", 15, "on_primary_container"),
            compound="left",
            height=36,
            corner_radius=10,
            font=_f(12, bold=True),
            fg_color=C["primary_container"],
            hover_color=C["primary_container_hover"],
            text_color=C["on_primary_container"],
            command=self._open_guide_file,
        ).pack(side="right")

        scroll = ctk.CTkScrollableFrame(
            page,
            fg_color="transparent",
            scrollbar_button_color=C["scroll_thumb"],
            scrollbar_button_hover_color=C["scroll_hover"],
        )
        scroll.grid(row=1, column=0, sticky="nsew", padx=22, pady=(4, 16))
        scroll.grid_columnconfigure(0, weight=1)

        sections = [
            (
                "usb",
                "USB 数据线直连（推荐 1080P 60FPS）",
                "延迟最低 · 自动建链，无需输入命令",
                "1. 手机开启「设置 -> 开发者选项 -> USB 调试」，用数据线连接电脑并点允许。\n"
                "2. 手机打开 CameraPhone 点击「启动推流服务」。\n"
                "3. 电脑选择「USB 有线」并点击「一键连接」。",
                True,
            ),
            (
                "wifi",
                "无线 Wi-Fi 局域网连接",
                "同一 Wi-Fi 环境下无线免插线使用",
                "1. 确保手机与电脑接入同一个路由器 Wi-Fi。\n"
                "2. 手机启动服务后查看首页显示的局域网 IP。\n"
                "3. 电脑选择「无线 Wi-Fi」，填入 IP（默认端口 8888）并连接。",
                False,
            ),
            (
                "monitor",
                "OBS / 直播软件与会议软件选用",
                "统一选择设备：CameraPhone Virtual Camera",
                "• OBS Studio：来源 -> 添加 -> 视频采集设备 -> 选择 CameraPhone Virtual Camera（推荐 1920x1080 / 60 FPS / NV12）。\n"
                "• B站直播姬 / 抖音直播伴侣：添加摄像头 -> CameraPhone Virtual Camera。\n"
                "• 腾讯会议 / 钉钉会议 / 微信 / QQ：视频设置 -> 摄像头选择 CameraPhone Virtual Camera。",
                True,
            ),
            (
                "shield",
                "设备未显示在 OBS 列表中？",
                "通常因未写入 HKLM 系统注册表或未重启 OBS",
                "1. 前往「监控台」或「设置」页面点击「管理员修复」，在弹窗中同意 UAC 授权。\n"
                "2. 确认状态变为绿色的「系统级就绪 (HKLM)」。\n"
                "3. 完全退出并重新打开 OBS / 直播姬 / 会议软件即可识别。",
                False,
            ),
        ]

        for ico_name, title, sub, body_txt, expanded_init in sections:
            self._build_guide_accordion(scroll, ico_name, title, sub, body_txt, expanded_init)

    def _build_guide_accordion(
        self,
        parent,
        ico_name: str,
        title: str,
        subtitle: str,
        body_text: str,
        expanded: bool = False,
    ) -> None:
        card = self._card(parent)
        card.pack(fill="x", padx=4, pady=6)
        state = {"open": expanded}

        header = ctk.CTkFrame(card, fg_color="transparent", cursor="hand2")
        header.pack(fill="x", padx=16, pady=14)

        badge = ctk.CTkFrame(
            header,
            fg_color=C["primary_container"],
            corner_radius=11,
            width=38,
            height=38,
        )
        badge.pack(side="left", padx=(0, 12))
        badge.pack_propagate(False)
        ctk.CTkLabel(
            badge, text="", image=self._ico(ico_name, 19, "on_primary_container")
        ).place(relx=0.5, rely=0.5, anchor="center")

        txt = ctk.CTkFrame(header, fg_color="transparent")
        txt.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(
            txt,
            text=title,
            font=_f(13, bold=True),
            text_color=C["text"],
            anchor="w",
        ).pack(fill="x")
        ctk.CTkLabel(
            txt,
            text=subtitle,
            font=_f(11),
            text_color=C["muted"],
            anchor="w",
        ).pack(fill="x", pady=(1, 0))

        toggle_lbl = ctk.CTkLabel(
            header,
            text="收起" if expanded else "展开",
            font=_f(11, bold=True),
            text_color=C["primary"],
        )
        toggle_lbl.pack(side="right", padx=(8, 4))

        body = ctk.CTkFrame(card, fg_color=C["surface_tonal"], corner_radius=10)
        ctk.CTkLabel(
            body,
            text=body_text,
            font=_f(12),
            text_color=C["text"],
            justify="left",
            anchor="w",
            wraplength=920,
        ).pack(fill="x", padx=14, pady=12)
        if expanded:
            body.pack(fill="x", padx=16, pady=(0, 14))

        def toggle(_event=None) -> None:
            state["open"] = not state["open"]
            if state["open"]:
                body.pack(fill="x", padx=16, pady=(0, 14))
                toggle_lbl.configure(text="收起")
            else:
                body.pack_forget()
                toggle_lbl.configure(text="展开")

        for widget in (header, badge, txt, toggle_lbl):
            widget.bind("<Button-1>", toggle)

    def _wire_variable_traces(self) -> None:
        self.res_var.trace_add("write", lambda *_: self._push_settings_soon())
        self.fps_var.trace_add("write", lambda *_: self._push_settings_soon())
        self.codec_var.trace_add("write", lambda *_: self._on_codec_var_changed())
        self.bitrate_var.trace_add("write", lambda *_: self._push_settings_soon())

    # ------------------------------------------------------------------ Navigation & Animations
    def _layout_viewfinder_guides(self, cw: int, ch: int, visible: bool) -> None:
        if "_vf_guides" not in self.__dict__:
            return
        state = "normal" if visible and cw > 120 and ch > 120 else "hidden"
        m, arm = 22, 18
        coords = [
            (m, m, m + arm, m), (m, m, m, m + arm),
            (cw - m, m, cw - m - arm, m), (cw - m, m, cw - m, m + arm),
            (m, ch - m, m + arm, ch - m), (m, ch - m, m, ch - m - arm),
            (cw - m, ch - m, cw - m - arm, ch - m), (cw - m, ch - m, cw - m, ch - m - arm),
        ]
        for lid, pts in zip(self._vf_guides, coords):
            self.preview_canvas.coords(lid, *pts)
            self.preview_canvas.itemconfig(lid, state=state)

    def _on_preview_canvas_resize(self, event=None) -> None:
        try:
            cw = event.width if event else self.preview_canvas.winfo_width()
            ch = event.height if event else self.preview_canvas.winfo_height()
            cx, cy = max(1, cw // 2), max(1, ch // 2)
            self.preview_canvas.coords(self._preview_img_id, cx, cy)
            self.preview_canvas.coords(self._preview_msg_id, cx, cy)
            self._layout_viewfinder_guides(cw, ch, visible=not self._preview_has_image)
        except Exception:
            pass

    def _clear_preview_canvas(self, message: str = "") -> None:
        self.preview_photo = None
        try:
            self.preview_canvas.itemconfig(self._preview_img_id, image="")
            self.preview_canvas.itemconfig(self._preview_msg_id, text=message)
            cw = max(1, self.preview_canvas.winfo_width())
            ch = max(1, self.preview_canvas.winfo_height())
            self.preview_canvas.coords(self._preview_msg_id, cw // 2, ch // 2)
            self._layout_viewfinder_guides(cw, ch, visible=True)
        except Exception:
            pass

    def _select_tab(self, tab_id: str, animate: bool = True, force: bool = False) -> None:
        page = self._pages.get(tab_id)
        if page is None:
            return
        already = (tab_id == self._active_tab) and not force and bool(page.winfo_ismapped())
        self._active_tab = tab_id

        if not already:
            _set_win32_redraw(self._page_host, False)
            try:
                for tid, p in self._pages.items():
                    if tid != tab_id:
                        p.grid_remove()
                page.grid(row=1, column=0, sticky="nsew")
                self._page_host.update_idletasks()
            finally:
                _set_win32_redraw(self._page_host, True)

        icon_map = {"home": "videocam", "settings": "settings", "guide": "guide"}
        for tid, btn in self._nav_pills.items():
            active = tid == tab_id
            btn.configure(
                fg_color=C["primary_container"] if active else "transparent",
                hover_color=C["primary_container_hover"] if active else C["seg_hover"],
                image=self._ico(
                    icon_map[tid],
                    size=20,
                    key="on_primary_container" if active else "muted",
                ),
            )
            self._nav_labels[tid].configure(
                text_color=C["primary"] if active else C["muted"]
            )

        if animate and not already:
            self._animate_page_entrance()

    def _animate_page_entrance(self) -> None:
        """Sweep sleek 2px native canvas bar without triggering CTk widget redraws."""
        if self._page_anim_job is not None:
            try:
                self.after_cancel(self._page_anim_job)
            except Exception:
                pass
        w = max(self._anim_canvas.winfo_width(), 400)
        self._anim_canvas.itemconfig(self._anim_bar_id, fill=self._c("primary"))
        step = {"i": 0}
        total = 10

        def tick() -> None:
            step["i"] += 1
            p = step["i"] / total
            eased = 1.0 - (1.0 - p) ** 3
            self._anim_canvas.coords(self._anim_bar_id, 0, 0, int(w * eased), 2)
            if step["i"] < total:
                self._page_anim_job = self.after(16, tick)
            else:
                self._anim_canvas.coords(self._anim_bar_id, 0, 0, 0, 2)
                self._page_anim_job = None

        self._anim_canvas.coords(self._anim_bar_id, 0, 0, int(w * 0.08), 2)
        self._page_anim_job = self.after(16, tick)

    def _pump_animations(self) -> None:
        """Drive flicker-free Live dot pulsing (native Canvas oval) & connect spinner."""
        if not self.preview_running:
            return
        if self._active_tab == "home":
            if self.receiver.connected and self.receiver.measured_fps > 0.1:
                self._pulse_phase += 0.24
                t = 0.5 + 0.5 * math.sin(self._pulse_phase)
                col = _mix_hex("#FFFFFF", "#FECACA", t)
                if col != self._live_dot_color:
                    self._live_dot_color = col
                    self.live_dot.itemconfig(self._live_dot_oval, fill=col)
            elif self.receiver.connected:
                self._pulse_phase += 0.16
                t = 0.5 + 0.5 * math.sin(self._pulse_phase)
                col = _mix_hex("#059669", "#6EE7B7", t)
                if col != self._live_dot_color:
                    self._live_dot_color = col
                    self.live_dot.itemconfig(self._live_dot_oval, fill=col)

        if self._busy:
            self._connect_dot_step = (self._connect_dot_step + 1) % 4
            dots = "." * (self._connect_dot_step + 1)
            self.connect_btn.configure(text=f"正在连接{dots}")

        self.after(55, self._pump_animations)

    def _dismiss_toast(self) -> None:
        if self._toast_hide_job is not None:
            try:
                self.after_cancel(self._toast_hide_job)
            except Exception:
                pass
            self._toast_hide_job = None
        try:
            self._toast_frame.place_forget()
        except Exception:
            pass

    def _show_toast(
        self,
        message: str,
        duration_ms: int = 2400,
        tone: str = "success",
    ) -> None:
        """Context-aware studio notification card (OSD inside viewfinder on Home; header card elsewhere)."""
        self._dismiss_toast()
        on_home = self._active_tab == "home"
        if on_home:
            # Dark studio OSD card positioned neatly inside top-right of viewfinder (never covers HUD buttons)
            osd_tones = {
                "success": ("check", "#12382E", "#5EEAD4"),
                "info": ("info", "#113044", "#7DD3FC"),
                "warn": ("warning", "#35260C", "#FDE047"),
                "error": ("error", "#3B1518", "#FCA5A5"),
            }
            ico_name, badge_bg, ico_hex = osd_tones.get(tone, osd_tones["success"])
            self._toast_frame.configure(
                fg_color="#16211E",
                border_color="#293C36",
                bg_color=C["viewfinder"],
            )
            self._toast_badge.configure(fg_color=badge_bg)
            self._toast_icon.configure(image=mono_icon(ico_name, 14, ico_hex))
            self._toast_label.configure(text=message, text_color="#EDF5F2")
            self._toast_close_btn.configure(
                image=mono_icon("x", 13, "#8BA39B"),
                hover_color="#22322D",
            )
            self._toast_frame.place(relx=1.0, x=-34, y=82, anchor="ne")
        else:
            tone_map = {
                "success": ("check", C["primary_container"], "on_primary_container"),
                "info": ("info", C["info_bg"], "info_fg"),
                "warn": ("warning", C["warn_bg"], "warn_text"),
                "error": ("error", C["err_bg"], "err_text"),
            }
            ico_name, badge_bg, ico_key = tone_map.get(tone, tone_map["success"])
            self._toast_frame.configure(
                fg_color=C["toast_bg"],
                border_color=C["toast_border"],
                bg_color=C["bg"],
            )
            self._toast_badge.configure(fg_color=badge_bg)
            self._toast_icon.configure(image=self._ico(ico_name, 14, ico_key))
            self._toast_label.configure(text=message, text_color=C["toast_fg"])
            self._toast_close_btn.configure(
                image=self._ico("x", 13, "muted"),
                hover_color=C["surface_tonal"],
            )
            self._toast_frame.place(relx=1.0, x=-24, y=16, anchor="ne")
        self._toast_frame.lift()
        self._toast_hide_job = self.after(duration_ms, self._dismiss_toast)

    # ------------------------------------------------------------------ Theme & Prefs
    def _set_theme(self, mode: str) -> None:
        mode = "dark" if mode == "dark" else "light"
        if mode == self._theme_mode:
            return
        self._theme_mode = mode
        _set_win32_redraw(self, False)
        try:
            ctk.set_appearance_mode(mode)
            self._anim_canvas.configure(bg=self._c("bg"))
            self.preview_canvas.configure(bg=self._c("viewfinder"))
            if self.receiver.connected and self.receiver.measured_fps > 0.1:
                dot_bg = self._c("danger")
            elif self.receiver.connected:
                dot_bg = self._c("primary_container")
            else:
                dot_bg = self._c("idle_pill")
            self.live_dot.configure(bg=dot_bg)
            self._hud_cache.clear()
            self._live_dot_color = ""
            self.theme_rail_btn.configure(
                image=self._ico("moon" if mode == "light" else "sun", size=19, key="text")
            )
            self.theme_rail_lbl.configure(text="浅色" if mode == "light" else "深色")
            if "theme_var" in self.__dict__:
                self.theme_var.set("深色模式" if mode == "dark" else "浅色模式（推荐）")
            self._select_tab(self._active_tab, animate=False, force=True)
            self._sync_quick_toggle_styles()
            self.update_idletasks()
        finally:
            _set_win32_redraw(self, True)
        self.settings.theme_mode = mode
        try:
            save_settings(self.settings)
        except Exception:
            pass
        self._show_toast("已切换为浅色主题" if mode == "light" else "已切换为深色主题")

    def _toggle_theme(self) -> None:
        self._set_theme("dark" if self._theme_mode == "light" else "light")

    def _on_theme_seg_changed(self, value: str) -> None:
        self._set_theme("dark" if "深色" in value else "light")

    def _close_label_from(self, code: str) -> str:
        for lbl, c in CLOSE_ACTION_CHOICES:
            if c == code:
                return lbl
        return CLOSE_ACTION_CHOICES[0][0]

    def _selected_close_action(self) -> str:
        if "close_action_var" in self.__dict__:
            raw = self.__dict__["close_action_var"].get()
            for lbl, c in CLOSE_ACTION_CHOICES:
                if raw == lbl:
                    return c
        return getattr(self.settings, "close_action", "ask")

    def _on_preview_hz_changed(self, value: str) -> None:
        try:
            hz = int(value)
            if hz in PREVIEW_HZ_CHOICES:
                self._preview_hz = hz
                self.settings.preview_hz = hz
                save_settings(self.settings)
                self._show_toast(f"预览刷新率上限已设为 {hz} Hz")
        except Exception:
            pass

    def _on_app_pref_changed(self, _val=None) -> None:
        self.settings = self._collect()
        try:
            save_settings(self.settings)
        except Exception:
            pass
        self._show_toast("偏好设置已保存")

    def _reset_defaults(self) -> None:
        defaults = AppSettings()
        self._applying_remote_settings = True
        try:
            self.res_var.set(self._res_label_from(defaults.width, defaults.height))
            self.fps_var.set(str(defaults.fps))
            self.camera_var.set(self._camera_label_from(defaults.camera))
            self.codec_var.set(self._codec_label_from(defaults.codec))
            self.bitrate_var.set(str(defaults.bitrate_kbps))
            self.quality_slider.set(defaults.jpeg_quality)
            self._on_quality(defaults.jpeg_quality)
            self.auto_adapt_var.set(defaults.auto_adapt)
            self.auto_vcam_var.set(defaults.auto_start_virtual_cam)
            self.hide_preview_var.set(defaults.hide_preview)
            self.phone_mirror_var.set(defaults.mirror)
            self.flash_var.set(defaults.flash)
            self.view_mirror_var.set(defaults.view_mirror)
            self._mirror = defaults.view_mirror
            self._rotation = defaults.view_rotation
            self.rotation_seg.set(self._rotation)
            self.preview_hz_var.set(str(defaults.preview_hz))
            self._preview_hz = defaults.preview_hz
            self.close_action_var.set(self._close_label_from(defaults.close_action))
            self.auto_connect_var.set(defaults.auto_connect_on_launch)
            self._set_theme(defaults.theme_mode)
        finally:
            self._applying_remote_settings = False
        self._update_codec_ui()
        self._sync_quick_toggle_styles()
        self.settings = self._collect()
        save_settings(self.settings)
        if self.receiver.connected:
            self._push_settings_now()
        self._show_toast("已恢复默认设置")

    # ------------------------------------------------------------------ Quick Toggles
    def _sync_quick_toggle_styles(self) -> None:
        if "quick_mirror_btn" not in self.__dict__:
            return
        mir_on = bool(self.view_mirror_var.get())
        self.quick_mirror_btn.configure(
            fg_color=C["primary_container"] if mir_on else C["surface_tonal"],
            hover_color=C["primary_container_hover"] if mir_on else C["seg_hover"],
            text_color=C["on_primary_container"] if mir_on else C["text"],
            image=self._ico("flip", 15, "on_primary_container" if mir_on else "text"),
        )
        self.quick_rotate_btn.configure(text=f"旋转 {self._rotation}°")
        if hasattr(self, "rotation_seg"):
            self.rotation_seg.set(self._rotation)

        fl_on = bool(self.flash_var.get())
        self.quick_flash_btn.configure(
            fg_color=C["primary_container"] if fl_on else C["surface_tonal"],
            hover_color=C["primary_container_hover"] if fl_on else C["seg_hover"],
            text_color=C["on_primary_container"] if fl_on else C["text"],
            image=self._ico("flash_on" if fl_on else "flash_off", 15, "on_primary_container" if fl_on else "text"),
        )

        hide_on = bool(self.hide_preview_var.get())
        self.quick_hide_btn.configure(
            text="显示预览" if hide_on else "隐藏预览",
            fg_color=C["primary_container"] if hide_on else C["surface_tonal"],
            hover_color=C["primary_container_hover"] if hide_on else C["seg_hover"],
            text_color=C["on_primary_container"] if hide_on else C["text"],
            image=self._ico("eye_off" if hide_on else "eye", 15, "on_primary_container" if hide_on else "text"),
        )

    def _toggle_mirror_quick(self) -> None:
        self.view_mirror_var.set(not bool(self.view_mirror_var.get()))
        self._on_mirror_toggled()
        self._sync_quick_toggle_styles()
        self._show_toast("已开启水平镜像" if self._mirror else "已关闭水平镜像")

    def _cycle_rotation_quick(self) -> None:
        idx = ROTATION_CHOICES.index(self._rotation) if self._rotation in ROTATION_CHOICES else 0
        nxt = ROTATION_CHOICES[(idx + 1) % len(ROTATION_CHOICES)]
        self._on_rotation_changed(nxt)
        self._sync_quick_toggle_styles()
        self._show_toast(f"画面已旋转至 {nxt}°")

    def _toggle_flash_quick(self) -> None:
        nxt = not bool(self.flash_var.get())
        self.flash_var.set(nxt)
        self._sync_quick_toggle_styles()
        self._push_settings_soon(delay_ms=40)
        self._show_toast("已请求手机开启补光灯" if nxt else "已关闭手机补光灯")

    def _toggle_hide_preview_quick(self) -> None:
        self.hide_preview_var.set(not bool(self.hide_preview_var.get()))
        self._on_hide_preview_toggled()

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
        self._sync_quick_toggle_styles()
        self._show_toast("已隐藏预览画面（虚拟摄像头仍在输出）" if hide else "已恢复预览画面")

    def _set_preview_visible(self, visible: bool) -> None:
        if not visible:
            self._clear_preview_canvas("预览已隐藏（虚拟摄像头正在全速输出）")
            self._empty_card.place_forget()
            self._preview_has_image = False
        else:
            if not self.receiver.connected:
                self._clear_preview_canvas("")
                self._empty_card.place(relx=0.5, rely=0.5, anchor="center")
        self.hide_preview_var.set(not visible)

    def _update_codec_ui(self) -> None:
        codec = self._selected_codec()
        if codec == "MJPEG":
            self._bitrate_frame.pack_forget()
            self._jpeg_frame.pack(fill="x", pady=(0, 8))
        else:
            self._jpeg_frame.pack_forget()
            self._bitrate_frame.pack(fill="x", pady=(0, 8))

    def _on_codec_var_changed(self) -> None:
        self._update_codec_ui()
        self._push_settings_soon()

    # ------------------------------------------------------------------ Resolution & Config Helpers
    def _res_label_from(self, w: int, h: int) -> str:
        """Nearest listed resolution; the phone reports sizes we cannot name."""
        for label, rw, rh in RESOLUTIONS:
            if rw == w and rh == h:
                return label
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
        w = getattr(self.receiver, "stream_width", 0)
        h = getattr(self.receiver, "stream_height", 0)
        if w and h:
            return int(w), int(h)
        return self._selected_res()

    def _camera_label_from(self, camera: str) -> str:
        target = (camera or "BACK").upper()
        for label, code in CAMERA_CHOICES:
            if code == target:
                return label
        return CAMERA_CHOICES[0][0]

    def _selected_camera(self) -> str:
        raw = str(self.camera_var.get() or "BACK").strip()
        for label, code in CAMERA_CHOICES:
            if raw == label or raw.upper() == code:
                return code
        return "BACK"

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
            return 16000

    def _on_quality(self, value) -> None:
        w, h = self._selected_res()
        try:
            fps = int(float(self.fps_var.get()))
        except ValueError:
            fps = 30
        est = int((w * h * fps * (0.04 + (float(value) / 100.0) * 0.20)) / 1000)
        self.quality_label.configure(text=f"JPEG 画质 {int(value)} · 约 {est} kbps")

    def _on_quality_changed(self, value) -> None:
        self._on_quality(value)
        self._push_settings_soon()

    def _push_settings_soon(self, delay_ms: int = 220) -> None:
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
            f"已同步 {settings.width}x{settings.height}@{settings.fps} {settings.codec}"
        )
        if self.vcam.enabled:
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
            w = int(data.get("width", 1920))
            h = int(data.get("height", 1080))
            fps = int(data.get("fps", 60))
            camera = str(data.get("camera", "BACK")).upper()
            quality = max(30, min(95, int(data.get("jpeg_quality", 80))))
            self.res_var.set(self._res_label_from(w, h))
            self.fps_var.set(str(fps))
            if camera in ("BACK", "FRONT"):
                self.camera_var.set(self._camera_label_from(camera))
            self.quality_slider.set(quality)
            self._on_quality(quality)
            if "auto_adapt" in data:
                self.auto_adapt_var.set(bool(data.get("auto_adapt", True)))
            if "codec" in data:
                self.codec_var.set(self._codec_label_from(str(data.get("codec"))))
                self._update_codec_ui()
            if "bitrate_kbps" in data:
                self.bitrate_var.set(str(int(data.get("bitrate_kbps", 16000))))
            if "mirror" in data:
                self.settings.mirror = bool(data.get("mirror", False))
                if "phone_mirror_var" in self.__dict__:
                    self.phone_mirror_var.set(self.settings.mirror)
            if "flash" in data:
                self.settings.flash = bool(data.get("flash", False))
                if "flash_var" in self.__dict__:
                    self.flash_var.set(self.settings.flash)
            self.settings = self._collect()
            save_settings(self.settings)
            self._sync_quick_toggle_styles()
            self._set_status(f"已同步手机配置 {w}x{h}@{fps}")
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
            self.hint_label.configure(text="数据线直连手机，点击上方连接自动建链")
            if not self.receiver.connected:
                self.connect_btn.configure(
                    text="一键连接（USB）",
                    image=mono_icon("usb", 16, "#FFFFFF"),
                )
        else:
            self.ip_frame.pack(fill="x", before=self.connect_btn)
            self.hint_label.configure(text="填入手机首页显示的 IP、端口与 6 位配对码")
            if not self.receiver.connected:
                self.connect_btn.configure(
                    text="一键连接（无线）",
                    image=mono_icon("wifi", 16, "#FFFFFF"),
                )
        self.after_idle(self._refresh_home_scroll)

    def _refresh_home_scroll(self) -> None:
        sf = self.__dict__.get("_home_scroll")
        if sf is None:
            return
        try:
            self.update_idletasks()
            canvas = getattr(sf, "_parent_canvas", None)
            if canvas is not None:
                bbox = canvas.bbox("all")
                if bbox is not None:
                    canvas.configure(scrollregion=bbox)
                    if bbox[3] - bbox[1] <= canvas.winfo_height():
                        canvas.yview_moveto(0.0)
        except Exception:
            pass

    def _apply_settings(self) -> None:
        self.host_entry.delete(0, "end")
        self.host_entry.insert(0, self.settings.host if self.settings.host != "127.0.0.1" else "")
        self.port_entry.delete(0, "end")
        self.port_entry.insert(0, str(self.settings.port))
        if "pin_entry" in self.__dict__:
            self.pin_entry.delete(0, "end")
            self.pin_entry.insert(0, getattr(self.settings, "wifi_pin", ""))
        self.quality_slider.set(self.settings.jpeg_quality)
        self._on_quality(self.settings.jpeg_quality)
        self._update_mode_ui()
        self._update_codec_ui()
        self._sync_quick_toggle_styles()
        if getattr(self.settings, "hide_preview", False):
            self._set_preview_visible(False)

    def _collect(self) -> AppSettings:
        """Read settings safely (also supports uninitialized __new__ test stubs)."""
        d = self.__dict__
        w, h = self._selected_res()
        try:
            port = int(self.port_entry.get().strip() or "8888")
        except ValueError:
            port = 8888
        host = self.host_entry.get().strip() or "127.0.0.1"
        raw = self.mode_map.get(self.mode_var.get(), "USB")

        hide_preview = (
            bool(d["hide_preview_var"].get())
            if "hide_preview_var" in d
            else bool(getattr(self.settings, "hide_preview", False))
        )
        phone_mirror = (
            bool(d["phone_mirror_var"].get())
            if "phone_mirror_var" in d
            else bool(getattr(self.settings, "mirror", False))
        )
        flash = (
            bool(d["flash_var"].get())
            if "flash_var" in d
            else bool(getattr(self.settings, "flash", False))
        )
        auto_connect = (
            bool(d["auto_connect_var"].get())
            if "auto_connect_var" in d
            else bool(getattr(self.settings, "auto_connect_on_launch", False))
        )
        preview_hz = (
            int(d["preview_hz_var"].get())
            if "preview_hz_var" in d
            else int(getattr(self.settings, "preview_hz", 30))
        )
        close_action = (
            self._selected_close_action()
            if "close_action_var" in d
            else str(getattr(self.settings, "close_action", "ask"))
        )
        theme_mode = str(d.get("_theme_mode", getattr(self.settings, "theme_mode", "light")))
        wifi_pin = (
            (d["pin_entry"].get() or "").strip()[:12]
            if "pin_entry" in d
            else str(getattr(self.settings, "wifi_pin", ""))
        )

        return AppSettings(
            host=host,
            port=port,
            width=w,
            height=h,
            fps=int(self.fps_var.get()),
            camera=self._selected_camera(),
            jpeg_quality=int(self.quality_slider.get()),
            last_connection_mode="usb" if raw == "USB" else "wifi",
            auto_start_virtual_cam=bool(self.auto_vcam_var.get()),
            auto_adapt=bool(self.auto_adapt_var.get()),
            codec=self._selected_codec(),
            bitrate_kbps=self._selected_bitrate(),
            view_rotation=self._rotation,
            view_mirror=bool(self._mirror),
            hide_preview=hide_preview,
            minimize_on_close=close_action != "quit",
            close_action=close_action,
            auto_connect_on_launch=auto_connect,
            preview_hz=preview_hz,
            mirror=phone_mirror,
            flash=flash,
            theme_mode=theme_mode,
            wifi_pin=wifi_pin,
        )

    # ------------------------------------------------------------------ VCam Registration Status
    def _bootstrap_vcam(self) -> None:
        def worker():
            ok, msg = self.vcam.ensure_registered()
            st = self.vcam.check_registration_status()
            self._ui_put(("vcam_status", st))
            if ok and st.get("hklm_ok"):
                self._ui_put(("vcam_ready", "系统级虚拟摄像头已就绪 · 等待连接"))
            elif ok:
                self._ui_put(("vcam_ready", "虚拟摄像头已就绪 · 如 OBS 未识别请点「管理员修复」"))
            else:
                self._ui_put(("vcam_fail", msg))

        threading.Thread(target=worker, daemon=True, name="vcamBoot").start()

    def _recheck_vcam_status(self) -> None:
        st = self.vcam.check_registration_status()
        self._apply_vcam_reg_status(st)
        self._show_toast("已刷新虚拟摄像头系统状态")

    def _apply_vcam_reg_status(self, st: dict) -> None:
        self._vcam_status_dict = st
        if "vcam_reg_pill" not in self.__dict__:
            return
        if not st.get("dll_loadable"):
            self.vcam_reg_pill.configure(fg_color=C["err_bg"], border_color=C["err_border"])
            self.vcam_reg_icon.configure(image=self._ico("error", 15, "err_text"))
            self.vcam_reg_label.configure(
                text=st.get("load_msg", "组件加载异常"),
                text_color=C["err_text"],
            )
            self.repair_btn.configure(
                fg_color=C["danger"], text_color="#FFFFFF", border_width=0,
                image=mono_icon("shield", 14, "#FFFFFF"),
            )
        elif st.get("hklm_ok"):
            self.vcam_reg_pill.configure(
                fg_color=C["surface_tonal"], border_color=C["outline"]
            )
            self.vcam_reg_icon.configure(
                image=self._ico("check_circle", 15, "primary")
            )
            self.vcam_reg_label.configure(
                text="系统级就绪 (HKLM) · OBS / 直播 / 会议通用",
                text_color=C["text"],
            )
            self.repair_btn.configure(
                fg_color="transparent",
                text_color=C["text"],
                border_width=1,
                image=self._ico("shield", 14, "text"),
            )
        elif st.get("hkcu_ok"):
            self.vcam_reg_pill.configure(fg_color=C["warn_bg"], border_color=C["warn_border"])
            self.vcam_reg_icon.configure(image=self._ico("warning", 15, "warn_text"))
            self.vcam_reg_label.configure(
                text="仅当前用户 (HKCU) · 若 OBS 未显示请修复",
                text_color=C["warn_text"],
            )
            self.repair_btn.configure(
                fg_color=C["warn_border"],
                text_color="#1A1200",
                border_width=0,
                image=mono_icon("shield", 14, "#1A1200"),
            )
        else:
            self.vcam_reg_pill.configure(fg_color=C["err_bg"], border_color=C["err_border"])
            self.vcam_reg_icon.configure(image=self._ico("error", 15, "err_text"))
            self.vcam_reg_label.configure(
                text="未注册虚拟摄像头 · 请点「管理员修复」",
                text_color=C["err_text"],
            )
            self.repair_btn.configure(
                fg_color=C["danger"],
                text_color="#FFFFFF",
                border_width=0,
                image=mono_icon("shield", 14, "#FFFFFF"),
            )

        if "settings_vcam_detail" in self.__dict__:
            detail_lines = [
                f"系统级注册 (HKLM)：{'已就绪' if st.get('hklm_ok') else '未同步'}",
                f"用户级注册 (HKCU)：{'已就绪' if st.get('hkcu_ok') else '未注册'}",
                f"纯净加载校验：{st.get('load_msg', '--')}",
                f"组件路径：{st.get('dll_path') or '未找到'}",
            ]
            self.settings_vcam_detail.configure(text="\n".join(detail_lines))

    # ------------------------------------------------------------------ Connection Flow
    def _ui_put(self, item: tuple) -> None:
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

    def _set_status(self, text: str, tone: str = "normal") -> None:
        self.status_label.configure(text=text)
        connected = bool(getattr(self.receiver, "connected", False))
        if tone == "error":
            self.status_pill.configure(
                fg_color=C["err_bg"], border_width=1, border_color=C["err_border"]
            )
            self.status_label.configure(text_color=C["err_text"])
            self.status_icon_lbl.configure(image=self._ico("error", 14, "err_text"))
        elif connected:
            self.status_pill.configure(
                fg_color=C["primary_container"], border_width=0, border_color=C["primary"]
            )
            self.status_label.configure(text_color=C["on_primary_container"])
            self.status_icon_lbl.configure(
                image=self._ico("check_circle", 14, "on_primary_container")
            )
        else:
            self.status_pill.configure(
                fg_color=C["surface_tonal"], border_width=0, border_color=C["outline"]
            )
            self.status_label.configure(text_color=C["muted"])
            self.status_icon_lbl.configure(image=self._ico("info", 14, "muted"))

    def _set_busy(self, busy: bool, btn_text: Optional[str] = None) -> None:
        self._busy = busy
        self.connect_btn.configure(state="disabled" if busy else "normal")
        if btn_text:
            self.connect_btn.configure(text=btn_text)

    def _set_connect_btn_connected(self, connected: bool) -> None:
        if connected:
            self.connect_btn.configure(
                text="断开连接",
                image=mono_icon("unplug", 16, "#FFFFFF"),
                fg_color=C["danger"],
                hover_color=C["danger_hover"],
                text_color="#FFFFFF",
            )
        else:
            self.connect_btn.configure(
                fg_color=C["primary"],
                hover_color=C["primary_hover"],
                text_color=C["on_primary"],
            )
            self._update_mode_ui()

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
        def runner() -> None:
            try:
                worker(settings)
            except Exception as exc:  # noqa: BLE001
                self._ui_put(("connect_fail", f"连接出错：{exc}"))

        threading.Thread(target=runner, daemon=True).start()

    def _connect_usb_worker(self, settings: AppSettings) -> None:
        self._ui_put(("status", "正在查找 USB 手机设备…"))
        adb = usb_helper.find_adb()
        if not adb:
            self._ui_put(("connect_fail", "未检测到 adb 工具，请安装手机驱动或改用 Wi-Fi"))
            return
        ok, detail = usb_helper.ensure_adb_server()
        if not ok:
            self._ui_put(("connect_fail", str(detail)))
            return
        self._last_device = detail
        self._ui_put(("status", f"已识别手机，正在建立 USB 通道…"))
        ok, msg, host_port = usb_helper.forward_port(settings.port, device_port=settings.port)
        if not ok:
            self._ui_put(("connect_fail", f"USB 通道建立失败：{msg}"))
            return
        self._ui_put(("status", "正在拉取实时视频流…"))
        self._do_tcp_connect("127.0.0.1", settings, host_port=host_port, via_usb=True)

    def _connect_wifi_worker(self, settings: AppSettings) -> None:
        host = (self.host_entry.get() or "").strip()
        if not host:
            self._ui_put(("connect_fail", "请先输入手机首页显示的 IP 地址"))
            return
        self._ui_put(("status", f"正在连接 {host}:{settings.port}…"))
        self._do_tcp_connect(host, settings)

    def _do_tcp_connect(
        self,
        host: str,
        settings: AppSettings,
        host_port: Optional[int] = None,
        via_usb: bool = False,
    ) -> None:
        port = host_port if host_port is not None else settings.port
        bitrate = settings.bitrate_kbps
        if settings.codec.upper() == "H264":
            floor = USB_H264_BITRATE_FLOOR_KBPS if via_usb else WIFI_H264_BITRATE_FLOOR_KBPS
            if bitrate < floor:
                bitrate = floor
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
                pairing_pin="" if via_usb else getattr(settings, "wifi_pin", ""),
            )
            self._ui_put(("connect_ok", settings))
        except Exception as exc:  # noqa: BLE001
            text = str(exc)
            if "refused" in text.lower() or "timed out" in text.lower() or "10061" in text:
                if via_usb:
                    text = f"手机 {settings.port} 端口未启动：请先在手机 App 点「启动推流服务」"
                else:
                    text = f"无法连接 {host}:{port}：请确认手机服务已启动且同一 Wi-Fi"
            self._ui_put(("connect_fail", text))

    def _disconnect(self) -> None:
        self.receiver.send_stop()
        self.receiver.disconnect()
        with self._vcam_op_lock:
            self.vcam.stop()
        self._last_frame = None
        self._pending_preview = None
        self._latest_raw = None
        self._published_raw = None
        self._set_connect_btn_connected(False)
        self._update_vcam_btn()
        self._set_status("已断开连接")
        if not self.hide_preview_var.get():
            self._clear_preview_canvas("")
            self._empty_card.place(relx=0.5, rely=0.5, anchor="center")
            self._preview_has_image = False

    # ------------------------------------------------------------------ Transform & Video Pipeline
    def _rotation_degrees(self) -> int:
        try:
            return int(self._rotation) % 360
        except (TypeError, ValueError):
            return 0

    def _transform_active(self) -> bool:
        return self._mirror or self._rotation_degrees() != 0

    def _apply_transform(self, image: Image.Image) -> Image.Image:
        angle = self._rotation_degrees()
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
        return self._apply_transform(image)

    def _rotated_size(self, width: int, height: int) -> tuple[int, int]:
        return (height, width) if self._rotation_degrees() % 180 else (width, height)

    def _on_rotation_changed(self, value: str) -> None:
        self._rotation = value
        self._refresh_transform()
        self._sync_quick_toggle_styles()

    def _on_mirror_toggled(self) -> None:
        self._mirror = bool(self.view_mirror_var.get())
        self._refresh_transform()
        self._sync_quick_toggle_styles()

    def _vcam_target_size(self) -> tuple[int, int]:
        return self._rotated_size(*self._stream_res())

    def _refresh_transform(self) -> None:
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
        self._vcam_resync_tried = None
        self._resync_vcam(target)

    def _publish_nv12(self, nv12: bytes, width: int, height: int) -> None:
        if not self.vcam.enabled:
            return
        angle = self._rotation_degrees()
        mir = self._mirror
        out_nv12, tw, th = nv12, width, height
        if angle != 0 or mir:
            res = transform_nv12(nv12, width, height, angle, mir)
            if res is not None:
                out_nv12, tw, th = res
            else:
                rgb = nv12_to_rgb24_resize(nv12, width, height, width, height, 0, False)
                if rgb is not None:
                    self._publish_image(Image.frombytes("RGB", (width, height), rgb))
                return
        if (tw, th) != self.vcam.size:
            self._ui_put(("resync_vcam", (tw, th)))
            if not self.vcam.send_nv12(out_nv12, tw, th):
                return
            return
        try:
            self.vcam.send_nv12(out_nv12, tw, th)
        except Exception:
            pass

    def _publish_raw(self, bgr: bytes, width: int, height: int) -> None:
        if not self.vcam.enabled:
            return
        if not self._transform_active():
            try:
                if self.vcam.send_bgr(bgr, width, height):
                    return
            except Exception:
                return
            self._ui_put(("resync_vcam", (width, height)))
        try:
            image = Image.frombytes("RGB", (width, height), bgr, "raw", "BGR")
        except Exception:
            return
        self._publish_image(image)

    def _publish_image(self, image: Image.Image) -> None:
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
        self._pending_preview = image
        self._last_frame_ts = time.time()
        self._publish_image(image)

    def _on_mjpeg_frame(self, jpeg_bytes: bytes, width: int, height: int) -> None:
        """Latest-only non-blocking MJPEG handoff: keeps TCP drained, <1-frame latency."""
        self._last_frame_ts = time.time()
        self._latest_raw = ("mjpeg", jpeg_bytes, width, height)
        self._raw_ready.set()

    def _on_nv12_frame(self, nv12: bytes, width: int, height: int) -> None:
        self._pending_preview = ("nv12", nv12, width, height)
        self._last_frame_ts = time.time()
        self._latest_raw = ("nv12", nv12, width, height)
        self._raw_ready.set()

    def _on_raw_frame(self, bgr: bytes, width: int, height: int) -> None:
        self._pending_preview = (bgr, width, height)
        self._last_frame_ts = time.time()
        self._latest_raw = (bgr, width, height)
        self._raw_ready.set()

    def _publish_loop(self) -> None:
        last_report = 0.0
        while self.preview_running:
            self._raw_ready.wait(0.05)
            self._raw_ready.clear()
            frame = self._latest_raw
            if frame is None or frame is self._published_raw:
                continue
            self._published_raw = frame
            try:
                if len(frame) == 4 and frame[0] == "nv12":
                    self._publish_nv12(frame[1], frame[2], frame[3])
                elif len(frame) == 4 and frame[0] == "mjpeg":
                    t0 = time.perf_counter()
                    im = Image.open(io.BytesIO(frame[1]))
                    if im.width <= 0 or im.height <= 0 or im.width > 4096 or im.height > 4096:
                        continue
                    im.load()
                    rgb = im if im.mode == "RGB" else im.convert("RGB")
                    dec_ms = (time.perf_counter() - t0) * 1000.0
                    self.receiver.record_mjpeg_decoded(dec_ms)
                    self._pending_preview = rgb
                    self._publish_image(rgb)
                else:
                    self._publish_raw(*frame)
            except Exception:
                pass
            if self._raw_ready.is_set():
                now = time.time()
                if now - last_report > 5.0:
                    last_report = now
                    self._ui_put(("status", "虚拟摄像头已自动追帧至最新画面"))

    def _build_preview_display(self, pending, max_w: int, max_h: int) -> Optional[Image.Image]:
        if isinstance(pending, tuple) and len(pending) == 4 and pending[0] == "nv12":
            _, nv12, sw, sh = pending
            rw, rh = self._rotated_size(sw, sh)
            scale = min(max_w / max(rw, 1), max_h / max(rh, 1), 1.0)
            dw = max(2, int(rw * scale))
            dh = max(2, int(rh * scale))
            rgb = nv12_to_rgb24_resize(
                nv12, sw, sh, dw, dh, self._rotation_degrees(), self._mirror
            )
            if rgb is not None:
                return Image.frombytes("RGB", (dw, dh), rgb)
            return None

        if isinstance(pending, Image.Image):
            image = self._frame_for_display_and_vcam(pending)
        else:
            bgr, width, height = pending
            try:
                image = Image.frombytes("RGB", (width, height), bgr, "raw", "BGR")
                image = self._frame_for_display_and_vcam(image)
            except Exception:
                return None
        scale = min(max_w / max(image.width, 1), max_h / max(image.height, 1), 1.0)
        return image.resize(
            (max(2, int(image.width * scale)), max(2, int(image.height * scale))),
            Image.Resampling.BILINEAR,
        )

    def _pump_preview(self) -> None:
        if not self.preview_running:
            return
        pending = self._pending_preview
        self._pending_preview = None

        now = time.time()
        hide = bool(self.hide_preview_var.get())
        hz = max(10, min(60, int(self._preview_hz)))
        if (
            self._active_tab == "home"
            and not hide
            and pending is not None
            and self.receiver.connected
            and now - self._last_preview_build >= 1.0 / hz
        ):
            self._last_preview_build = now
            cw = self.preview_canvas.winfo_width()
            ch = self.preview_canvas.winfo_height()
            max_w = max(cw - 8, 420)
            max_h = max(ch - 8, 260)
            display = self._build_preview_display(pending, max_w, max_h)
            if display is not None:
                if not self._preview_has_image:
                    self._empty_card.place_forget()
                    self.preview_canvas.itemconfig(self._preview_msg_id, text="")
                    self._layout_viewfinder_guides(cw, ch, visible=False)
                    self._preview_has_image = True
                # Reuse existing Tk PhotoImage in-place when dimensions match (eliminates 60Hz GDI churn)
                reused = False
                if self.preview_photo is not None:
                    try:
                        if (self.preview_photo.width(), self.preview_photo.height()) == display.size:
                            self.preview_photo.paste(display)
                            reused = True
                    except Exception:
                        reused = False
                if not reused:
                    self.preview_photo = ImageTk.PhotoImage(image=display)
                    self.preview_canvas.itemconfig(self._preview_img_id, image=self.preview_photo)
                self.preview_canvas.coords(
                    self._preview_img_id, max(1, cw // 2), max(1, ch // 2)
                )

        # State-diffed HUD updates: zero redundant CTk .configure() redraws at 35Hz!
        cache = self._hud_cache
        if self.receiver.connected and self.receiver.measured_fps > 0.1:
            w = self.receiver.stream_width or self._selected_res()[0]
            h = self.receiver.stream_height or self._selected_res()[1]
            fps = self.receiver.measured_fps
            rtt = self.receiver.measured_rtt_ms
            dec = self.receiver.measured_decode_ms
            mbps = self.receiver.measured_bitrate_mbps
            codec = getattr(self.receiver, "active_codec", "") or "H264"
            parts = [f"{w}x{h}", f"{fps:.1f} FPS"]
            if rtt > 0 or dec > 0:
                total_lat = (rtt * 0.5) + dec
                detail = []
                if rtt > 0:
                    detail.append(f"网络 {rtt * 0.5:.0f}ms")
                if dec > 0:
                    detail.append(f"解码 {dec:.0f}ms")
                parts.append(f"延迟 {total_lat:.0f}ms ({' + '.join(detail)})")
            if mbps > 0.05:
                parts.append(f"{mbps:.1f} Mbps")
            parts.append("H.264 NV12" if codec == "H264" else "MJPEG 实时")
            fps_text = "  ·  ".join(parts)
            live_mode = "live"
            live_text = f"LIVE  {fps:.0f} FPS"
        elif self.receiver.connected:
            fps_text = "已连接 · 等待首帧画面…"
            live_mode = "connected"
            live_text = "已连接"
        else:
            fps_text = "待机中 · 等待视频流"
            live_mode = "idle"
            live_text = "待机"

        if cache.get("fps_text") != fps_text:
            cache["fps_text"] = fps_text
            self.fps_label.configure(text=fps_text)

        if cache.get("live_mode") != live_mode:
            cache["live_mode"] = live_mode
            if live_mode == "live":
                self.live_pill_frame.configure(fg_color=C["danger"], border_color=C["danger"])
                self.live_dot.configure(bg=self._c("danger"))
                self.live_pill.configure(text_color="#FFFFFF")
            elif live_mode == "connected":
                self.live_pill_frame.configure(
                    fg_color=C["primary_container"], border_color=C["primary_container"]
                )
                self.live_dot.configure(bg=self._c("primary_container"))
                self.live_pill.configure(text_color=C["on_primary_container"])
            else:
                self.live_pill_frame.configure(fg_color=C["idle_pill"], border_color=C["outline"])
                self.live_dot.configure(bg=self._c("idle_pill"))
                self.live_dot.itemconfig(self._live_dot_oval, fill=self._c("muted"))
                self._live_dot_color = self._c("muted")
                self.live_pill.configure(text_color=C["idle_text"])

        if cache.get("live_text") != live_text:
            cache["live_text"] = live_text
            self.live_pill.configure(text=live_text)

        if self.vcam.enabled:
            vw, vh = self.vcam.size
            vfmt = self.vcam.active_format
            vcam_key = ("on", vfmt)
            vcam_telem = f"虚拟摄像头：{vw}x{vh} {vfmt} 直通"
        else:
            vcam_key = ("off", "")
            vcam_telem = "虚拟摄像头：未开启"

        if cache.get("vcam_key") != vcam_key:
            cache["vcam_key"] = vcam_key
            if vcam_key[0] == "on":
                self.vcam_pill_frame.configure(
                    fg_color=C["primary_container"], border_color=C["primary_container"]
                )
                self.vcam_pill_icon.configure(
                    image=self._ico("monitor", 13, "on_primary_container")
                )
                self.vcam_live_pill.configure(
                    text=f"VCam 输出中 · {vcam_key[1]}",
                    text_color=C["on_primary_container"],
                )
            else:
                self.vcam_pill_frame.configure(
                    fg_color=C["surface_tonal"], border_color=C["outline"]
                )
                self.vcam_pill_icon.configure(image=self._ico("monitor", 13, "muted"))
                self.vcam_live_pill.configure(
                    text="VCam 未开启",
                    text_color=C["muted"],
                )

        if cache.get("vcam_telem") != vcam_telem:
            cache["vcam_telem"] = vcam_telem
            self.vcam_telemetry_label.configure(text=vcam_telem)

        self.after(28, self._pump_preview)

    def _pump_ui(self) -> None:
        try:
            while True:
                kind, payload = self.ui_queue.get_nowait()
                if kind == "status":
                    self._set_status(str(payload))
                elif kind == "vcam_status":
                    if isinstance(payload, dict):
                        self._apply_vcam_reg_status(payload)
                elif kind == "connected":
                    device = payload.get("device", "手机") if isinstance(payload, dict) else "手机"
                    self.device_label.configure(text=device)
                    self.device_box.pack(side="left", padx=(12, 0))
                    self._set_status(f"已连接 {device}")
                elif kind == "disconnected":
                    self._set_busy(False)
                    self._set_connect_btn_connected(False)
                    self.device_box.pack_forget()
                    self.device_label.configure(text="")
                    self._set_status("已断开")
                    with self._vcam_op_lock:
                        self.vcam.stop()
                    self._update_vcam_btn()
                    self._last_frame = None
                    self._pending_preview = None
                    self._latest_raw = None
                    self._published_raw = None
                    if not self.hide_preview_var.get():
                        self._clear_preview_canvas("")
                        self._empty_card.place(relx=0.5, rely=0.5, anchor="center")
                        self._preview_has_image = False
                elif kind == "connect_ok":
                    self._set_busy(False)
                    self._set_connect_btn_connected(True)
                    self._set_status("连接成功，虚拟摄像头已就绪")
                    self._show_toast("连接成功，实时画面推流中")
                    if self.auto_vcam_var.get():
                        w, h = self._vcam_target_size()
                        threading.Thread(
                            target=lambda: self._start_vcam_async(w, h, int(self.fps_var.get())),
                            daemon=True,
                        ).start()
                elif kind == "connect_fail":
                    self._set_busy(False)
                    self._set_connect_btn_connected(False)
                    self._set_status(str(payload), tone="error")
                elif kind == "vcam_ready":
                    self._set_status(str(payload) if payload else "虚拟摄像头已就绪")
                elif kind == "vcam_fail":
                    self._set_status(str(payload), tone="error")
                elif kind == "vcam_on":
                    self._set_status("虚拟摄像头正在输出 · 可在 OBS / 会议中选择")
                    self._update_vcam_btn()
                elif kind == "vcam_off":
                    self._set_status("虚拟摄像头已停止" + (f"：{payload}" if payload else ""))
                    self._update_vcam_btn()
                elif kind == "remote_settings":
                    if isinstance(payload, dict):
                        self._apply_remote_settings(payload)
                elif kind == "resync_vcam":
                    self._resync_vcam(payload)
        except queue.Empty:
            pass
        self.after(60, self._pump_ui)

    def _pump_vcam_keepalive(self) -> None:
        if not self.preview_running:
            return
        if self.vcam.enabled and time.time() - self._last_frame_ts > STALL_KEEPALIVE_S:
            try:
                self.vcam.keepalive()
            except Exception:
                pass
        self.after(80, self._pump_vcam_keepalive)

    def _start_vcam_async(self, w: int, h: int, fps: int) -> None:
        with self._vcam_op_lock:
            ok = self.vcam.start(w, h, fps)
        if ok:
            self._vcam_fps = fps
        if ok and not self._vcam_resyncing:
            self._vcam_resync_tried = None
        if ok:
            self._ui_put(("vcam_on", ""))
        else:
            self._ui_put(("vcam_off", self.vcam.backend_hint or self.vcam.last_error))

    def _restart_vcam_async(self, w: int, h: int, fps: int) -> None:
        with self._vcam_op_lock:
            self.vcam.stop()
            ok = self.vcam.start(w, h, fps)
        if ok:
            self._vcam_fps = fps
            if not self._vcam_resyncing:
                self._vcam_resync_tried = None
            self._ui_put(("vcam_on", ""))
        else:
            self._ui_put(("vcam_off", self.vcam.backend_hint or self.vcam.last_error))

    def _resync_vcam(self, size: tuple[int, int]) -> None:
        if self._vcam_resyncing or size == self._vcam_resync_tried:
            return
        self._vcam_resyncing = True
        self._vcam_resync_tried = size
        try:
            fps = int(float(self.fps_var.get()))
        except ValueError:
            fps = 60
        w, h = size
        self._set_status(f"分辨率同步至 {w}x{h}…")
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
            with self._vcam_op_lock:
                self.vcam.stop()
            self._update_vcam_btn()
            self._set_status("虚拟摄像头已关闭")
            self._show_toast("已停止虚拟摄像头输出")
            return
        w, h = self._vcam_target_size()
        try:
            fps = int(float(self.fps_var.get()))
        except ValueError:
            fps = 60
        threading.Thread(
            target=lambda: self._start_vcam_async(w, h, fps),
            daemon=True,
        ).start()

    def _update_vcam_btn(self) -> None:
        if self.vcam.enabled:
            self.vcam_btn.configure(
                text="停止输出",
                image=mono_icon("stop", 14, "#FFFFFF"),
                fg_color=C["danger"],
                hover_color=C["danger_hover"],
                text_color="#FFFFFF",
            )
        else:
            self.vcam_btn.configure(
                text="启用输出",
                image=self._ico("monitor", 15, "on_primary_container"),
                fg_color=C["primary_container"],
                hover_color=C["primary_container_hover"],
                text_color=C["on_primary_container"],
            )

    def _on_repair_vcam(self) -> None:
        self._set_status("正在请求管理员权限同步系统注册表…")
        self.repair_btn.configure(state="disabled")

        def worker():
            try:
                ok, msg = self.vcam.register_elevated()
                st = self.vcam.check_registration_status()
                self._ui_put(("vcam_status", st))
                self._ui_put(("vcam_ready" if ok else "vcam_fail", msg))
                self.after(
                    0,
                    lambda: self._show_toast(
                        "系统级注册成功，请重开 OBS" if ok else "管理员注册未完成",
                        tone="success" if ok else "warn",
                    ),
                )
            except Exception as e:
                self._ui_put(("vcam_fail", f"修复异常：{e}"))
            finally:
                self.after(0, lambda: self.repair_btn.configure(state="normal"))

        threading.Thread(target=worker, daemon=True, name="vcamRepair").start()

    def _open_guide_file(self) -> None:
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
        self._select_tab("guide", animate=True)

    # ------------------------------------------------------------------ Window Close
    def _on_close(self) -> None:
        pref = self._selected_close_action()
        if pref == "minimize":
            self.iconify()
            self._set_status("已最小化到任务栏后台运行")
            return
        if pref == "quit":
            self._force_quit()
            return
        if getattr(self, "_close_dialog_open", False):
            return
        self._close_dialog_open = True
        win = ctk.CTkToplevel(self)
        win.title("关闭 CameraPhone")
        win.geometry("360x172")
        win.resizable(False, False)
        win.configure(fg_color=C["surface"])
        ico = self._find_icon_path()
        if ico:
            try:
                win.iconbitmap(str(ico))
            except Exception:
                pass
        win.grab_set()
        win.protocol("WM_DELETE_WINDOW", lambda: self._finish_close_dialog(win, "cancel"))

        ctk.CTkLabel(
            win,
            text="关闭窗口时希望如何操作？\n最小化后推流与虚拟摄像头会继续运行。",
            font=_f(12),
            wraplength=310,
            justify="center",
            text_color=C["text"],
        ).pack(padx=20, pady=(24, 16), fill="x")

        row = ctk.CTkFrame(win, fg_color="transparent")
        row.pack(pady=6)

        ctk.CTkButton(
            row,
            text="最小化后台",
            font=_f(12, bold=True),
            width=128,
            height=36,
            corner_radius=10,
            fg_color=C["primary"],
            hover_color=C["primary_hover"],
            text_color=C["on_primary"],
            command=lambda: self._finish_close_dialog(win, "minimize"),
        ).pack(side="left", padx=8)
        ctk.CTkButton(
            row,
            text="退出程序",
            font=_f(12, bold=True),
            width=128,
            height=36,
            corner_radius=10,
            fg_color=C["danger"],
            hover_color=C["danger_hover"],
            text_color="#FFFFFF",
            command=lambda: self._finish_close_dialog(win, "quit"),
        ).pack(side="left", padx=8)

    def _finish_close_dialog(self, win, action: str) -> None:
        self._close_dialog_open = False
        try:
            win.destroy()
        except Exception:
            pass
        if action == "minimize":
            self.iconify()
            self._set_status("已最小化，虚拟摄像头继续运行")
        elif action == "quit":
            self._force_quit()

    def _force_quit(self) -> None:
        self.preview_running = False
        self._raw_ready.set()
        try:
            self.receiver.disconnect()
        except Exception:
            pass
        try:
            with self._vcam_op_lock:
                self.vcam.stop()
        except Exception:
            pass
        try:
            self.preview_photo = None
            self._last_frame = None
            self._pending_preview = None
            self._latest_raw = None
            self._published_raw = None
        except Exception:
            pass
        try:
            self.settings = self._collect()
            save_settings(self.settings)
        except Exception:
            pass
        self.destroy()


def main() -> None:
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
