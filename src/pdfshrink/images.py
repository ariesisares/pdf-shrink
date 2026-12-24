"""Image recompression.

Works on *raw samples* in the image's own colour space, so ICC profiles, CMYK
values, Separation tints and Decode arrays keep exactly the meaning they had.
Nothing in this module touches the PDF object model, which makes `encode` safe
to run on worker threads.
"""

from __future__ import annotations

import io
import struct
from dataclasses import dataclass, field

import mozjpeg_lossless_optimization as mozjpeg
from PIL import Image, ImageChops, ImageFile

# PDFs legitimately contain very large scans; still refuse absurd ones.
Image.MAX_IMAGE_PIXELS = 400_000_000
# Progressive JPEGs are buffered whole; noisy pages outgrow the default guess.
ImageFile.MAXBLOCK = 16 * 1024 * 1024

MODES = {1: "L", 3: "RGB", 4: "CMYK"}


@dataclass(frozen=True)
class Quality:
    """One point on the size/fidelity scale."""

    dpi: int  # target resolution for photos and colour scans
    jpeg: int  # JPEG quality, 1-95
    mono_dpi: int = 300  # target for pure black-and-white images


@dataclass
class ImageJob:
    """Everything needed to re-encode one image, detached from the PDF."""

    kind: str  # "jpeg", "jpx", "raw" or "mono"
    data: bytes
    width: int
    height: int
    original_size: int  # bytes currently used in the file
    components: int = 1
    bits: int = 8
    palette: bytes | None = None  # base-space palette for Indexed images
    palette_components: int = 3
    is_smask: bool = False
    to_gray: bool = False  # caller has checked the colour space is RGB
    lossless_only: bool = False
    dpi: float | None = None  # effective resolution on the page, if known


@dataclass
class ImageResult:
    data: bytes
    width: int
    height: int
    filter: str  # "DCT", "Flate" or "CCITT"
    components: int
    bits: int = 8
    palette: bytes | None = None
    parms: dict = field(default_factory=dict)
    opaque: bool = False  # soft mask is fully opaque and can be dropped


def _target_size(job: ImageJob, target_dpi: float) -> tuple[int, int]:
    # Resizing by less than ~15% costs sharpness and saves next to nothing.
    if not job.dpi or job.dpi <= target_dpi * 1.15:
        return job.width, job.height
    scale = target_dpi / job.dpi
    return max(1, round(job.width * scale)), max(1, round(job.height * scale))


def _unpack(job: ImageJob) -> Image.Image:
    """Turn undecorated PDF samples into a PIL image holding the same numbers."""
    size = (job.width, job.height)
    data = job.data
    if job.palette is not None:
        raw = "P" if job.bits == 8 else f"P;{job.bits}"
        im = Image.frombytes("P", size, data, "raw", raw)
        n = job.palette_components
        entries = [job.palette[i : i + n] for i in range(0, len(job.palette) - n + 1, n)]
        entries += [bytes(n)] * (256 - len(entries))
        # Expand each output channel through its own lookup table.
        index = Image.frombytes("L", size, im.tobytes())
        bands = [index.point([e[c] for e in entries]) for c in range(n)]
        return bands[0] if n == 1 else Image.merge(MODES[n], bands)
    if job.bits == 16:
        data, bits = data[::2], 8
    else:
        bits = job.bits
    if bits == 8:
        need = job.width * job.height * job.components
        if len(data) < need:
            raise ValueError("image data is truncated")
        return Image.frombytes(MODES[job.components], size, data[:need])
    if job.components != 1:
        raise ValueError("packed multi-component samples are not supported")
    if bits == 1:
        return Image.frombytes("1", size, data, "raw", "1").convert("L")
    return Image.frombytes("L", size, data, "raw", f"L;{bits}")


def _png_stream(im: Image.Image, bits: int) -> bytes:
    """Deflate with PNG row predictors (what PDF calls Predictor 15)."""
    buf = io.BytesIO()
    kwargs = {"bits": bits} if im.mode == "P" else {}
    im.save(buf, "PNG", compress_level=9, **kwargs)
    png, pos, out = buf.getvalue(), 8, []
    while pos < len(png):
        (length,) = struct.unpack(">I", png[pos : pos + 4])
        if png[pos + 4 : pos + 8] == b"IDAT":
            out.append(png[pos + 8 : pos + 8 + length])
        pos += 12 + length
    return b"".join(out)


def _predictor(colors: int, bits: int, columns: int) -> dict:
    return {"Predictor": 15, "Colors": colors, "BitsPerComponent": bits, "Columns": columns}


def _flate(im: Image.Image) -> ImageResult | None:
    if im.mode == "CMYK":  # PNG has no CMYK; JPEG handles these
        return None
    if im.mode == "RGB":
        colors = im.getcolors(256)
        if colors:
            # Few distinct colours (screenshots, charts): an exact palette.
            table = [c for _, c in sorted(colors, reverse=True)]
            lut = {c: i for i, c in enumerate(table)}
            r, g, b = im.split()
            index = _exact_index(im, table, lut)
            bits = 1 if len(table) <= 2 else 2 if len(table) <= 4 else 4 if len(table) <= 16 else 8
            palette = b"".join(bytes(c) for c in table)
            index.putpalette(palette + bytes(768 - len(palette)))
            data = _png_stream(index, bits)
            return ImageResult(
                data, *im.size, "Flate", 1, bits, palette, _predictor(1, bits, im.width)
            )
    n = len(im.getbands())
    return ImageResult(_png_stream(im, 8), *im.size, "Flate", n, 8, None, _predictor(n, 8, im.width))


