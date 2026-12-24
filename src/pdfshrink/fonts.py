"""Font subsetting: drop glyphs the document can never show.

Glyph numbers are always retained, so text strings, widths and encodings in the
PDF stay valid without being rewritten. Any construct that is not fully
understood makes the font (or the whole document) ineligible.
"""

from __future__ import annotations

import io
import logging

import pikepdf
from fontTools import agl, subset
from fontTools.encodings.StandardEncoding import StandardEncoding
from fontTools.ttLib import TTFont
from pikepdf import Name

logging.getLogger("fontTools").setLevel(logging.ERROR)

MIN_FONT_BYTES = 12_000
TEXT_OPS = "q Q Tf Tj TJ ' \" gs"
KEEP_TABLES = {
    "glyf", "loca", "head", "hhea", "hmtx", "maxp", "cvt ", "fpgm", "prep",
    "cmap", "post", "name", "OS/2", "vhea", "vmtx",
}


class Unsupported(Exception):
    pass


def _key(obj) -> tuple[int, int]:
    return obj.objgen


def page_resources(page):
    """The page's resources, following inheritance from parent nodes."""
    node = page.obj
    for _ in range(64):
        if node is None or Name.Resources in node:
            break
        node = node.get(Name.Parent)
    return node.get(Name.Resources) if node is not None else None


def _content_streams(pdf):
    """Yield (stream-or-page, resources) for everything that can draw text."""
    for page in pdf.pages:
        yield page, page_resources(page)
    for obj in pdf.objects:
        if isinstance(obj, pikepdf.Stream):
            # Some producers omit /Subtype on appearance streams, so go by /BBox.
            if Name.BBox in obj and obj.get(Name.PatternType, 1) == 1 and Name.ShadingType not in obj:
                yield obj, obj.get(Name.Resources)
        elif isinstance(obj, pikepdf.Dictionary) and obj.get(Name.Subtype) == Name.Type3:
            procs = obj.get(Name.CharProcs)
            for proc in (procs.values() if procs is not None else ()):
                yield proc, obj.get(Name.Resources)


def _used_codes(pdf) -> dict[tuple[int, int], set[int]]:
    """Two-byte codes shown with each composite font, over the whole file."""
    used: dict[tuple[int, int], set[int]] = {}
    for stream, resources in _content_streams(pdf):
        try:
            ops = pikepdf.parse_content_stream(stream, TEXT_OPS)
        except pikepdf.PdfError as e:
            raise Unsupported(str(e)) from e
        fonts = resources.get(Name.Font) if resources is not None else None
        states = resources.get(Name.ExtGState) if resources is not None else None
        current, stack = None, []
        for operands, operator in ops:
            op = str(operator)
            if op == "q":
                stack.append(current)
            elif op == "Q":
                current = stack.pop() if stack else current
            elif op == "gs":
                state = states.get(operands[0]) if states is not None else None
                if state is not None and Name.Font in state:
                    raise Unsupported("font set through a graphics state")
            elif op == "Tf":
                font = fonts.get(operands[0]) if fonts is not None else None
                if font is None:
                    raise Unsupported("text uses a font that is not in its resources")
                if not font.is_indirect and font.get(Name.Subtype) == Name.Type0:
                    raise Unsupported("composite font stored inline")
                current = used.setdefault(_key(font), set()) if font.is_indirect else set()
            else:
                if current is None:
                    raise Unsupported("text drawn with an inherited font")
                last = operands[-1]
                for s in last if op == "TJ" else (last,):
                    if isinstance(s, pikepdf.String):
                        raw = bytes(s)
                        current.update(
                            (raw[i] << 8) | raw[i + 1] for i in range(0, len(raw) - 1, 2)
                        )
    return used


def _single_byte_gids(font: TTFont, pdf_font) -> set[int]:
    """Every glyph any of the 256 codes of a simple font could reach."""
    names: set[str] = set(StandardEncoding)
    chars: set[int] = set(range(256))
    for codec in ("cp1252", "mac_roman"):
        chars.update(map(ord, bytes(range(256)).decode(codec, "ignore")))
    encoding = pdf_font.get(Name.Encoding)
    if isinstance(encoding, pikepdf.Dictionary):
        for item in encoding.get(Name.Differences, []):
            if isinstance(item, pikepdf.Name):
                names.add(str(item)[1:])
    for name in names:
        chars.update(map(ord, agl.toUnicode(name)))
    order = {name: i for i, name in enumerate(font.getGlyphOrder())}
    gids = {order[n] for n in names if n in order}
    if "cmap" in font:
        for table in font["cmap"].tables:
            for code, name in table.cmap.items():
                low = code & 0xFF
                if code in chars or (0xF000 <= code <= 0xF0FF) or (table.platformID == 1 and low == code):
                    gids.add(order[name])
    if len(gids) < 2:
        raise Unsupported("no usable character map")
    return gids


