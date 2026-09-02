"""Desktop-only icon: brand teal (not pure black), matches phone lens glyph."""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / "desktop"

BG = (10, 48, 42, 255)  # #0A302A — dark teal, not pure black
BG_TOP = (0, 91, 79, 255)  # #005B4F
MINT = (123, 220, 181, 255)
WHITE = (255, 255, 255, 255)


def draw_icon(size: int) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    inset = max(1, size // 40)
    radius = size // 5

    # Base rounded square
    d.rounded_rectangle(
        (inset, inset, size - inset - 1, size - inset - 1),
        radius=radius,
        fill=BG,
    )
    # Soft teal header band (clipped to rounded rect)
    band_h = int(size * 0.38)
    band = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(band).rounded_rectangle(
        (inset, inset, size - inset - 1, inset + band_h),
        radius=radius,
        fill=BG_TOP,
    )
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (inset, inset, size - inset - 1, size - inset - 1),
        radius=radius,
        fill=255,
    )
    band.putalpha(Image.composite(band.getchannel("A"), Image.new("L", (size, size), 0), mask))
    img = Image.alpha_composite(img, band)
    d = ImageDraw.Draw(img)

    s = size / 108.0

    def circle(cx: float, cy: float, r: float, fill) -> None:
        d.ellipse(((cx - r) * s, (cy - r) * s, (cx + r) * s, (cy + r) * s), fill=fill)

    def rect(x0: float, y0: float, x1: float, y1: float, fill) -> None:
        d.rectangle((x0 * s, y0 * s, x1 * s, y1 * s), fill=fill)

    # Same glyph as Android adaptive foreground
    circle(54, 48, 18, MINT)
    circle(54, 52, 10, WHITE)
    circle(54, 52, 4, BG)
    rect(42, 72, 66, 76, MINT)
    rect(48, 78, 60, 82, MINT)
    return img


def main() -> None:
    base = draw_icon(1024)
    ico = DESKTOP / "camera.ico"
    sizes = [16, 24, 32, 48, 64, 128, 256]
    base.save(ico, format="ICO", sizes=[(s, s) for s in sizes])
    (DESKTOP / "dist").mkdir(exist_ok=True)
    base.save(DESKTOP / "dist" / "camera.ico", format="ICO", sizes=[(s, s) for s in sizes])
    print("wrote", ico)


if __name__ == "__main__":
    main()
