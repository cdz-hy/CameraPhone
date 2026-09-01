"""Rebuild icons to match the Android adaptive launcher (ic_launcher.xml)."""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "android" / "app" / "src" / "main" / "res"
DESKTOP = ROOT / "desktop"

BG = (27, 27, 31, 255)  # @color/ic_launcher_background #1B1B1F
MINT = (123, 220, 181, 255)  # #7BDCB5
WHITE = (255, 255, 255, 255)


def draw_icon(size: int) -> Image.Image:
    """Reproduce ic_launcher_foreground on #1B1B1F (108dp design space)."""
    img = Image.new("RGBA", (size, size), BG)
    d = ImageDraw.Draw(img)
    s = size / 108.0

    def circle(cx: float, cy: float, r: float, fill) -> None:
        d.ellipse(
            ((cx - r) * s, (cy - r) * s, (cx + r) * s, (cy + r) * s),
            fill=fill,
        )

    def rect(x0: float, y0: float, x1: float, y1: float, fill) -> None:
        d.rectangle((x0 * s, y0 * s, x1 * s, y1 * s), fill=fill)

    # Outer mint disc (path: center 54,48 r=18)
    circle(54, 48, 18, MINT)
    # White lens
    circle(54, 52, 10, WHITE)
    # Dark pupil
    circle(54, 52, 4, BG)
    # Bottom bars
    rect(42, 72, 66, 76, MINT)
    rect(48, 78, 60, 82, MINT)
    return img


def write_ico(img: Image.Image, path: Path) -> None:
    sizes = [16, 24, 32, 48, 64, 128, 256]
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="ICO", sizes=[(s, s) for s in sizes])


def main() -> None:
    base = draw_icon(1024)
    for dpi, px in [
        ("mdpi", 48),
        ("hdpi", 72),
        ("xhdpi", 96),
        ("xxhdpi", 144),
        ("xxxhdpi", 192),
    ]:
        out = RES / f"mipmap-{dpi}" / "ic_launcher.png"
        out.parent.mkdir(parents=True, exist_ok=True)
        base.resize((px, px), Image.Resampling.LANCZOS).save(out, "PNG")
        round_out = RES / f"mipmap-{dpi}" / "ic_launcher_round.png"
        icon = base.resize((px, px), Image.Resampling.LANCZOS)
        mask = Image.new("L", (px, px), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, px - 1, px - 1), fill=255)
        rgba = icon.copy()
        rgba.putalpha(mask)
        rgba.save(round_out, "PNG")
        print("wrote", dpi)

    write_ico(base, DESKTOP / "camera.ico")
    write_ico(base, DESKTOP / "dist" / "camera.ico")
    print("wrote ico")


if __name__ == "__main__":
    main()
