"""The compression pipeline: open, optimise, write, verify."""

from __future__ import annotations

import hashlib
import math
import os
import tempfile
import zlib
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import pikepdf
from pikepdf import Name

from . import fit, fonts, images, verify
from .images import ImageJob, ImageResult, Quality

PRESETS: dict[str, Quality] = {
    "light": Quality(dpi=200, jpeg=82),
    "balanced": Quality(dpi=144, jpeg=66),
    "strong": Quality(dpi=96, jpeg=46, mono_dpi=200),
}

# Gentle to severe; safer steps to fall back on when a page looks different.
LADDER: list[Quality] = [
    Quality(220, 85), Quality(200, 80), Quality(175, 74), Quality(150, 68),
    Quality(130, 61), Quality(115, 54), Quality(100, 47, 200), Quality(85, 40, 200),
    Quality(72, 33, 200), Quality(60, 27, 150),
]

WORKERS = max(2, min(12, (os.cpu_count() or 4) - 1))
MAX_PIXELS_IN_FLIGHT = 160_000_000

Progress = Callable[[float, str], None]


class CompressError(Exception):
    """A problem worth showing to the user as-is."""


class PasswordNeeded(CompressError):
    pass


class SignedDocument(CompressError):
    pass


@dataclass
class Options:
    preset: str = "balanced"
    target_bytes: int | None = None  # overrides the preset when set
    grayscale: bool = False
    allow_signed: bool = False
    password: str = ""
    split_into: int = 1  # with a target: write this many files, each within it


@dataclass
class Result:
    status: str  # "ok", "no_gain" or "above_target"
    original_size: int
    new_size: int
    output: str | None = None
    images: int = 0
    fonts: int = 0
    notes: list[str] = field(default_factory=list)
    parts: list[str] = field(default_factory=list)  # every file, when split
    suggest_split: int = 0  # files needed to stay readable, if one is not enough


# --------------------------------------------------------------- opening


def _open(path: Path, password: str) -> pikepdf.Pdf:
    try:
        return pikepdf.open(path, password=password)
    except pikepdf.PasswordError as e:
        raise PasswordNeeded("Wrong password" if password else "Password needed") from e
    except pikepdf.PdfError as e:
        raise CompressError("This file is damaged or is not a PDF") from e
    except OSError as e:
        raise CompressError(f"Can't open the file: {e.strerror or e}") from e


def _is_signed(pdf: pikepdf.Pdf) -> bool:
    return any(
        isinstance(o, pikepdf.Dictionary) and Name.ByteRange in o and Name.Contents in o
        for o in pdf.objects
    )


# ------------------------------------------------------- image placement


def _multiply(m, n):
    a, b, c, d, e, f = m
    g, h, i, j, k, l = n
    return (a * g + b * i, a * h + b * j, c * g + d * i, c * h + d * j,
            e * g + f * i + k, e * h + f * j + l)


def _placements(pdf: pikepdf.Pdf) -> dict[tuple[int, int], tuple[float, float]]:
    """Largest printed size, in inches, at which each image appears."""
    sizes: dict[tuple[int, int], tuple[float, float]] = {}
    parsed: dict[tuple[int, int], list] = {}

    def operators(stream, key):
        if key in parsed:
            return parsed[key]
        try:
            ops = [
                (str(op), list(args))
                for args, op in pikepdf.parse_content_stream(stream, "q Q cm Do")
            ]
        except pikepdf.PdfError:
            ops = []
        if key is not None:
            parsed[key] = ops
        return ops

    def walk(stream, key, resources, base, depth, seen):
        xobjects = resources.get(Name.XObject) if resources is not None else None
        if xobjects is None:
            return
        ctm, stack = base, []
        for op, args in operators(stream, key):
            if op == "q":
                stack.append(ctm)
            elif op == "Q":
                ctm = stack.pop() if stack else ctm
            elif op == "cm":
                try:
                    ctm = _multiply([float(v) for v in args], ctm)
                except (TypeError, ValueError):
                    continue
            elif args:
                x = xobjects.get(args[0])
                if not isinstance(x, pikepdf.Stream):
                    continue
                if x.get(Name.Subtype) == Name.Image:
                    w, h = math.hypot(ctm[0], ctm[1]) / 72, math.hypot(ctm[2], ctm[3]) / 72
                    ow, oh = sizes.get(x.objgen, (0, 0))
                    sizes[x.objgen] = (max(w, ow), max(h, oh))
                elif x.get(Name.Subtype) == Name.Form and depth < 12:
                    m = ctm
                    if Name.Matrix in x:
                        m = _multiply([float(v) for v in x.Matrix], ctm)
                    # The same form at the same scale adds no information.
                    mark = (x.objgen, *(round(v, 2) for v in m[:4]))
                    if mark not in seen:
                        seen.add(mark)
                        walk(x, x.objgen, x.get(Name.Resources, resources), m, depth + 1, seen)

    for page in pdf.pages:
        unit = float(page.obj.get(Name.UserUnit, 1))
        walk(page, None, fonts.page_resources(page), (unit, 0, 0, unit, 0, 0), 0, set())
    return sizes


