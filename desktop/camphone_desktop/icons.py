"""Crisp Lucide vector icons (ISC license) tinted dynamically for Light/Dark MD3 themes.

Loads pre-rasterized 96x96 Skia anti-aliased white-alpha masks from
`camphone_desktop/assets/icons/*.png` and outputs HiDPI (2x) dual-theme CTkImages
so icons stay razor-sharp on 100%–200% Windows scaling with zero external runtime deps.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import customtkinter as ctk
from PIL import Image, ImageDraw

_ALPHA_CACHE: dict[str, Optional[Image.Image]] = {}
_ICON_CACHE: dict[tuple[str, int, str, str], ctk.CTkImage] = {}


def _icons_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        cand = Path(sys._MEIPASS) / "camphone_desktop" / "assets" / "icons"  # type: ignore[attr-defined]
        if cand.exists():
            return cand
    return Path(__file__).resolve().parent / "assets" / "icons"


def _hex_rgb(color: str | tuple) -> tuple[int, int, int]:
    if isinstance(color, tuple):
        return (int(color[0]), int(color[1]), int(color[2]))
    h = color.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _load_alpha(name: str) -> Optional[Image.Image]:
    if name in _ALPHA_CACHE:
        return _ALPHA_CACHE[name]
    path = _icons_dir() / f"{name}.png"
    if not path.exists():
        _ALPHA_CACHE[name] = None
        return None
    try:
        im = Image.open(path).convert("RGBA")
        alpha = im.split()[3]
        _ALPHA_CACHE[name] = alpha
        return alpha
    except Exception:
        _ALPHA_CACHE[name] = None
        return None


def _render_tinted(name: str, size: int, color: str) -> Image.Image:
    # Render at 2x target pixel dimensions so CTkImage stays razor-sharp on HiDPI Windows displays
    px = max(16, min(96, size * 2))
    rgb = _hex_rgb(color)
    alpha = _load_alpha(name)
    if alpha is not None:
        a = alpha if alpha.size == (px, px) else alpha.resize((px, px), Image.Resampling.LANCZOS)
        out = Image.new("RGBA", (px, px), (*rgb, 255))
        out.putalpha(a)
        return out
    # Clean minimal geometric fallback (only if an icon PNG is ever absent)
    out = Image.new("RGBA", (px, px), (0, 0, 0, 0))
    d = ImageDraw.Draw(out)
    m = max(3, px // 4)
    d.ellipse([m, m, px - m, px - m], fill=(*rgb, 255))
    return out


def icon(
    name: str,
    size: int = 18,
    light_color: str = "#0E1715",
    dark_color: str = "#F1F6F4",
) -> ctk.CTkImage:
    """Return a cached HiDPI dual-theme Lucide CTkImage."""
    key = (name, size, light_color, dark_color)
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached
    light_im = _render_tinted(name, size, light_color)
    dark_im = _render_tinted(name, size, dark_color)
    cimg = ctk.CTkImage(light_image=light_im, dark_image=dark_im, size=(size, size))
    _ICON_CACHE[key] = cimg
    return cimg


def mono_icon(name: str, size: int = 18, color: str = "#FFFFFF") -> ctk.CTkImage:
    """Return a fixed-color icon (for solid primary / danger buttons)."""
    return icon(name, size=size, light_color=color, dark_color=color)