def _exact_index(im: Image.Image, table: list, lut: dict) -> Image.Image:
    pal = Image.new("P", (1, 1))
    flat = [v for c in table for v in c]
    # Pad with the first colour so quantize can only land on real entries.
    pal.putpalette(flat + list(table[0]) * (256 - len(table)))
    index = im.quantize(palette=pal, dither=Image.Dither.NONE)
    if ImageChops.difference(index.convert("RGB"), im).getbbox():
        # quantize is approximate for near-identical colours; map exactly.
        px = im.tobytes()
        data = bytes(lut[(px[i], px[i + 1], px[i + 2])] for i in range(0, len(px), 3))
        index = Image.frombytes("P", im.size, data)
    else:
        # Padding entries duplicate colour 0; fold them back onto it.
        n = len(table)
        folded = Image.frombytes("L", im.size, index.tobytes()).point(
            [i if i < n else 0 for i in range(256)]
        )
        index = Image.frombytes("P", im.size, folded.tobytes())
    return index


def _jpeg(im: Image.Image, quality: int) -> ImageResult:
    buf = io.BytesIO()
    kwargs = {}
    if im.mode == "CMYK":
        # Pillow writes CMYK inverted (the Adobe convention); PDF reads the
        # stored samples literally, so pre-invert to keep them unchanged.
        im = ImageChops.invert(im)
    elif im.mode == "RGB":
        kwargs["subsampling"] = "4:2:0" if quality < 80 else "4:2:2"
    im.save(buf, "JPEG", quality=quality, optimize=True, progressive=True, **kwargs)
    return ImageResult(buf.getvalue(), *im.size, "DCT", len(im.getbands()))


def repack(r: ImageResult) -> ImageResult:
    """Squeeze a JPEG a little further without touching a single pixel."""
    if r.filter == "DCT" and r.components != 4:
        try:
            r.data = min(r.data, mozjpeg.optimize(r.data), key=len)
        except ValueError:
            pass
    return r


def _ccitt(im: Image.Image) -> ImageResult:
    """Group 4 fax encoding: the best widely-readable codec for line art."""
    buf = io.BytesIO()
    im.save(buf, "TIFF", compression="group4", strip_size=2**31 - 1)
    tif = Image.open(io.BytesIO(buf.getvalue()))
    offsets, counts = tif.tag_v2[273], tif.tag_v2[279]
    if len(offsets) != 1:
        raise ValueError("expected a single strip")
    data = buf.getvalue()[offsets[0] : offsets[0] + counts[0]]
    white_is_zero = tif.tag_v2[262] == 0
    return ImageResult(
        data, *im.size, "CCITT", 1, 1, None,
        {"K": -1, "Columns": im.width, "Rows": im.height, "BlackIs1": not white_is_zero},
    )


def _encode_mono(job: ImageJob, q: Quality) -> ImageResult | None:
    im = Image.frombytes("1", (job.width, job.height), job.data, "raw", "1")
    size = _target_size(job, q.mono_dpi)
    if size != im.size:
        im = im.convert("L").resize(size, Image.Resampling.BOX).point(
            [0] * 128 + [255] * 128, "1"
        )
    best = _ccitt(im)
    return best if len(best.data) < job.original_size * 0.95 else None


def jpx_components(data: bytes) -> int:
    return len(Image.open(io.BytesIO(data)).getbands())


def _load(job: ImageJob, size: tuple[int, int], tight: bool = False) -> Image.Image:
    if job.kind == "raw":
        return _unpack(job)
    im = Image.open(io.BytesIO(job.data))
    if job.kind == "jpeg":
        if im.size != (job.width, job.height):
            raise ValueError("JPEG header disagrees with the PDF")
        if size != im.size:
            k = 1.2 if tight else 2  # cheap DCT-domain prescale
            im.draft(None, (int(size[0] * k), int(size[1] * k)))
    im.load()
    if im.mode not in ("L", "RGB", "CMYK"):
        raise ValueError(f"unsupported image mode {im.mode}")
    if len(im.getbands()) != job.components:
        raise ValueError("component count disagrees with the PDF")
    if im.mode == "CMYK" and job.kind == "jpeg":
        im = ImageChops.invert(im)  # undo Pillow's inversion: back to raw samples
    return im


def encode(job: ImageJob, q: Quality) -> ImageResult | None:
    """Return a smaller encoding of the image, or None to leave it alone."""
    if job.kind == "mono":
        return _encode_mono(job, q)

    size = _target_size(job, q.dpi)
    im = _load(job, size)

    if job.is_smask and im.getextrema() == (255, 255):
        return ImageResult(b"", *im.size, "Flate", 1, opaque=True)
    if job.to_gray and im.mode == "RGB":
        im = im.convert("L")

    candidates: list[ImageResult] = []
    if job.kind == "raw" and im.mode == "RGB" and size != im.size and im.getcolors(256):
        # Flat graphics blur and *grow* when resampled, so also try them as-is.
        candidates.append(_flate(im))
    if size != im.size:
        im = im.resize(size, Image.Resampling.LANCZOS, reducing_gap=3.0)
    if not job.lossless_only:
        # Soft masks define edges, where JPEG ringing shows up as halos.
        quality = max(q.jpeg, 75) if job.is_smask else q.jpeg
        candidates.append(_jpeg(im, quality))
    if job.kind == "raw":
        flat = _flate(im)
        if flat:
            candidates.append(flat)
    if not candidates:
        return None
    best = min(candidates, key=lambda r: len(r.data) + len(r.palette or b""))
    # Prefer pixel-exact output when it costs barely more than JPEG.
    for r in candidates:
        if r.filter == "Flate" and len(r.data) <= len(best.data) * 1.15:
            best = r
            break
    # Another lossy generation has to earn its keep.
    threshold = 0.97 if best.filter == "Flate" else 0.9
    if len(best.data) + len(best.palette or b"") >= job.original_size * threshold:
        return None
    return best
