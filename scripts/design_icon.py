"""Generate unified CameraPhone icons for Desktop, Docs, and Android legacy mipmaps.

Exact 1:1 visual match to Android's adaptive launcher icon:
  - Background: android/app/src/main/res/values/colors.xml (#1B1B1F)
  - Foreground: android/app/src/main/res/drawable/ic_launcher_foreground.xml
    (108x108 adaptive viewport, center 72x72 [18..90] visible safe zone)
"""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Iterable

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent

# Exact colors from Android resources (colors.xml + ic_launcher_foreground.xml)
BG_COLOR = (0x1B, 0x1B, 0x1F, 255)       # #1B1B1F
MINT_COLOR = (0x7B, 0xDC, 0xB5, 255)     # #7BDCB5
WHITE_COLOR = (0xFF, 0xFF, 0xFF, 255)    # #FFFFFF
PUPIL_COLOR = (0x1B, 0x1B, 0x1F, 255)    # #1B1B1F

# Adaptive icon visible viewport is center 72x72 of 108x108: [18, 90] x [18, 90]
VIEW_MIN = 18.0
VIEW_SPAN = 72.0


def _sample_cubic(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    steps: int = 48,
) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for i in range(1, steps + 1):
        t = i / steps
        mt = 1.0 - t
        x = (
            (mt ** 3) * p0[0]
            + 3 * (mt ** 2) * t * p1[0]
            + 3 * mt * (t ** 2) * p2[0]
            + (t ** 3) * p3[0]
        )
        y = (
            (mt ** 3) * p0[1]
            + 3 * (mt ** 2) * t * p1[1]
            + 3 * mt * (t ** 2) * p2[1]
            + (t ** 3) * p3[1]
        )
        pts.append((x, y))
    return pts


def _map_pts(
    pts: Iterable[tuple[float, float]], size: int
) -> list[tuple[float, float]]:
    scale = size / VIEW_SPAN
    return [((x - VIEW_MIN) * scale, (y - VIEW_MIN) * scale) for x, y in pts]


def _capsule_polygon() -> list[tuple[float, float]]:
    """Exact path from ic_launcher_foreground.xml:
    M54,30 c-10,0 -18,8 -18,18 v6 c0,10 8,18 18,18 s18,-8 18,-18 v-6 c0,-10 -8,-18 -18,-18 z
    """
    pts: list[tuple[float, float]] = [(54.0, 30.0)]
    pts += _sample_cubic((54, 30), (44, 30), (36, 38), (36, 48))
    pts.append((36.0, 54.0))
    pts += _sample_cubic((36, 54), (36, 64), (44, 72), (54, 72))
    # Smooth reflection of (44, 72) across (54, 72) is (64, 72)
    pts += _sample_cubic((54, 72), (64, 72), (72, 64), (72, 54))
    pts.append((72.0, 48.0))
    pts += _sample_cubic((72, 48), (72, 38), (64, 30), (54, 30))
    return pts


def _white_ring_polygon() -> list[tuple[float, float]]:
    """Exact path from ic_launcher_foreground.xml:
    M54,42 c-6,0 -10,4 -10,10 s4,10 10,10 10,-4 10,-10 -4,-10 -10,-10 z
    """
    pts: list[tuple[float, float]] = [(54.0, 42.0)]
    pts += _sample_cubic((54, 42), (48, 42), (44, 46), (44, 52))
    # Smooth reflection of (44, 46) across (44, 52) is (44, 58)
    pts += _sample_cubic((44, 52), (44, 58), (48, 62), (54, 62))
    # Smooth reflection of (48, 62) across (54, 62) is (60, 62)
    pts += _sample_cubic((54, 62), (60, 62), (64, 58), (64, 52))
    # Smooth reflection of (64, 58) across (64, 52) is (64, 46)
    pts += _sample_cubic((64, 52), (64, 46), (60, 42), (54, 42))
    return pts


def _pupil_polygon() -> list[tuple[float, float]]:
    """Exact path from ic_launcher_foreground.xml:
    M54,48 c-2.2,0 -4,1.8 -4,4 s1.8,4 4,4 4,-1.8 4,-4 -1.8,-4 -4,-4 z
    """
    pts: list[tuple[float, float]] = [(54.0, 48.0)]
    pts += _sample_cubic((54, 48), (51.8, 48), (50, 49.8), (50, 52))
    pts += _sample_cubic((50, 52), (50, 54.2), (51.8, 56), (54, 56))
    pts += _sample_cubic((54, 56), (56.2, 56), (58, 54.2), (58, 52))
    pts += _sample_cubic((58, 52), (58, 49.8), (56.2, 48), (54, 48))
    return pts


