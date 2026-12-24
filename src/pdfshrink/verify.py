"""Render both files and compare them, page by page."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import pypdfium2 as pdfium
from PIL import Image, ImageChops

MAX_PAGES = 200  # longer documents are sampled evenly
RENDER_EDGE = 640
CELL = 10  # pixels averaged per comparison cell
TOLERANCE = 32  # of 255; compression noise averages out well below this


def _thumb(page, gray: bool, detail: int = 1) -> Image.Image:
    scale = RENDER_EDGE * detail / max(page.get_width(), page.get_height(), 1)
    im = page.render(scale=scale).to_pil().convert("L" if gray else "RGB")
    return im.reduce(CELL * detail)


def page_difference(a, b, gray: bool = False, detail: int = 1) -> int:
    x, y = _thumb(a, gray, detail), _thumb(b, gray, detail)
    if x.size != y.size:
        return 255
    extrema = ImageChops.difference(x, y).getextrema()
    return extrema[1] if gray else max(hi for _, hi in extrema)


def looks_same(original: Path, candidate: Path, password: str = "", gray: bool = False,
               progress: Callable[[float], None] = lambda f: None, tolerance: int = TOLERANCE,
               detail: int = 1) -> bool:
    try:
        a = pdfium.PdfDocument(original, password=password or None)
    except pdfium.PdfiumError:
        return False
    try:
        b = pdfium.PdfDocument(candidate, password=password or None)
    except pdfium.PdfiumError:
        a.close()
        return False
    try:
        count = len(a)
        if count != len(b):
            return False
        step = max(1.0, count / MAX_PAGES)
        for n in range(min(count, MAX_PAGES)):
            i = int(n * step)
            pa, pb = a[i], b[i]
            try:
                if page_difference(pa, pb, gray, detail) > tolerance:
                    return False
            finally:
                pa.close()
                pb.close()
            progress((n + 1) / min(count, MAX_PAGES))
        return True
    except pdfium.PdfiumError:
        return False
    finally:
        a.close()
        b.close()