# --------------------------------------------------------------- images


def _color_space(cs) -> dict | None:
    """Describe a colour space we can handle, else None."""
    if isinstance(cs, pikepdf.Name):
        n = {"/DeviceGray": 1, "/G": 1, "/CalGray": 1, "/DeviceRGB": 3, "/RGB": 3,
             "/CalRGB": 3, "/DeviceCMYK": 4, "/CMYK": 4}.get(str(cs))
        return n and {"n": n, "rgb": n == 3}
    if not isinstance(cs, pikepdf.Array) or not len(cs):
        return None
    family = str(cs[0])
    if family in ("/CalGray", "/Separation"):
        return {"n": 1, "rgb": False}
    if family == "/CalRGB":
        return {"n": 3, "rgb": True}
    if family == "/DeviceN" and len(cs[1]) == 1:
        return {"n": 1, "rgb": False}
    if family == "/ICCBased":
        n = int(cs[1].get(Name.N, 0))
        if n == 3 and cs[1].read_bytes()[16:20] != b"RGB ":
            return None  # e.g. a Lab profile, which JPEG's transform would hurt
        return {"n": n, "rgb": n == 3} if n in (1, 3, 4) else None
    if family in ("/Indexed", "/I"):
        base = _color_space(cs[1])
        if not base or "palette" in base:
            return None
        table = cs[3]
        table = table.read_bytes() if isinstance(table, pikepdf.Stream) else bytes(table)
        return {"n": 1, "rgb": base["rgb"], "palette": table[: (int(cs[2]) + 1) * base["n"]],
                "base": cs[1], "base_n": base["n"]}
    return None


def _filters(obj) -> list[str]:
    f = obj.get(Name.Filter)
    if f is None:
        return []
    return [str(f)] if isinstance(f, pikepdf.Name) else [str(x) for x in f]


GENERIC = {"/FlateDecode", "/Fl", "/LZWDecode", "/LZW", "/ASCII85Decode", "/A85",
           "/ASCIIHexDecode", "/AHx", "/RunLengthDecode", "/RL"}


def _make_job(obj, inches, is_smask: bool, options: Options, q: Quality) -> ImageJob | None:
    width, height = int(obj.get(Name.Width, 0)), int(obj.get(Name.Height, 0))
    if width * height < 64 or isinstance(obj.get(Name.Mask), pikepdf.Array):
        return None
    if Name.Matte in obj or int(obj.get(Name.SMaskInData, 0)):
        return None
    smask = obj.get(Name.SMask)
    if isinstance(smask, pikepdf.Stream) and Name.Matte in smask:
        return None

    filters = _filters(obj)
    raw_size = len(obj.read_raw_bytes())
    if raw_size < 600:
        return None
    stencil = bool(obj.get(Name.ImageMask, False))
    bits = 1 if stencil else int(obj.get(Name.BitsPerComponent, 8))
    cs = {"n": 1, "rgb": False} if stencil else _color_space(obj.get(Name.ColorSpace))
    has_decode = Name.Decode in obj
    dpi = None
    if inches and min(inches) > 0:
        dpi = min(width / inches[0], height / inches[1])
    common = dict(width=width, height=height, original_size=raw_size, is_smask=is_smask, dpi=dpi)

    if filters == ["/CCITTFaxDecode"]:
        # Already compact; only worth touching when the scan is oversized.
        if stencil or has_decode or not dpi or dpi <= q.mono_dpi * 1.15:
            return None
        if obj.get(Name.ColorSpace) != Name.DeviceGray:
            return None
        im = pikepdf.PdfImage(obj).as_pil_image().convert("1")
        return ImageJob("mono", im.tobytes(), bits=1, **common)

    if filters and filters[-1] in ("/DCTDecode", "/DCT"):
        data = obj.read_raw_bytes()
        if filters[:-1] in (["/FlateDecode"], ["/Fl"]):
            data = zlib.decompress(data)
        elif len(filters) > 1:
            return None
        if not cs or "palette" in cs or bits != 8 or "ColorTransform" in str(obj.get(Name.DecodeParms)):
            return None
        return ImageJob("jpeg", data, components=cs["n"],
                        to_gray=options.grayscale and cs["rgb"] and not has_decode, **common)

    if filters == ["/JPXDecode"]:
        if Name.ColorSpace in obj and (not cs or "palette" in cs):
            return None
        data = obj.read_raw_bytes()
        n = cs["n"] if cs else images.jpx_components(data)
        return ImageJob("jpx", data, components=n,
                        to_gray=options.grayscale and n == 3, **common)

    if not set(filters) <= GENERIC or not cs:
        return None
    if bits == 1 and cs["n"] == 1:
        need = (width + 7) // 8 * height
        data = obj.read_bytes()
        return ImageJob("mono", data[:need], bits=1, **common) if len(data) >= need else None
    if "palette" in cs and has_decode:
        return None
    return ImageJob("raw", obj.read_bytes(), components=cs["n"], bits=bits,
                    palette=cs.get("palette"), palette_components=cs.get("base_n", 3),
                    to_gray=options.grayscale and cs["rgb"] and not has_decode, **common)