def _rect_box(x0: float, y0: float, x1: float, y1: float, size: int) -> list[float]:
    scale = size / VIEW_SPAN
    return [
        (x0 - VIEW_MIN) * scale,
        (y0 - VIEW_MIN) * scale,
        (x1 - VIEW_MIN) * scale,
        (y1 - VIEW_MIN) * scale,
    ]


def render_icon(size: int = 512, shape: str = "rounded_square") -> Image.Image:
    """Render the unified CameraPhone icon at `size`x`size` with 4x supersampling."""
    ss = 4
    hi = size * ss
    img = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # 1. Background silhouette (matches Android rounded square or round mask)
    if shape == "circle":
        draw.ellipse([0, 0, hi - 1, hi - 1], fill=BG_COLOR)
    elif shape == "square":
        draw.rectangle([0, 0, hi - 1, hi - 1], fill=BG_COLOR)
    else:
        radius = int(round(hi * 0.225))
        draw.rounded_rectangle([0, 0, hi - 1, hi - 1], radius=radius, fill=BG_COLOR)

    # 2. Exact foreground vector paths from ic_launcher_foreground.xml
    draw.polygon(_map_pts(_capsule_polygon(), hi), fill=MINT_COLOR)
    draw.polygon(_map_pts(_white_ring_polygon(), hi), fill=WHITE_COLOR)
    draw.polygon(_map_pts(_pupil_polygon(), hi), fill=PUPIL_COLOR)
    # Stand neck: M42,72 h24 v4 h-24 z
    draw.rectangle(_rect_box(42.0, 72.0, 66.0, 76.0, hi), fill=MINT_COLOR)
    # Stand foot: M48,78 h12 v4 h-12 z
    draw.rectangle(_rect_box(48.0, 78.0, 60.0, 82.0, hi), fill=MINT_COLOR)

    return img.resize((size, size), Image.Resampling.LANCZOS)


def build_ico(master: Image.Image, dest: Path) -> None:
    sizes = [16, 24, 32, 48, 64, 128, 256]
    # Render each small size cleanly from 4x supersampling for razor-sharp taskbar icons
    frames = [render_icon(s, shape="rounded_square") for s in sizes]
    dest.parent.mkdir(parents=True, exist_ok=True)
    frames[-1].save(
        dest,
        format="ICO",
        sizes=[(s, s) for s in sizes],
        append_images=frames[:-1],
    )


def main() -> None:
    # 1. Docs / README master PNG
    master = render_icon(512, shape="rounded_square")
    logo_png = ROOT / "docs" / "assets" / "logo.png"
    logo_png.parent.mkdir(parents=True, exist_ok=True)
    master.save(logo_png, format="PNG")
    print(f"Wrote {logo_png}")

    # 2. Windows Desktop multi-resolution ICO
    desktop_ico = ROOT / "desktop" / "camera.ico"
    build_ico(master, desktop_ico)
    print(f"Wrote {desktop_ico}")

    dist_ico = ROOT / "desktop" / "dist" / "camera.ico"
    if dist_ico.parent.exists():
        shutil.copy2(desktop_ico, dist_ico)
        print(f"Copied {dist_ico}")

    # 3. Android legacy mipmap PNGs (round + rounded square) so Android <8 & launchers match adaptive XML 100%
    res_dir = ROOT / "android" / "app" / "src" / "main" / "res"
    densities = {
        "mipmap-mdpi": 48,
        "mipmap-hdpi": 72,
        "mipmap-xhdpi": 96,
        "mipmap-xxhdpi": 144,
        "mipmap-xxxhdpi": 192,
    }
    for folder, px in densities.items():
        d = res_dir / folder
        d.mkdir(parents=True, exist_ok=True)
        render_icon(px, shape="rounded_square").save(d / "ic_launcher.png", format="PNG")
        render_icon(px, shape="circle").save(d / "ic_launcher_round.png", format="PNG")
        print(f"Wrote {d / 'ic_launcher.png'} & ic_launcher_round.png ({px}px)")


if __name__ == "__main__":
    main()
