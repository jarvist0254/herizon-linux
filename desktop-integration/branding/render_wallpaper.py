"""Render the Herizon Linux desktop wallpaper (1920x1080) from the brand palette.

Run: python desktop-integration/branding/render_wallpaper.py
Output: desktop-integration/branding/herizon-wallpaper-1920x1080.png
Requires: Pillow. Uses DejaVu Sans if present, else Windows Arial, else PIL default.
"""
from __future__ import annotations

import math
import os
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
W, H = 1920, 1080

NAVY_TOP = (6, 10, 24)
NAVY_MID = (10, 20, 44)
SEA_DEEP = (4, 7, 14)
EMBER = (255, 122, 26)
GOLD = (255, 193, 77)
PALE = (255, 217, 160)
CYAN = (57, 208, 255)
TEXT_DIM = (150, 180, 205)


def find_font(bold=False, size=64):
    candidates = []
    for root in ("/usr/share/fonts", "C:/Windows/Fonts"):
        candidates += [
            os.path.join(root, name) for name in (
                "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf",
                "arialbd.ttf" if bold else "arial.ttf",
            )
        ]
    for path in candidates:
        if os.path.isfile(path):
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


def lerp(a, b, t):
    return tuple(int(x + (y - x) * t) for x, y in zip(a, b))


def main():
    horizon = int(H * 0.56)
    img = Image.new("RGB", (W, H))
    px = img.load()
    for y in range(H):
        if y < horizon:
            t = y / horizon
            base = lerp(NAVY_TOP, NAVY_MID, t ** 1.4)
        else:
            t = (y - horizon) / (H - horizon)
            base = lerp((16, 34, 58), SEA_DEEP, t ** 1.2)
        for x in range(0, W):
            px[x, y] = base

    draw = ImageDraw.Draw(img, "RGBA")

    # Starfield above the horizon.
    rng = random.Random(20261005)
    for _ in range(420):
        x = rng.randrange(W)
        y = rng.randrange(horizon - 40)
        b = rng.randrange(60, 200)
        draw.point((x, y), fill=(b, b, min(255, b + 20)))

    # Sun disc rising on the horizon + glow falloff (one overlay, composited once).
    cx, sun_r = W // 2, 190
    glow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    for r in range(sun_r + 260, sun_r, -6):
        alpha = max(0, int(70 * (1 - (r - sun_r) / 260)))
        gd.ellipse([cx - r, horizon - r, cx + r, horizon + r],
                   outline=EMBER + (alpha,), width=3)
    img = Image.alpha_composite(img.convert("RGBA"), glow).convert("RGB")
    draw = ImageDraw.Draw(img, "RGBA")
    # Solid sun (drawn after glow rings so it stays crisp).
    draw.ellipse([cx - sun_r, horizon - sun_r, cx + sun_r, horizon + sun_r],
                 fill=EMBER)
    # Sun shading: gold core fading down to deep ember at the horizon cut.
    for i in range(sun_r):
        t = i / sun_r
        col = lerp(GOLD, (200, 60, 0), t)
        y = horizon - sun_r + i
        half = int(math.sqrt(max(0, sun_r * sun_r - (sun_r - i) ** 2)))
        draw.line([cx - half, y, cx + half, y], fill=col)

    # Horizon light band.
    draw.rectangle([0, horizon - 3, W, horizon + 3], fill=PALE)
    # Sun reflection shimmering below the line.
    for i, (wdt, alpha) in enumerate([(300, 160), (210, 110), (130, 70), (60, 40)]):
        y = horizon + 26 + i * 26
        draw.rounded_rectangle([cx - wdt // 2, y, cx + wdt // 2, y + 10],
                               radius=5, fill=EMBER + (alpha,))

    # H uprights silhouetted through the sun.
    bar_w, gap = 64, 170
    top = horizon - sun_r - 90
    draw.rectangle([cx - gap // 2 - bar_w, top, cx - gap // 2, horizon + 120],
                   fill=(5, 8, 16))
    draw.rectangle([cx + gap // 2, top, cx + gap // 2 + bar_w, horizon + 120],
                   fill=(5, 8, 16))
    draw.rectangle([cx - gap // 2 - bar_w, horizon - 66,
                    cx + gap // 2 + bar_w, horizon - 2], fill=(5, 8, 16))

    # Wordmark.
    font_big = find_font(bold=True, size=92)
    font_sub = find_font(bold=False, size=40)
    title = "HERIZON"
    sub = "L I N U X"
    tb = draw.textbbox((0, 0), title, font=font_big)
    draw.text(((W - (tb[2] - tb[0])) / 2 - tb[0], horizon + 200),
              title, font=font_big, fill=(235, 242, 250))
    sb = draw.textbbox((0, 0), sub, font=font_sub)
    draw.text(((W - (sb[2] - sb[0])) / 2 - sb[0], horizon + 310),
              sub, font=font_sub, fill=CYAN)

    # Thin cyan frame.
    draw.rectangle([14, 14, W - 15, H - 15], outline=CYAN + (70,), width=2)

    out = HERE / "herizon-wallpaper-1920x1080.png"
    img.convert("RGB").save(out)
    print(f"wrote {out} ({out.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
