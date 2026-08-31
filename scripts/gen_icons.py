from PIL import Image, ImageDraw
import os

base = r"E:\CameraPhone\android\app\src\main\res"
for density, size in [("mdpi", 48), ("hdpi", 72), ("xhdpi", 96), ("xxhdpi", 144), ("xxxhdpi", 192)]:
    d = os.path.join(base, f"mipmap-{density}")
    os.makedirs(d, exist_ok=True)
    img = Image.new("RGBA", (size, size), (11, 18, 32, 255))
    draw = ImageDraw.Draw(img)
    m = size * 0.18
    draw.rounded_rectangle([m, size * 0.32, size - m, size * 0.72], radius=size * 0.08, fill=(255, 255, 255, 255))
    r = size * 0.14
    cx, cy = size / 2, size * 0.52
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(11, 18, 32, 255))
    draw.ellipse([cx - r * 0.45, cy - r * 0.45, cx + r * 0.45, cy + r * 0.45], fill=(47, 107, 255, 255))
    draw.rounded_rectangle([size * 0.62, size * 0.24, size * 0.82, size * 0.36], radius=size * 0.03, fill=(255, 255, 255, 255))
    img.save(os.path.join(d, "ic_launcher.png"))
    img.save(os.path.join(d, "ic_launcher_round.png"))
print("icons ok")
