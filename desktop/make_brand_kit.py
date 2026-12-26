"""Line brand kit: logos, social avatars, banners and the GitHub preview, all drawn from the same ink line.
  python desktop/make_brand_kit.py [OUT_DIR]        (default: desktop/assets/brand)"""
import pathlib
import sys

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from make_logo import INK, WHITE, mark  # noqa: E402

OUT = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path(__file__).resolve().parent / "assets" / "brand"
PAPER = (244, 238, 226, 255)          # warm cream, used sparingly
GREY = (110, 100, 88, 255)
FONTS = pathlib.Path("C:/Windows/Fonts")


def font(name: str, size: int) -> ImageFont.FreeTypeFont:
    for f in ([name] if isinstance(name, str) else name):
        for p in (FONTS / f, pathlib.Path.home() / "AppData/Local/Microsoft/Windows/Fonts" / f):
            if p.exists():
                return ImageFont.truetype(str(p), size)
    return ImageFont.load_default(size)


SERIF = "georgia.ttf"
SANS = "segoeuil.ttf"


def canvas(w: int, h: int, bg=WHITE) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("RGBA", (w, h), bg)
    return img, ImageDraw.Draw(img)


def centered(d: ImageDraw.ImageDraw, text: str, f, cx: int, y: int, fill) -> None:
    w = d.textlength(text, font=f)
    d.text((cx - w / 2, y), text, font=f, fill=fill)


def lockup(w: int, h: int, bg=WHITE, ink=INK, mark_px: int | None = None, word_px: int | None = None) -> Image.Image:
    """Mark + the word "Line", side by side, centred."""
    img, d = canvas(w, h, bg)
    mp = mark_px or int(h * 0.62)
    wp = word_px or int(mp * 0.62)
    f = font(SERIF, wp)
    tw = d.textlength("Line", font=f)
    gap = int(mp * 0.12)
    x0 = int((w - (mp + gap + tw)) / 2)
    m = mark(mp, ink=ink, bg=None, scale=0.9, weight=0.045)
    img.alpha_composite(m, (x0, (h - mp) // 2))
    top, bottom = d.textbbox((0, 0), "Line", font=f)[1::2]
    d.text((x0 + mp + gap, (h - (bottom - top)) / 2 - top), "Line", font=f, fill=ink)
    return img


def save(img: Image.Image, name: str, flat: bool = True) -> None:
    p = OUT / name
    (img.convert("RGB") if flat else img).save(p)
    print("wrote", p)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    # 1. App icon and plain marks
    save(mark(1024), "line-icon-1024.png", flat=False)
    save(mark(512), "line-icon-512.png", flat=False)
    save(mark(1024, bg=None, scale=0.86, weight=0.038), "line-mark-transparent.png", flat=False)
    save(mark(1024, ink=WHITE, bg=None, scale=0.86, weight=0.038), "line-mark-white-transparent.png", flat=False)
    save(mark(1024, ink=WHITE, bg=INK), "line-icon-dark-1024.png", flat=False)
    # 2. Wordmark lockups
    save(lockup(2000, 700, bg=(0, 0, 0, 0)), "line-wordmark-transparent.png", flat=False)
    save(lockup(2000, 700), "line-wordmark-white.png")
    save(lockup(2000, 700, bg=INK, ink=WHITE), "line-wordmark-dark.png")
    # 3. Profile pictures (Instagram, X, YouTube, LinkedIn crop to a circle: keep the line inside it)
    save(mark(1080, rounded=False, scale=0.66, weight=0.04), "avatar-1080-white.png")
    save(mark(1080, ink=WHITE, bg=INK, rounded=False, scale=0.66, weight=0.04), "avatar-1080-dark.png")
    # 4. X / Twitter header 1500x500 (the avatar covers the bottom-left, so the content sits right of centre)
    img, d = canvas(1500, 500)
    m = mark(300, bg=None, scale=0.9, weight=0.05)
    img.alpha_composite(m, (560, 60))
    centered(d, "Line", font(SERIF, 120), 1060, 80, INK)
    centered(d, "One assistant for your PC and your phone.", font(SANS, 40), 960, 330, GREY)
    centered(d, "Open source  ·  runs on your own machine", font(SANS, 30), 960, 395, GREY)
    save(img, "x-header-1500x500.png")
    # 5. LinkedIn banner 1584x396
    img, d = canvas(1584, 396)
    img.alpha_composite(mark(260, bg=None, scale=0.9, weight=0.05), (700, 30))
    centered(d, "One assistant for your PC and your phone.", font(SANS, 40), 830, 270, GREY)
    save(img, "linkedin-banner-1584x396.png")
    # 6. GitHub social preview 1280x640
    img, d = canvas(1280, 640)
    lk = lockup(900, 300)
    img.alpha_composite(lk, (190, 110))
    centered(d, "One assistant for your PC and your phone.", font(SANS, 44), 640, 430, GREY)
    centered(d, "Talk or type  ·  it opens, arranges and does things for you", font(SANS, 30), 640, 500, GREY)
    save(img, "github-social-1280x640.png")
    # 7. Instagram / Reels covers
    for name, (w, h) in {"instagram-post-1080x1350.png": (1080, 1350), "reel-cover-1080x1920.png": (1080, 1920)}.items():
        img, d = canvas(w, h)
        img.alpha_composite(mark(560, bg=None, scale=0.9, weight=0.045), ((w - 560) // 2, h // 2 - 460))
        centered(d, "Line", font(SERIF, 170), w // 2, h // 2 + 60, INK)
        centered(d, "One assistant for your", font(SANS, 54), w // 2, h // 2 + 300, GREY)
        centered(d, "PC and your phone.", font(SANS, 54), w // 2, h // 2 + 370, GREY)
        save(img, name)
    # 8. A clean 16:9 end card for videos
    img, d = canvas(1920, 1080)
    img.alpha_composite(lockup(1100, 380), (410, 300))
    centered(d, "github.com/iamsaipreetham/line", font(SANS, 46), 960, 740, GREY)
    save(img, "video-end-card-1920x1080.png")
    img, d = canvas(1080, 1920)
    img.alpha_composite(mark(520, bg=None, scale=0.9, weight=0.045), (280, 560))
    centered(d, "Line", font(SERIF, 160), 540, 1080, INK)
    centered(d, "github.com/iamsaipreetham/line", font(SANS, 44), 540, 1330, GREY)
    save(img, "video-end-card-1080x1920.png")


if __name__ == "__main__":
    main()
