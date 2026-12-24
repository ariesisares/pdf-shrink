"""Fit a document into a byte budget.

Every image gets a menu of encodings, each with its size and how much it differs
from the original. The budget is then shared out so the whole document loses as
little as possible, rather than forcing one setting on every page.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field

import numpy as np
from PIL import Image

from . import images, layers
from .images import ImageJob, ImageResult

JUDGE_DPI = 120  # where small print is still resolved
# From smallest to largest, so that hopelessly large versions are never computed.
CONTONE = [(36, 24), (48, 28), (60, 30), (72, 28), (72, 45), (85, 40), (100, 34), (100, 50),
           (120, 42), (120, 60), (150, 55), (150, 74), (200, 62), (200, 80)]
SHARP = [80, 100, 120, 150, 200]
MONO = [300, 200, 150, 120, 100, 80]
PACKED = 0.94  # what repacking a JPEG usually leaves, done only for the ones used
READABLE_SOFT, READABLE_SHARP = 85, 95  # dpi below which small print suffers


@dataclass
class Sheets:
    """Sharp inks over a soft background, replacing one image."""

    inks: list[tuple[tuple[int, ...], ImageResult]]
    back: ImageResult | tuple[int, ...]


@dataclass
class Choice:
    size: int
    loss: float
    data: ImageResult | Sheets | None  # None keeps the original
    readable: bool = True


@dataclass
class Menu:
    job: ImageJob
    area: float  # printed square inches
    choices: list[Choice] = field(default_factory=list)
    clear: int = 0  # smallest size at which small print stays readable


def _blocks(a: np.ndarray) -> np.ndarray:
    h, w = a.shape[0] // 8 * 8, a.shape[1] // 8 * 8
    return a[:h, :w].reshape(h // 8, 8, w // 8, 8).mean((1, 3))


class _Judge:
    """Scores candidates against one original: 0 is identical, 1 unrecognisable."""

    # Large constants: paper grain and scanner noise are not worth bytes.
    C1, C2 = 100.0, 420.0

    def __init__(self, im: Image.Image, dpi: float):
        k = min(1.0, JUDGE_DPI / dpi)
        self.size = (max(8, round(im.width * k)), max(8, round(im.height * k)))
        self.colour = im.mode == "RGB"
        self.a, self.tint = self._read(im)
        self.mean = _blocks(self.a)
        self.var = _blocks(self.a * self.a) - self.mean**2

    def _read(self, im: Image.Image):
        if im.size != self.size:
            im = im.resize(self.size, Image.Resampling.BICUBIC, reducing_gap=3.0)
        tint = None
        if self.colour:
            _, cb, cr = im.convert("YCbCr").resize(
                (self.size[0] // 8, self.size[1] // 8), Image.Resampling.BOX).split()
            tint = np.stack([np.asarray(cb, np.float32), np.asarray(cr, np.float32)])
        return np.asarray(im.convert("L"), np.float32), tint

    def broken(self, im: Image.Image) -> bool:
        """Did a whole letter-sized spot change, such as a heading lost in the paper?"""
        k = max(4, round(self.size[0] / 60))
        y = np.asarray(im.convert("L").resize(self.size, Image.Resampling.BOX).reduce(k), np.int16)
        x = np.asarray(Image.fromarray(np.clip(self.a, 0, 255).astype(np.uint8)).reduce(k), np.int16)
        return int(np.abs(x - y).max()) > 45

    def loss(self, im: Image.Image) -> float:
        b, tint = self._read(im)
        mean = _blocks(b)
        var = _blocks(b * b) - mean**2
        cov = _blocks(self.a * b) - self.mean * mean
        alike = ((2 * self.mean * mean + self.C1) * (2 * cov + self.C2)
                 / ((self.mean**2 + mean**2 + self.C1) * (self.var + var + self.C2)))
        out = 1 - alike
        # Weigh by content, or mostly blank pages would hide ruined text.
        score = float((out * (self.var + 30)).sum() / (self.var + 30).sum()) * 0.7 + float(out.mean()) * 0.3
        if tint is not None:
            score += float(np.minimum(np.abs(tint - self.tint).mean(0) / 60, 0.5).mean()) * 0.5
        return max(0.0, score)


def _scaled(im: Image.Image, dpi: float, target: float) -> Image.Image:
    if dpi <= target * 1.12:
        return im
    k = target / dpi
    return im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))),
                     Image.Resampling.LANCZOS, reducing_gap=3.0)


def _shown(r: ImageResult) -> Image.Image:
    im = Image.open(io.BytesIO(r.data))
    im.load()
    return im


def _mono(job: ImageJob, dpi: float, area: float) -> Menu:
    im = Image.frombytes("1", (job.width, job.height), job.data, "raw", "1")
    judge = _Judge(im.convert("L"), dpi)
    menu = Menu(job, area, [Choice(job.original_size, 0.0, None)])
    for target in [dpi, *[d for d in MONO if d < dpi / 1.1]]:
        small = im if target == dpi else im.convert("L").resize(
            (max(1, round(im.width * target / dpi)), max(1, round(im.height * target / dpi))),
            Image.Resampling.BOX).point([0] * 128 + [255] * 128, "1")
        r = images._ccitt(small)
        loss = 0.0 if small is im else judge.loss(small.convert("L"))
        menu.choices.append(Choice(len(r.data), loss, r, target >= READABLE_SHARP))
    return menu


def build_menu(job: ImageJob, area: float, share: float, may_split: bool) -> Menu:
    """All worthwhile encodings of one image. `share` is roughly the bytes it can have."""
    dpi = job.dpi or max(72.0, job.width / 8)
    if job.kind == "mono":
        return _mono(job, dpi, area)
    top = CONTONE[-1][0]
    want = (job.width, job.height)
    if dpi > top * 1.12:
        want = (max(1, round(job.width * top / dpi)), max(1, round(job.height * top / dpi)))
    im = images._load(job, want, tight=True)
    if job.to_gray and im.mode == "RGB":
        im = im.convert("L")
    menu = Menu(job, area, [Choice(job.original_size, 0.0, None)])
    if job.is_smask and im.getextrema() == (255, 255):
        menu.choices = [Choice(0, 0.0, ImageResult(b"", *im.size, "Flate", 1, opaque=True))]
        return menu
    if im.size != want:
        im = im.resize(want, Image.Resampling.LANCZOS, reducing_gap=3.0)
    dpi = dpi * im.width / job.width
    plain = im.convert("RGB") if im.mode == "CMYK" else im
    judge = _Judge(plain, dpi)
    ceiling = max(share * 3.5, 30_000)  # beyond this nothing is ever chosen

    def add(size, data, shown, readable) -> bool:
        if size < job.original_size and size <= ceiling:
            view = shown()
            if not (isinstance(data, Sheets) and judge.broken(view)):
                menu.choices.append(Choice(size, judge.loss(view), data, readable))
        if readable:
            menu.clear = min(menu.clear or size, size)
        return size <= ceiling or not menu.clear

    if job.kind == "raw" and im.mode != "CMYK":
        flat = images._flate(im)
        size = len(flat.data) + len(flat.palette or b"")
        if size < job.original_size and size <= ceiling:
            menu.choices.append(Choice(size, 0.0, flat))
    tried = set()
    for target, quality in CONTONE:
        small = _scaled(im, dpi, target)
        if (small.size, quality) in tried or (target < 100 and min(small.size) < 24):
            continue
        tried.add((small.size, quality))
        r = images._jpeg(small, max(quality, 60) if job.is_smask else quality)
        if not add(int(len(r.data) * PACKED), r, lambda: _shown(r).convert(plain.mode),
                   min(target, dpi) >= READABLE_SOFT):
            break

    if may_split and im.mode in ("L", "RGB") and not job.is_smask and dpi >= 95 and area > 4:
        around = layers.surroundings(im, dpi)
        for target in SHARP if around else ():
            if target > dpi * 1.12:
                break
            small = _scaled(im, dpi, target)
            parts = layers.split(small, min(target, dpi), around)
            if parts is None:
                continue
            inks = [(colour, images._ccitt(mask)) for colour, mask in parts.inks]
            cost = sum(len(r.data) + 220 for _, r in inks)
            if cost > ceiling:
                if target >= READABLE_SHARP:
                    menu.clear = min(menu.clear or cost, cost)
                    break
                continue
            for back_dpi, quality in ((60, 34), (0, 0)):
                if back_dpi:
                    back = images._jpeg(_scaled(parts.back, min(75, target), back_dpi), quality)
                    extra, view = int(len(back.data) * PACKED) + 220, _shown(back).convert(im.mode)
                else:
                    back = view = parts.paper
                    extra = 0
                add(cost + extra + 200, Sheets(inks, back),
                    lambda: layers.combine(judge.size, parts.inks, view), target >= READABLE_SHARP)
    menu.choices = _useful(menu.choices)
    return menu


def _useful(choices: list[Choice]) -> list[Choice]:
    """Drop choices that another beats on both size and loss."""
    out: list[Choice] = []
    for c in sorted(choices, key=lambda c: (c.size, c.loss)):
        if not out or c.loss < out[-1].loss:
            out.append(c)
    return out


def share_out(menus: list[Menu], budget: int) -> tuple[list[Choice], int]:
    """Pick one choice per image so the total fits and the overall loss is least."""

    def pick(price):
        # The steep term avoids sacrificing single pages for the others.
        return [min(m.choices, key=lambda c: m.area * (c.loss + 25 * c.loss**3) + price * c.size)
                for m in menus]

    def total(picked):
        return sum(c.size for c in picked)

    smallest = [min(m.choices, key=lambda c: (c.size, c.loss)) for m in menus]
    if total(smallest) > budget:
        return smallest, total(smallest)
    lo, hi = 1e-12, 1e3
    best = smallest
    for _ in range(60):
        mid = (lo * hi) ** 0.5
        picked = pick(mid)
        if total(picked) <= budget:
            best, hi = picked, mid
        else:
            lo = mid
    # Spend what is left on the upgrades that help most per byte.
    best, spare = list(best), budget - total(best)
    while True:
        gains = [
            (m.area * (best[i].loss - c.loss) / (c.size - best[i].size), i, c)
            for i, m in enumerate(menus) for c in m.choices
            if 0 < c.size - best[i].size <= spare and c.loss < best[i].loss
        ]
        if not gains:
            return best, total(best)
        _, i, c = max(gains, key=lambda g: g[0])
        spare -= c.size - best[i].size
        best[i] = c


def average_loss(menus: list[Menu], picked: list[Choice]) -> float:
    area = sum(m.area for m in menus)
    return sum(m.area * c.loss for m, c in zip(menus, picked)) / area if area else 0.0