def _apply(pdf, obj, job: ImageJob, r: ImageResult) -> None:
    space = obj.get(Name.ColorSpace)
    if isinstance(space, pikepdf.Array) and str(space[0]) in ("/Indexed", "/I") and job.kind == "raw":
        space = space[1]
    if job.kind == "jpx" and space is None:
        space = {1: Name.DeviceGray, 3: Name.DeviceRGB, 4: Name.DeviceCMYK}[job.components]
    if job.to_gray:
        space = Name.DeviceGray
    if r.palette is not None:
        space = pikepdf.Array(
            [Name.Indexed, space, len(r.palette) // 3 - 1, pikepdf.String(r.palette)]
        )
    names = {"DCT": Name.DCTDecode, "Flate": Name.FlateDecode, "CCITT": Name.CCITTFaxDecode}
    parms = pikepdf.Dictionary({f"/{k}": v for k, v in r.parms.items()}) if r.parms else None
    obj.write(r.data, filter=names[r.filter], decode_parms=parms)
    obj.Width, obj.Height, obj.BitsPerComponent = r.width, r.height, r.bits
    if not obj.get(Name.ImageMask, False):
        obj.ColorSpace = space
    if job.kind == "jpx" and Name.Decode in obj:
        del obj.Decode  # ignored for JPEG 2000, but would apply to JPEG


def _shrink_images(pdf, options: Options, q: Quality, progress: Progress) -> int:
    all_images = [
        o for o in pdf.objects
        if isinstance(o, pikepdf.Stream) and o.get(Name.Subtype) == Name.Image
    ]
    if not all_images:
        return 0
    sizes = _placements(pdf)
    parents: dict[tuple[int, int], list] = {}
    for o in all_images:
        for key in (Name.SMask, Name.Mask):
            m = o.get(key)
            if isinstance(m, pikepdf.Stream):
                if key == Name.SMask:
                    parents.setdefault(m.objgen, []).append(o)
                if o.objgen in sizes:
                    a, b = sizes[o.objgen], sizes.get(m.objgen, (0, 0))
                    sizes[m.objgen] = (max(a[0], b[0]), max(a[1], b[1]))

    changed = done = in_flight = 0
    pending: deque = deque()

    def finish():
        nonlocal changed, done, in_flight
        obj, job, future = pending.popleft()
        in_flight -= job.width * job.height
        try:
            r = future.result()
        except Exception:  # undecodable image: leave the original untouched
            r = None
        if r is not None and r.opaque:
            if Name.Decode not in obj:
                for parent in parents[obj.objgen]:
                    del parent.SMask
                changed += 1
        elif r is not None:
            _apply(pdf, obj, job, r)
            changed += 1
        done += 1
        progress(done / len(all_images), "Compressing images")

    with ThreadPoolExecutor(WORKERS) as pool:
        for obj in all_images:
            try:
                job = _make_job(obj, sizes.get(obj.objgen), obj.objgen in parents, options, q)
            except Exception:
                job = None
            if job is None:
                done += 1
                continue
            pending.append((obj, job, pool.submit(images.encode, job, q)))
            in_flight += job.width * job.height
            while pending and (in_flight > MAX_PIXELS_IN_FLIGHT or len(pending) > WORKERS * 2):
                finish()
        while pending:
            finish()
    return changed


# ------------------------------------------------------------ structure


def _strip_private_data(pdf) -> None:
    """Remove editor leftovers that no viewer uses.

    The document's own metadata, bookmarks, links, forms, tags and attachments
    are deliberately kept.
    """
    root = pdf.Root.objgen
    for obj in pdf.objects:
        if not isinstance(obj, (pikepdf.Dictionary, pikepdf.Stream)):
            continue
        keys = [Name.PieceInfo]
        if obj.get(Name.Type) == Name.Page:
            keys += [Name.Thumb, Name.Metadata]
        elif isinstance(obj, pikepdf.Stream) and obj.get(Name.Subtype) in (Name.Image, Name.Form):
            keys += [Name.Metadata, Name.Alternates, Name.OPI]
        elif obj.objgen != root:
            keys = keys[:1]
        for key in keys:
            if key in obj:
                del obj[key]


def _merge_duplicates(pdf) -> int:
    """Point every copy of an identical font, image or profile at one object."""
    merged = 0
    for _ in range(4):  # file -> descriptor -> descendant -> font
        first: dict[bytes, pikepdf.Object] = {}
        replace: dict[tuple[int, int], pikepdf.Object] = {}
        for obj in pdf.objects:
            if isinstance(obj, pikepdf.Stream):
                if Name.StructParent in obj or Name.StructParents in obj:
                    continue
                if obj.get(Name.Type) in (Name.Metadata, Name.XRef, Name.ObjStm):
                    continue
                body = obj.read_raw_bytes()
                head = pikepdf.Dictionary({k: v for k, v in obj.items() if k != "/Length"})
                digest = hashlib.sha256(head.unparse() + b"\0" + body).digest()
            elif isinstance(obj, pikepdf.Dictionary):
                if obj.get(Name.Type) not in (Name.Font, Name.FontDescriptor, Name.ExtGState):
                    continue
                digest = hashlib.sha256(b"dict" + obj.unparse(resolved=True)).digest()
            else:
                continue
            if digest in first:
                replace[obj.objgen] = first[digest]
            else:
                first[digest] = obj
        if not replace:
            break
        merged += len(replace)

        def fix(container):
            items = (
                container.items() if isinstance(container, (pikepdf.Dictionary, pikepdf.Stream))
                else enumerate(container)
            )
            for key, value in list(items):
                if not isinstance(value, pikepdf.Object):
                    continue
                if value.is_indirect:
                    if value.objgen in replace:
                        container[key] = replace[value.objgen]
                elif isinstance(value, (pikepdf.Dictionary, pikepdf.Array)):
                    fix(value)

        for obj in pdf.objects:
            if isinstance(obj, (pikepdf.Dictionary, pikepdf.Array, pikepdf.Stream)):
                fix(obj)
    return merged


def _recompress_streams(pdf, progress: Progress) -> None:
    """Re-deflate page content, fonts and the like at the highest level."""
    streams = [
        o for o in pdf.objects
        if isinstance(o, pikepdf.Stream) and o.get(Name.Subtype) != Name.Image
        and o.get(Name.Type) not in (Name.XRef, Name.ObjStm, Name.Metadata)
        and set(_filters(o)) <= GENERIC
    ]
    pending: deque = deque()

    def finish():
        obj, raw_size, future = pending.popleft()
        data = future.result()
        if len(data) < raw_size * 0.99:
            obj.write(data, filter=Name.FlateDecode)

    with ThreadPoolExecutor(WORKERS) as pool:
        for i, obj in enumerate(streams):
            try:
                raw_size = len(obj.read_raw_bytes())
                if raw_size < 128:
                    continue
                data = obj.read_bytes()
            except pikepdf.PdfError:
                continue
            pending.append((obj, raw_size, pool.submit(zlib.compress, data, 9)))
            if len(pending) > WORKERS * 4:
                finish()
            if i % 50 == 0:
                progress(i / len(streams), "Packing")
        while pending:
            finish()


# ------------------------------------------------------------- pipeline


def _attempt(source: Path, dest: Path, options: Options, q: Quality | None,
             subset: bool, progress: Progress) -> tuple[int, int, int]:
    """One full pass. `q=None` leaves images alone. Returns size, images, fonts."""
    with _open(source, options.password) as pdf:
        _strip_private_data(pdf)
        try:
            pdf.remove_unreferenced_resources()
        except pikepdf.PdfError:
            pass
        _merge_duplicates(pdf)
        n_images = n_fonts = 0
        if q is not None:
            n_images = _shrink_images(
                pdf, options, q, lambda f, s: progress(0.05 + f * 0.7, s)
            )
        if subset:
            progress(0.76, "Trimming fonts")
            n_fonts = fonts.subset_fonts(pdf)
        _recompress_streams(pdf, lambda f, s: progress(0.8 + f * 0.1, s))
        progress(0.92, "Saving")
        size = _save(pdf, dest)
    return size, n_images, n_fonts


# --------------------------------------------------------- fit to a size

GOOD_ENOUGH = 0.22  # average loss up to which text is kept as text at any cost
RENDER_DPI = 200
MAX_RENDER_EDGE = 3400


def _use_sheets(pdf, obj, sheets: fit.Sheets) -> None:
    """Turn an image into a form that paints a background and sharp inks over it."""
    space = obj.get(Name.ColorSpace)
    n = len(sheets.inks[0][0])
    if isinstance(space, pikepdf.Array) and str(space[0]) in ("/Indexed", "/I"):
        space = space[1]
    if space is None or (n == 1 and _color_space(space)["n"] != 1):
        space = Name.DeviceGray if n == 1 else Name.DeviceRGB

    def paint(colour) -> str:
        return " ".join(f"{v / 255:.3f}" for v in colour) + (" g" if n == 1 else " rg")

    parts, resources = [], pikepdf.Dictionary()
    if isinstance(sheets.back, ImageResult):
        r = sheets.back
        resources["/B"] = pdf.make_stream(
            r.data, Type=Name.XObject, Subtype=Name.Image, Width=r.width, Height=r.height,
            BitsPerComponent=8, ColorSpace=space, Filter=Name.DCTDecode, Interpolate=True)
        parts.append("/B Do")
    else:
        parts.append(f"{paint(sheets.back)} 0 0 1 1 re f")
    for i, (colour, r) in enumerate(sheets.inks):
        resources[f"/M{i}"] = pdf.make_stream(
            r.data, Type=Name.XObject, Subtype=Name.Image, Width=r.width, Height=r.height,
            BitsPerComponent=1, ImageMask=True, Filter=Name.CCITTFaxDecode,
            DecodeParms=pikepdf.Dictionary({f"/{k}": v for k, v in r.parms.items()}))
        parts.append(f"{paint(colour)} /M{i} Do")
    for key in list(obj.keys()):
        if key not in ("/Length", "/Filter", "/DecodeParms", "/OC", "/StructParent"):
            del obj[key]
    obj.write(" ".join(parts).encode())
    obj.Type, obj.Subtype, obj.BBox = Name.XObject, Name.Form, pikepdf.Array([0, 0, 1, 1])
    obj.Resources = pikepdf.Dictionary(XObject=resources)


def _menus(pdf, options: Options, budget: int, layered: bool, progress: Progress):
    """Encodings for every image we can handle, plus the bytes they use now."""
    found = [o for o in pdf.objects
             if isinstance(o, pikepdf.Stream) and o.get(Name.Subtype) == Name.Image]
    sizes = _placements(pdf)
    masks: set = set()
    for o in found:
        for key in (Name.SMask, Name.Mask):
            m = o.get(key)
            if isinstance(m, pikepdf.Stream):
                masks.add((m.objgen, key == Name.SMask))
                if o.objgen in sizes:
                    a, b = sizes[o.objgen], sizes.get(m.objgen, (0, 0))
                    sizes[m.objgen] = (max(a[0], b[0]), max(a[1], b[1]))
    area = {o.objgen: max(0.05, min(400.0, w * h)) for o in found
            for w, h in [sizes.get(o.objgen, (2, 2))]}
    whole = sum(area.values()) or 1
    out: list = []
    pending: deque = deque()
    flight = done = 0
    low = Quality(1, 1, 1)  # so that even modest fax scans are considered

    def finish():
        nonlocal flight, done
        obj, job, future = pending.popleft()
        flight -= job.width * job.height
        done += 1
        progress(done / len(found), "Compressing images")
        try:
            out.append((obj.objgen, future.result()))
        except Exception:  # undecodable image: leave it untouched
            pass

    with ThreadPoolExecutor(WORKERS) as pool:
        for obj in found:
            try:
                job = _make_job(obj, sizes.get(obj.objgen), (obj.objgen, True) in masks, options, low)
            except Exception:
                job = None
            if job is None:
                done += 1
                continue
            space = _color_space(obj.get(Name.ColorSpace)) if Name.ColorSpace in obj else None
            single = isinstance(space, dict) and str(
                obj.ColorSpace[0] if isinstance(obj.ColorSpace, pikepdf.Array) else ""
            ) in ("/Separation", "/DeviceN")
            split = layered and not single and not any(
                k in obj for k in (Name.SMask, Name.Mask, Name.Decode, Name.ImageMask)
            ) and not any(objgen == obj.objgen for objgen, _ in masks)
            here = area[obj.objgen]
            pending.append((obj, job, pool.submit(
                fit.build_menu, job, here, budget * here / whole, split)))
            flight += job.width * job.height
            while pending and (flight > MAX_PIXELS_IN_FLIGHT or len(pending) > WORKERS * 2):
                finish()
        while pending:
            finish()
    return out


def _heavy_pages(pdf, enough: int) -> list[int]:
    """Pages whose drawings and text take the most bytes, until `enough` are covered."""
    weight = []
    for i, page in enumerate(pdf.pages):
        seen, total = set(), 0

        def add(stream):
            nonlocal total
            if not isinstance(stream, pikepdf.Stream) or stream.objgen in seen:
                return
            seen.add(stream.objgen)
            if stream.get(Name.Subtype) == Name.Image:
                return
            total += len(stream.read_raw_bytes())
            for x in (stream.get(Name.Resources) or {}).get("/XObject", {}).values():
                add(x)

        contents = page.obj.get(Name.Contents)
        for s in contents if isinstance(contents, pikepdf.Array) else [contents]:
            add(s)
        resources = fonts.page_resources(page)
        for x in (resources.get(Name.XObject) if resources is not None else None) or {}:
            add(resources.XObject[x])
        weight.append((total, i))
    chosen, covered = [], 0
    for total, i in sorted(weight, reverse=True):
        if covered >= enough or total < 12_000:
            break
        chosen.append(i)
        covered += total
    return sorted(chosen) if covered >= enough else []


def _flatten(base: Path, dest: Path, options: Options, pages: list[int], progress: Progress) -> None:
    """Replace the given pages with pictures of themselves. Links and forms stay."""
    import pypdfium2 as pdfium

    with _open(base, options.password) as pdf:
        doc = pdfium.PdfDocument(base, password=options.password or None)
        try:
            everything = len(pages) == len(pdf.pages)
            for done, i in enumerate(pages):
                shown = doc[i]
                shown.set_rotation(0)
                x0, y0, x1, y1 = shown.get_bbox()
                unit = float(pdf.pages[i].obj.get(Name.UserUnit, 1))
                scale = min(RENDER_DPI / 72 * unit, MAX_RENDER_EDGE / max(x1 - x0, y1 - y0))
                im = shown.render(scale=scale, may_draw_forms=False, draw_annots=False).to_pil()
                shown.close()
                im = im.convert("L" if options.grayscale else "RGB")
                r = images._jpeg(im, 93)
                picture = pdf.make_stream(
                    r.data, Type=Name.XObject, Subtype=Name.Image, Width=r.width, Height=r.height,
                    ColorSpace=Name.DeviceGray if im.mode == "L" else Name.DeviceRGB,
                    BitsPerComponent=8, Filter=Name.DCTDecode)
                page = pdf.pages[i].obj
                page.Contents = pdf.make_stream(
                    f"q {x1 - x0:.4f} 0 0 {y1 - y0:.4f} {x0:.4f} {y0:.4f} cm /Im Do Q".encode())
                page.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im=picture))
                for key in (Name.StructParents, Name.Group):
                    if key in page:
                        del page[key]
                progress((done + 1) / len(pages), "Drawing pages")
            if everything:
                for key in (Name.StructTreeRoot, Name.MarkInfo, Name.OCProperties):
                    if key in pdf.Root:
                        del pdf.Root[key]
        finally:
            doc.close()
        _save(pdf, dest)


