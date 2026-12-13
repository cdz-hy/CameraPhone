"""Fetch official Lucide SVG icons (ISC license) and rasterize crisp 96x96 white-alpha PNGs.

Uses Chromium/Edge Skia SVG rendering at 2x (192x192) on pure black with pure white
strokes so the luminance channel yields an exact anti-aliased alpha mask, then saves
compact white-on-transparent PNGs under desktop/camphone_desktop/assets/icons/.
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw

LUCIDE_VER = "0.469.0"
CDN_BASE = f"https://unpkg.com/lucide-static@{LUCIDE_VER}/icons"

# App icon name -> official Lucide icon slug
ICON_MAP: dict[str, str] = {
    "videocam": "video",
    "videocam_off": "video-off",
    "settings": "settings",
    "guide": "book-open",
    "usb": "usb",
    "wifi": "wifi",
    "play": "play",
    "stop": "square",
    "unplug": "unplug",
    "check_circle": "circle-check",
    "check": "check",
    "warning": "triangle-alert",
    "error": "circle-x",
    "info": "info",
    "shield": "shield-check",
    "sun": "sun",
    "moon": "moon",
    "flash_on": "zap",
    "flash_off": "zap-off",
    "eye": "eye",
    "eye_off": "eye-off",
    "rotate": "rotate-cw",
    "flip": "flip-horizontal-2",
    "phone": "smartphone",
    "cast": "cast",
    "monitor": "monitor-play",
    "refresh": "refresh-cw",
    "reset": "rotate-ccw",
    "minimize": "minus",
    "tune": "sliders-horizontal",
    "arrow_right": "chevron-right",
    "external": "external-link",
    "aperture": "aperture",
    "x": "x",
}

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "desktop" / "camphone_desktop" / "assets" / "icons"


def find_edge() -> str:
    for cand in (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ):
        if os.path.exists(cand):
            return cand
    raise RuntimeError("No Chromium/Edge browser found for SVG rasterization")


def fetch_svg(slug: str) -> str:
    url = f"{CDN_BASE}/{slug}.svg"
    req = urllib.request.Request(url, headers={"User-Agent": "CameraPhone-IconBuilder/1.0"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        svg = resp.read().decode("utf-8")
    # Remove HTML comments and normalize stroke/size for crisp 24x24 optical rendering
    svg = re.sub(r"<!--.*?-->", "", svg, flags=re.S).strip()
    svg = re.sub(r'width="[^"]*"', 'width="96"', svg, count=1)
    svg = re.sub(r'height="[^"]*"', 'height="96"', svg, count=1)
    svg = re.sub(r'stroke="[^"]*"', 'stroke="#ffffff"', svg, count=1)
    svg = re.sub(r'stroke-width="[^"]*"', 'stroke-width="1.95"', svg, count=1)
    return svg


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    edge = find_edge()
    names = list(ICON_MAP.keys())

    svgs: dict[str, str] = {}
    for name in names:
        slug = ICON_MAP[name]
        svgs[name] = fetch_svg(slug)
        print(f"  fetched {name} <- lucide/{slug}.svg")

    cols = 6
    rows = (len(names) + cols - 1) // cols
    cell = 112  # CSS px cell (with 8px padding around 96px SVG)
    pad = 8
    css_w = cols * cell
    css_h = rows * cell
    scale = 2  # 2x physical pixels -> 192x192 SVG raster

    cells_html = []
    for idx, name in enumerate(names):
        r, c = divmod(idx, cols)
        left = c * cell + pad
        top = r * cell + pad
        cells_html.append(
            f'<div style="position:absolute;left:{left}px;top:{top}px;width:96px;height:96px;">'
            f"{svgs[name]}</div>"
        )

    html = f"""<!doctype html>
<html>
<head><meta charset="utf-8"><style>
html, body {{ margin:0; padding:0; background:#000000; overflow:hidden; width:{css_w}px; height:{css_h}px; }}
svg {{ display:block; shape-rendering:geometricPrecision; }}
</style></head>
<body>{''.join(cells_html)}</body>
</html>"""

    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        html_path = td_path / "icons.html"
        shot_path = td_path / "sheet.png"
        html_path.write_text(html, encoding="utf-8")

        cmd = [
            edge,
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            f"--force-device-scale-factor={scale}",
            f"--window-size={css_w},{css_h}",
            f"--screenshot={shot_path}",
            html_path.as_uri(),
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not shot_path.exists():
            raise RuntimeError("Headless Edge did not emit screenshot")

        sheet = Image.open(shot_path).convert("L")
        for idx, name in enumerate(names):
            r, c = divmod(idx, cols)
            x0 = (c * cell + pad) * scale
            y0 = (r * cell + pad) * scale
            crop = sheet.crop((x0, y0, x0 + 96 * scale, y0 + 96 * scale))
            alpha = crop.resize((96, 96), Image.Resampling.LANCZOS)
            white = Image.new("L", (96, 96), 255)
            out_img = Image.merge("RGBA", (white, white, white, alpha))
            out_img.save(OUT_DIR / f"{name}.png", optimize=True)

    # Also build a contact preview sheet in scratch so we can visually inspect every icon!
    preview_dir = Path(
        r"C:\Users\31163\.gemini\antigravity\brain\c077d824-49e4-46f3-871e-146b05e0897c\scratch"
    )
    if preview_dir.exists():
        pw, ph = cols * 110, rows * 84
        canvas = Image.new("RGB", (pw, ph), (245, 249, 247))
        draw = ImageDraw.Draw(canvas)
        for idx, name in enumerate(names):
            r, c = divmod(idx, cols)
            im = Image.open(OUT_DIR / f"{name}.png").convert("RGBA")
            alpha = im.split()[3].resize((28, 28), Image.Resampling.LANCZOS)
            tinted = Image.new("RGBA", (28, 28), (15, 23, 21, 255))
            tinted.putalpha(alpha)
            canvas.paste(tinted, (c * 110 + 41, r * 84 + 14), tinted)
            draw.text((c * 110 + 10, r * 84 + 52), name, fill=(60, 80, 72))
        canvas.save(preview_dir / "lucide_contact_sheet.png")

    total_kb = sum(p.stat().st_size for p in OUT_DIR.glob("*.png")) / 1024.0
    print(f"\nOK: generated {len(names)} crisp Lucide icons ({total_kb:.1f} KB total) in {OUT_DIR}")


if __name__ == "__main__":
    main()
