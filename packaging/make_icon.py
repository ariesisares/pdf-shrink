"""Draws the app icon: a page squeezed between two arrows."""

from pathlib import Path

from PIL import Image, ImageDraw

S = 1024
here = Path(__file__).parent
im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(im)
d.rounded_rectangle([64, 64, 960, 960], 200, fill="#0B7452")
fold = 96
d.polygon([(312, 372), (712 - fold, 372), (712, 372 + fold), (712, 652), (312, 652)], fill="white")
d.polygon([(712 - fold, 372), (712 - fold, 372 + fold), (712, 372 + fold)], fill="#A9D8C5")
for y in (476, 536, 596):
    d.rounded_rectangle([368, y - 11, 600 if y > 580 else 656, y + 11], 11, fill="#0B7452")
for tip, base in ((332, 200), (692, 824)):
    d.line([(392, base), (512, tip - (20 if base < tip else -20)), (632, base)],
           fill="white", width=52, joint="curve")
    for x in (392, 632):
        d.ellipse([x - 26, base - 26, x + 26, base + 26], fill="white")

im.save(here / "icon.ico", sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])
im.save(here / "icon.icns")
im.resize((256, 256), Image.Resampling.LANCZOS).save(here.parent / "src/pdfshrink/icon.png")

for name, color in (("tick-light", "#FFFFFF"), ("tick-dark", "#08251A")):
    t = Image.new("RGBA", (112, 112), (0, 0, 0, 0))
    ImageDraw.Draw(t).line([(24, 58), (48, 82), (90, 32)], fill=color, width=16, joint="curve")
    t.resize((28, 28), Image.Resampling.LANCZOS).save(here.parent / f"src/pdfshrink/{name}.png")