def _save(pdf, dest: Path) -> int:
    pdf.save(dest, object_stream_mode=pikepdf.ObjectStreamMode.generate, compress_streams=True,
             encryption=True if pdf.is_encrypted else None)
    return dest.stat().st_size


def _repack(choice: fit.Choice) -> None:
    data = choice.data.back if isinstance(choice.data, fit.Sheets) else choice.data
    if isinstance(data, ImageResult) and data.filter == "DCT" and not data.opaque:
        before = len(data.data)
        images.repack(data)
        choice.size += len(data.data) - int(before * fit.PACKED)


@dataclass
class _Fitted:
    path: Path
    size: int
    images: int
    loss: float
    readable: bool
    parts: int = 1  # files of this size it would take to stay readable


def _fill_budget(base: Path, dest: Path, options: Options, target: int, layered: bool,
                 progress: Progress) -> _Fitted:
    """Re-encode the images of `base` so that the file comes out just under target."""
    before = base.stat().st_size
    with _open(base, options.password) as pdf:
        menus = _menus(pdf, options, target, layered, lambda f, s: progress(f * 0.9, s))
    fixed = before - sum(m.job.original_size for _, m in menus)
    clear = sum(m.clear or m.job.original_size for _, m in menus)
    parts = max(1, math.ceil((clear * 1.08 + fixed) / target))
    budget, packed = target - fixed - 200, set()
    best = None
    for _ in range(5):
        picked, _ = fit.share_out([m for _, m in menus], budget)
        with ThreadPoolExecutor(WORKERS) as pool:
            list(pool.map(_repack, [c for c in picked if id(c) not in packed]))
        packed |= {id(c) for c in picked}
        with _open(base, options.password) as pdf:
            parents: dict = {}
            for o in pdf.objects:
                if isinstance(o, pikepdf.Stream) and isinstance(o.get(Name.SMask), pikepdf.Stream):
                    parents.setdefault(o.SMask.objgen, []).append(o)
            changed = 0
            for (objgen, menu), choice in zip(menus, picked):
                if choice.data is None:
                    continue
                obj = pdf.get_object(objgen)
                changed += 1
                if isinstance(choice.data, fit.Sheets):
                    _use_sheets(pdf, obj, choice.data)
                elif choice.data.opaque:
                    if Name.Decode not in obj:
                        for parent in parents.get(objgen, []):
                            del parent.SMask
                else:
                    _apply(pdf, obj, menu.job, choice.data)
            size = _save(pdf, dest.with_suffix(".try"))
        text = [(m, c) for (_, m), c in zip(menus, picked) if m.area > 4]
        poor = sum(m.area for m, c in text if not c.readable)
        result = _Fitted(dest, size, changed, fit.average_loss([m for _, m in menus], picked),
                         poor <= 0.1 * sum(m.area for m, _ in text), parts)
        fits = size <= target
        if best is None or (fits and (best.size > target or size > best.size)) or (
                not fits and best.size > target and size < best.size):
            best = result
            os.replace(dest.with_suffix(".try"), dest)
        if fits and size >= target * 0.985:
            break
        spent = sum(c.size for c in picked)
        if fits and spent >= sum(max(c.size for c in m.choices) for _, m in menus):
            break  # everything already at its best
        step = target - size
        if abs(step) < 200:
            step = -400
        budget += int(step * (0.95 if step > 0 else 1.05))
        if budget <= 0 and not fits:
            break
    dest.with_suffix(".try").unlink(missing_ok=True)
    progress(1.0, "Saving")
    return best


