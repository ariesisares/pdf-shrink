"""Split a page picture into sharp text and a soft background.

Scanned text needs resolution but only two tones; paper, stamps and photos need
tones but little resolution. Storing them separately keeps small text readable
at a tenth of the size a single JPEG would need.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageChops, ImageFilter


MAX_INKS = 3


@dataclass
class Layers:
    inks: list[tuple[tuple[int, ...], Image.Image]]  # colour, mask ("1", black paints)
    back: Image.Image  # everything else, small
    paper: tuple[int, ...]  # its typical colour


def _cells(x: np.ndarray, weight: np.ndarray, k: int) -> tuple[np.ndarray, np.ndarray]:
    """Weighted mean over k-by-k cells, and the weight each cell had."""
    h, w = weight.shape
    rows, cols = np.arange(0, h, k), np.arange(0, w, k)

    def total(a):
        return np.add.reduceat(np.add.reduceat(a, rows, 0), cols, 1)

    n = total(weight)
    sums = np.stack([total(x[..., c] * weight) for c in range(x.shape[2])], 2)
    return sums / np.maximum(n, 1e-6)[..., None], n


def _fill(values: np.ndarray, weight: np.ndarray, least: float) -> np.ndarray:
    """Give cells without enough samples the colour of their surroundings."""
    known = weight >= least
    if known.all():
        return values
    if not known.any():
        known = weight >= weight.max()
    if min(weight.shape) < 2:
        return np.where(known[..., None], values, values[known].mean(0))
    coarse, n = _cells(values, known.astype(np.float32), 2)
    coarse = _fill(coarse, n, 1)
    wide = coarse.repeat(2, 0).repeat(2, 1)[: weight.shape[0], : weight.shape[1]]
    return np.where(known[..., None], values, wide)


def _around(a: np.ndarray, mode: str = "constant") -> np.ndarray:
    """How many pixels of each 3-by-3 neighbourhood are set."""
    p = np.pad(a, 1, mode=mode).astype(np.uint8)
    rows = p[:-2] + p[1:-1] + p[2:]
    return rows[:, :-2] + rows[:, 1:-1] + rows[:, 2:]


def _inks(offset: np.ndarray, colour: np.ndarray, solid: np.ndarray):
    """Group marks into a few inks by how they differ from the paper.

    An edge pixel is a blend of ink and paper, so its direction away from the
    paper, not its colour, tells which ink it belongs to.
    """
    unit = offset / np.maximum(np.linalg.norm(offset, axis=1, keepdims=True), 1)
    sample = np.flatnonzero(solid)
    if len(sample) < 30:
        sample = np.arange(len(unit))
    sample = sample[:: max(1, len(sample) // 40_000)]
    pts = unit[sample]
    centres = [pts.mean(0) if len(pts) else unit[0]]
    centres[0] = pts[(pts @ centres[0]).argmax()]
    while len(centres) < MAX_INKS:
        near = (pts @ np.array(centres).T).max(1)
        far = near < 0.965  # tells a red stamp or blue signature from black print
        if far.sum() < max(30, 0.003 * len(pts)):
            break
        centres.append(pts[far][(pts[far] @ pts[far].mean(0)).argmax()])
    label = (unit @ np.array(centres).T).argmax(1)
    out = []
    for i in range(len(centres)):
        mine = label == i
        core = mine & solid if (mine & solid).sum() >= 20 else mine
        if core.any():
            out.append((mine, tuple(int(v) for v in np.median(colour[core], axis=0))))
    return out


def surroundings(im: Image.Image, dpi: float) -> Image.Image | None:
    """The colour behind the marks at each spot.

    Bold headings can cover more than half of their surroundings, so lean towards
    the brighter side on light pages and the darker side on dark ones.
    """
    size = (round(im.width * 32 / dpi), round(im.height * 32 / dpi))
    if min(size) < 16:
        return None
    small = im.resize(size, Image.Resampling.BOX)
    light = np.median(np.asarray(small.convert("L"))) > 110
    rank = ImageFilter.RankFilter(9, 56 if light else 24)
    return small.filter(rank).filter(ImageFilter.GaussianBlur(1.5))


def split(im: Image.Image, dpi: float, around: Image.Image) -> Layers | None:
    """Separate marks from their surroundings. `im` is L or RGB at mask resolution."""
    base = around.resize(im.size, Image.Resampling.BILINEAR)
    # Coloured marks can be as bright as the paper, so take the largest channel.
    diff = ImageChops.difference(im, base)
    if im.mode == "RGB":
        r, g, b = diff.split()
        diff = ImageChops.lighter(ImageChops.lighter(r, g), b)
    off = np.asarray(diff)
    counts = np.bincount(off.reshape(-1), minlength=256)
    strong = counts[41:].sum()
    if strong < off.size * 0.0005:
        return None
    typical = 41 + int(np.searchsorted(np.cumsum(counts[41:]), strong * 0.75))
    mark = off > max(30, min(60, typical * 0.45))
    mark &= _around(mark) >= 3  # lone pixels are noise, and expensive to store
    if not 0.0005 < mark.mean() < 0.4:
        return None

    x = np.asarray(im)
    if x.ndim == 2:
        x = x[..., None]
    where = np.flatnonzero(mark.reshape(-1))
    flat = x.reshape(-1, x.shape[2])[where].astype(np.float32)
    under = np.asarray(base).reshape(-1, x.shape[2])[where].astype(np.float32)
    solid = (_around(mark, "edge") >= 8).reshape(-1)[where]
    inks = []
    for mine, colour in _inks(flat - under, flat, solid):
        sheet = np.full(mark.size, 255, np.uint8)
        sheet[where[mine]] = 0
        inks.append((colour, Image.frombytes("L", im.size, sheet.tobytes()).convert(
            "1", dither=Image.Dither.NONE)))

    # Pixels touching a mark are tinted by it, so leave them out of the paper.
    clear = (_around(mark) == 0).astype(np.float32)
    kb = max(1, round(dpi / 75))
    back, n = _cells(x.astype(np.float32), clear, kb)
    back = np.clip(np.round(_fill(back, n, max(1, kb * kb * 0.25))), 0, 255).astype(np.uint8)
    paper = tuple(int(v) for v in np.median(back.reshape(-1, x.shape[2]), axis=0))
    return Layers(inks, Image.fromarray(back[..., 0] if x.shape[2] == 1 else back), paper)


def combine(size: tuple[int, int], inks, back) -> Image.Image:
    """What a viewer shows, for judging the result. `back` is a picture or a colour."""
    if isinstance(back, Image.Image):
        out = back.resize(size, Image.Resampling.BILINEAR)
    else:
        out = Image.new("L" if len(back) == 1 else "RGB", size, back if len(back) > 1 else back[0])
    for colour, mask in inks:
        cover = ImageChops.invert(mask.convert("L").resize(size, Image.Resampling.BOX))
        out.paste(colour if len(colour) > 1 else colour[0], (0, 0), cover)
    return out
