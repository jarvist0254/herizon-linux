"""Combined JE Horizon contractor ads. Prices burned as text so $49 is not stripped."""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

OUT = Path(r"E:\JE_marketing_ads")
DESK = Path(r"C:\Users\user\Desktop\JE_marketing_ads")
VIOLET = (124, 58, 237)
CYAN = (6, 182, 212)
BG = (10, 14, 31)
INK = (232, 236, 245)
MUTE = (148, 163, 184)
WHITE = (255, 255, 255)


def font(size: int, bold: bool = True):
    names = ["segoeuib.ttf" if bold else "segoeui.ttf", "arialbd.ttf" if bold else "arial.ttf"]
    windir = Path(r"C:\Windows\Fonts")
    for n in names:
        p = windir / n
        if p.exists():
            return ImageFont.truetype(str(p), size)
    return ImageFont.load_default()


def draw_card(w: int, h: int, price: str, kicker: str, title: str, lines: list[str]) -> Image.Image:
    im = Image.new("RGB", (w, h), BG)
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, w, 8], fill=VIOLET)
    d.rectangle([0, h - 8, w, h], fill=CYAN)
    pad = int(w * 0.07)
    y = pad + 12
    d.text((pad, y), "JE HORIZON", font=font(max(22, w // 28), True), fill=CYAN)
    y += int(h * 0.08)
    d.text((pad, y), kicker, font=font(max(18, w // 32), False), fill=MUTE)
    y += int(h * 0.07)
    # wrap title
    tfont = font(max(36, w // 16), True)
    words = title.split()
    row = ""
    for word in words:
        trial = (row + " " + word).strip()
        if d.textlength(trial, font=tfont) > w - pad * 2 and row:
            d.text((pad, y), row, font=tfont, fill=INK)
            y += int(tfont.size * 1.15)
            row = word
        else:
            row = trial
    if row:
        d.text((pad, y), row, font=tfont, fill=INK)
        y += int(tfont.size * 1.3)
    pfont = font(max(48, w // 12), True)
    d.text((pad, y), price, font=pfont, fill=WHITE)
    y += int(pfont.size * 1.25)
    bfont = font(max(20, w // 30), False)
    for line in lines:
        d.text((pad, y), line, font=bfont, fill=MUTE)
        y += int(bfont.size * 1.45)
    return im


def save(im: Image.Image, name: str) -> None:
    for folder in (OUT, DESK):
        folder.mkdir(parents=True, exist_ok=True)
        im.save(folder / name, quality=92)


def main() -> None:
    lines = ["150 conversations / mo cap", "Hard stop. Not unlimited SMS.", "Waitlist until US texting is live."]
    save(draw_card(1080, 1080, "$49/mo", "CONTRACTORS · STARTER", "Missed call. Text. Job inbox.", lines), "jehorizon-square.jpg")
    save(draw_card(1200, 628, "$49/mo", "CONTRACTORS · STARTER", "Missed call. Text. Job inbox.", lines), "jehorizon-wide.jpg")
    save(draw_card(1080, 1920, "$49/mo", "CONTRACTORS · STARTER", "Missed call. Text. Job inbox.", lines + ["One product. Not two bills."]), "jehorizon-story.jpg")
    pro = ["400 conversations · 80 voice min", "Quote drafts — you still send", "Hard stop at cap"]
    save(draw_card(1080, 1080, "$79/mo", "CONTRACTORS · PRO", "Voice + quotes. Same login.", pro), "jehorizon-pro-square.jpg")
    print("wrote combined ads")


if __name__ == "__main__":
    main()