def _fit_document(source: Path, tmp: Path, options: Options, target: int,
                  progress: Progress) -> tuple[_Fitted, int, list[str]]:
    """Get under the target while keeping as much as possible, in this order:
    text as text, readable print, colour and detail."""
    def same(path, drawn=False):
        # Softness is expected here; this is after missing or wrong pictures.
        # Hairlines look bolder when drawn small, so compare drawings up close.
        return verify.looks_same(source, path, options.password, options.grayscale,
                                 tolerance=70, detail=3 if drawn else 1)

    base = tmp / "base.pdf"
    size, _, n_fonts = _attempt(source, base, options, None, True, lambda f, s: progress(f * 0.15, s))
    if n_fonts and not same(base):
        size, _, n_fonts = _attempt(source, base, options, None, False, lambda f, s: None)
    if size <= target:
        return _Fitted(base, size, 0, 0.0, True), n_fonts, []

    with _open(base, options.password) as pdf:
        pages = len(pdf.pages)
        image_bytes = sum(len(o.read_raw_bytes()) for o in pdf.objects
                          if isinstance(o, pikepdf.Stream) and o.get(Name.Subtype) == Name.Image)
        fixed = size - image_bytes
        heavy = _heavy_pages(pdf, int(fixed - target * 0.4)) if fixed > target * 0.4 else []

    plans: list[list[int]] = [[]] if fixed < target * 0.97 else []
    if heavy and len(heavy) < pages:
        plans.append(heavy)
    plans.append(list(range(pages)))
    tried: list[tuple[_Fitted, list[int]]] = []
    for n, flat in enumerate(plans):
        start, span = 0.15 + 0.7 * n / len(plans), 0.7 / len(plans)
        here = lambda f, s, start=start, span=span: progress(start + f * span, s)  # noqa: E731
        work = base
        if flat:
            work = tmp / f"flat{n}.pdf"
            _flatten(base, work, options, flat, lambda f, s: here(f * 0.4, s))
        for layered in (True, False):
            r = _fill_budget(work, tmp / f"fit{n}{int(layered)}.pdf", options, target, layered,
                             lambda f, s: here((0.4 if flat else 0) + f * (0.6 if flat else 1), s))
            if same(r.path, bool(flat)):
                tried.append((r, flat))
                break
        done = tried and tried[-1][0]
        if done and done.size <= target and (done.loss <= GOOD_ENOUGH or done.readable):
            break
        # Scans have nothing to gain from being drawn again.
        if done and not flat and fixed < target * 0.25:
            break
    if not tried:
        raise CompressError("The compressed copy didn't match the original, so it was discarded")
    fitting = [t for t in tried if t[0].size <= target]
    best, flat = min(fitting, key=lambda t: t[0].loss) if fitting else min(tried, key=lambda t: t[0].size)
    notes = []
    if flat:
        notes.append("Pages were turned into pictures to fit, so their text can't be selected"
                     if len(flat) == pages else
                     f"{len(flat)} detailed page{'s were' if len(flat) > 1 else ' was'} turned into "
                     f"picture{'s' if len(flat) > 1 else ''} to fit")
    if not best.readable or best.size > target:
        notes.append("Small text may be hard to read at this size")
        best.parts = min(pages, max(2, best.parts))
    else:
        best.parts = 1
    return best, n_fonts, notes