def _subset(data: bytes, gids_for) -> bytes:
    # lazy=True avoids parsing megabytes of tables that are about to go.
    font = TTFont(io.BytesIO(data), lazy=True, recalcTimestamp=False, recalcBBoxes=False)
    if "glyf" not in font:
        raise Unsupported("not a TrueType outline font")
    gids = gids_for(font)
    for tag in list(font.keys()):
        if tag not in KEEP_TABLES and tag != "GlyphOrder":
            del font[tag]
    options = subset.Options()
    options.retain_gids = True
    options.notdef_outline = True
    options.recommended_glyphs = False
    options.glyph_names = "post" in font and font["post"].formatType == 2.0
    options.legacy_cmap = options.symbol_cmap = True
    options.name_IDs, options.name_languages = ["*"], ["*"]
    options.name_legacy = True
    options.recalc_bounds = options.recalc_average_width = options.recalc_max_context = False
    options.prune_unicode_ranges = options.prune_codepage_ranges = False
    options.drop_tables = []
    options.passthrough_tables = True
    subsetter = subset.Subsetter(options)
    limit = font["maxp"].numGlyphs
    subsetter.populate(gids={g for g in gids if g < limit} | {0})
    if "cmap" in font:
        order = font.getGlyphOrder()
        wanted = {order[g] for g in gids if g < limit}
        subsetter.populate(
            unicodes={c for t in font["cmap"].tables for c, n in t.cmap.items() if n in wanted}
        )
    subsetter.subset(font)
    out = io.BytesIO()
    font.save(out, reorderTables=False)
    return out.getvalue()


def _composite_gids(descendant, codes: set[int]) -> set[int]:
    mapping = descendant.get(Name.CIDToGIDMap)
    if isinstance(mapping, pikepdf.Stream):
        raw = mapping.read_bytes()
        return {(raw[c * 2] << 8) | raw[c * 2 + 1] for c in codes if c * 2 + 1 < len(raw)}
    return codes


def subset_fonts(pdf: pikepdf.Pdf) -> int:
    """Subset embedded TrueType fonts in place. Returns how many shrank."""
    form = pdf.Root.get(Name.AcroForm)
    protected: set[tuple[int, int]] = set()
    if form is not None and Name.DR in form:
        # Form fields can show any character the user types later.
        protected = {_key(f) for f in (form.DR.get(Name.Font) or {}).values()}

    # font file -> list of callables giving the glyphs one PDF font needs
    wanted: dict[tuple[int, int], list] = {}
    files: dict[tuple[int, int], pikepdf.Stream] = {}
    blocked: set[tuple[int, int]] = set()
    used = None

    for obj in pdf.objects:
        if not isinstance(obj, pikepdf.Dictionary) or isinstance(obj, pikepdf.Stream):
            continue
        subtype = obj.get(Name.Subtype)
        if subtype == Name.Type0:
            descendants = obj.get(Name.DescendantFonts)
            if not descendants:
                continue
            holder = descendants[0]
        elif subtype == Name.TrueType:
            holder = obj
        else:
            continue
        descriptor = holder.get(Name.FontDescriptor)
        file = descriptor.get(Name.FontFile2) if descriptor is not None else None
        if not isinstance(file, pikepdf.Stream):
            continue
        key = _key(file)
        files[key] = file
        if _key(obj) in protected:
            blocked.add(key)
        elif subtype == Name.TrueType:
            wanted.setdefault(key, []).append(lambda f, o=obj: _single_byte_gids(f, o))
        elif obj.get(Name.Encoding) in (Name("/Identity-H"), Name("/Identity-V")):
            if used is None:
                try:
                    used = _used_codes(pdf)
                except Unsupported:
                    used = False
            if used is False:
                blocked.add(key)
            else:
                gids = _composite_gids(holder, used.get(_key(obj), set()))
                wanted.setdefault(key, []).append(lambda f, g=gids: g)
        else:
            blocked.add(key)

    count = 0
    for key, getters in wanted.items():
        file = files[key]
        raw_size = len(file.read_raw_bytes())
        if key in blocked or raw_size < MIN_FONT_BYTES:
            continue
        try:
            data = file.read_bytes()
            new = _subset(data, lambda f: set().union(*(g(f) for g in getters)))
        except Exception:  # malformed fonts are common; keep the original
            continue
        if len(new) < len(data) * 0.95:
            file.write(new)
            file[Name.Length1] = len(new)
            count += 1
    return count