def unique_path(folder: Path, stem: str) -> Path:
    path, n = folder / f"{stem}-compressed.pdf", 2
    while path.exists():
        path, n = folder / f"{stem}-compressed-{n}.pdf", n + 1
    return path


def compress(source: str | Path, out_dir: str | Path | None = None,
             options: Options | None = None, progress: Progress | None = None,
             output: str | Path | None = None) -> Result:
    """Compress one PDF next to the original. The original is never modified."""
    source, options = Path(source), options or Options()
    progress = progress or (lambda f, s: None)
    folder = Path(output).parent if output else Path(out_dir) if out_dir else source.parent

    progress(0.01, "Reading")
    with _open(source, options.password) as pdf:
        if not len(pdf.pages):
            raise CompressError("This PDF has no pages")
        if not options.allow_signed and _is_signed(pdf):
            raise SignedDocument("Digitally signed. Compressing would break the signature")
    original = source.stat().st_size
    target = options.target_bytes
    if target and original <= target:
        return Result("no_gain", original, original, notes=["Already under the target size"])

    try:
        work = tempfile.TemporaryDirectory(prefix=f".pdfshrink-{os.getpid()}-", dir=folder)
    except OSError as e:
        raise CompressError("Can't write to the output folder") from e
    with work as tmp:
        if target and options.split_into > 1:
            return _split(source, folder, Path(tmp), options, target, original, progress)

        if target:
            best, n_fonts, notes = _fit_document(source, Path(tmp), options, target, progress)
            if best.size >= original * 0.99:
                return Result("no_gain", original, original, notes=["Already compact"])
            if best.size > target:
                with _open(source, options.password) as pdf:
                    if len(pdf.attachments):
                        notes.append("Attached files inside this PDF can't be compressed")
            final = Path(output) if output else unique_path(folder, source.stem)
            os.replace(best.path, final)
            progress(1.0, "Done")
            return Result("ok" if best.size <= target else "above_target", original, best.size,
                          str(final), best.images, n_fonts, notes,
                          suggest_split=best.parts if best.parts > 1 else 0)

        def attempt(q, subset=True):
            return _attempt(source, Path(tmp) / _slot(q, subset), options, q, subset,
                            lambda f, s: progress(f * 0.85, s))

        q = PRESETS[options.preset]
        stats = attempt(q)

        # Never hand back a file that looks different: compare every rendered
        # page with the original, and fall back to safer passes if it does.
        notes: list[str] = []
        plans: list[tuple[Quality | None, bool, str | None]] = [(q, True, None)]
        if stats[2]:
            plans.append((q, False, "Fonts left untouched"))
        if stats[1]:
            gentler = [step for step in LADDER if step.dpi > q.dpi * 1.1]
            plans += [(s, False, "Used gentler settings to protect quality")
                      for s in gentler[::-2]]
            plans.append((None, False, "Images and fonts left untouched"))
        for q_used, subset, note in plans:
            candidate = Path(tmp) / _slot(q_used, subset)
            if not candidate.exists():
                stats = attempt(q_used, subset)
            if stats[0] >= original * 0.99:
                if note is None:
                    return Result("no_gain", original, original, notes=["Already compact"])
                break
            if verify.looks_same(source, candidate, options.password, options.grayscale,
                                 lambda f: progress(0.88 + f * 0.11, "Checking pages")):
                if note:
                    notes.append(note)
                break
        else:
            raise CompressError("The compressed copy didn't match the original, so it was discarded")
        if stats[0] >= original * 0.99:
            return Result("no_gain", original, original, notes=["Already compact"])

        final = Path(output) if output else unique_path(folder, source.stem)
        os.replace(candidate, final)

    progress(1.0, "Done")
    return Result("ok", original, stats[0], str(final), stats[1], stats[2], notes)


def _split(source: Path, folder: Path, tmp: Path, options: Options, target: int,
           original: int, progress: Progress) -> Result:
    """Write the document as several files that each fit the target."""
    with _open(source, options.password) as pdf:
        pages = len(pdf.pages)
    count = min(options.split_into, pages)
    edges = [round(i * pages / count) for i in range(count + 1)]
    done: list[tuple[_Fitted, list[str]]] = []
    for n, (a, b) in enumerate(zip(edges, edges[1:])):
        piece, room = tmp / f"piece{n}.pdf", tmp / f"part{n}"
        room.mkdir()
        with _open(source, options.password) as pdf:
            # Trimming a copy, rather than building a new file, keeps the password.
            del pdf.pages[b:]
            del pdf.pages[:a]
            for key in (Name.Outlines, Name.StructTreeRoot, Name.MarkInfo, Name.PageLabels,
                        Name.Dests, Name.OpenAction):
                if key in pdf.Root:
                    del pdf.Root[key]
            _save(pdf, piece)
        best, _, notes = _fit_document(piece, room, options, target,
                                       lambda f, s, n=n: progress((n + f) / count, f"Part {n + 1}: {s}"))
        done.append((best, notes))
    stem, k = f"{source.stem}-compressed", 2
    while any((folder / f"{stem}-part{i + 1}.pdf").exists() for i in range(count)):
        stem, k = f"{source.stem}-compressed-{k}", k + 1
    outputs = []
    for i, (best, _) in enumerate(done):
        final = folder / f"{stem}-part{i + 1}.pdf"
        os.replace(best.path, final)
        outputs.append(str(final))
    progress(1.0, "Done")
    notes = list(dict.fromkeys(note for _, found in done for note in found))
    biggest = max(best.size for best, _ in done)
    return Result("ok" if biggest <= target else "above_target", original,
                  sum(best.size for best, _ in done), outputs[0],
                  sum(best.images for best, _ in done), 0, notes, outputs)


def _slot(q: Quality | None, subset: bool) -> str:
    return f"{q.dpi if q else 'x'}-{q.jpeg if q else 'x'}-{int(subset)}.pdf"
