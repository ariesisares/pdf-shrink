import io
import os
import zlib
from pathlib import Path

import build
import pikepdf
import pypdfium2 as pdfium
import pytest
from fontTools.ttLib import TTFont
from pikepdf import Array, Dictionary, Name
from test_images import difference

from pdfshrink import engine, verify
from pdfshrink.engine import CompressError, Options, PasswordNeeded, SignedDocument, compress

FONT = next((p for p in map(Path, (
    os.path.expandvars(r"%WINDIR%\Fonts\arial.ttf"),
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/Library/Fonts/Arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)) if p.exists()), None)
needs_font = pytest.mark.skipif(FONT is None, reason="no system TrueType font")


def composite_font(pdf, text):
    """Embed the whole font as Identity-H, as many office exporters do."""
    data = FONT.read_bytes()
    tt = TTFont(io.BytesIO(data))
    cmap, order = tt.getBestCmap(), tt.getReverseGlyphMap()
    gids = [order[cmap[ord(c)]] for c in text]
    scale = 1000 / tt["head"].unitsPerEm
    widths = Array()
    for g in gids:
        widths.extend([g, Array([round(tt["hmtx"][tt.getGlyphName(g)][0] * scale)])])
    file = pdf.make_stream(data, Length1=len(data))
    desc = pdf.make_indirect(Dictionary(
        Type=Name.FontDescriptor, FontName=Name("/Test"), Flags=4, FontBBox=[-500, -300, 1500, 1100],
        ItalicAngle=0, Ascent=900, Descent=-200, CapHeight=700, StemV=80, FontFile2=file))
    cid = pdf.make_indirect(Dictionary(
        Type=Name.Font, Subtype=Name.CIDFontType2, BaseFont=Name("/Test"), CIDToGIDMap=Name.Identity,
        CIDSystemInfo=Dictionary(Registry=b"Adobe", Ordering=b"Identity", Supplement=0),
        FontDescriptor=desc, W=widths))
    font = pdf.make_indirect(Dictionary(
        Type=Name.Font, Subtype=Name.Type0, BaseFont=Name("/Test"),
        Encoding=Name("/Identity-H"), DescendantFonts=[cid]))
    return font, "".join(f"{g:04x}" for g in gids)


def simple_font(pdf):
    data = FONT.read_bytes()
    tt = TTFont(io.BytesIO(data))
    cmap, scale = tt.getBestCmap(), 1000 / tt["head"].unitsPerEm
    widths = [round(tt["hmtx"][cmap.get(ord(bytes([c]).decode("cp1252", "replace")), ".notdef")][0] * scale)
              for c in range(32, 256)]
    desc = pdf.make_indirect(Dictionary(
        Type=Name.FontDescriptor, FontName=Name("/Test"), Flags=32, FontBBox=[-500, -300, 1500, 1100],
        ItalicAngle=0, Ascent=900, Descent=-200, CapHeight=700, StemV=80,
        FontFile2=pdf.make_stream(data, Length1=len(data))))
    return pdf.make_indirect(Dictionary(
        Type=Name.Font, Subtype=Name.TrueType, BaseFont=Name("/Test"), FirstChar=32, LastChar=255,
        Widths=widths, Encoding=Name.WinAnsiEncoding, FontDescriptor=desc))


def text_page(pdf, font, shown, **kw):
    lines = "".join(f"1 0 0 1 20 {460 - i * 30} Tm {shown} Tj " for i in range(14))
    return build.page(pdf, {}, f"BT /F1 22 Tf {lines} ET",
                      resources={"/Font": Dictionary(F1=font)}, **kw)


@needs_font
def test_composite_font_is_subset_and_text_survives(tmp_path):
    pdf = pikepdf.new()
    text = "Quarterly résumé 2026 & more"
    font, hexed = composite_font(pdf, text)
    text_page(pdf, font, f"<{hexed}>")
    src = tmp_path / "a.pdf"
    pdf.save(src)
    r = compress(src)
    assert r.fonts == 1 and not r.notes and r.new_size < r.original_size * 0.15
    assert difference(src, r.output) <= 1


@needs_font
def test_text_inside_forms_and_annotations_counts_as_used(tmp_path):
    pdf = pikepdf.new()
    font, _ = composite_font(pdf, "abcWXYZ")
    _, body = composite_font(pdf, "abc")
    _, ann = composite_font(pdf, "WXYZ")
    p = text_page(pdf, font, f"<{body}>")
    ap = pdf.make_stream(f"BT /Z 60 Tf 5 20 Td <{ann}> Tj ET".encode(),  # no /Subtype on purpose
                         BBox=[0, 0, 300, 100], Resources=Dictionary(Font=Dictionary(Z=font)))
    p.obj.Annots = Array([pdf.make_indirect(Dictionary(
        Type=Name.Annot, Subtype=Name.Stamp, Rect=[90, 300, 390, 400], F=4, AP=Dictionary(N=ap)))])
    src = tmp_path / "a.pdf"
    pdf.save(src)
    r = compress(src)
    assert r.fonts == 1 and not r.notes and difference(src, r.output) <= 1


@needs_font
def test_simple_font(tmp_path):
    pdf = pikepdf.new()
    text_page(pdf, simple_font(pdf), "(Caf\\351 \\200 100 \\223quoted\\224 fi)")
    src = tmp_path / "a.pdf"
    pdf.save(src)
    r = compress(src)
    assert r.fonts == 1 and not r.notes and difference(src, r.output) <= 1


@needs_font
def test_fonts_for_fillable_forms_are_kept_whole(tmp_path):
    pdf = pikepdf.new()
    font = simple_font(pdf)
    text_page(pdf, font, "(Name:)")
    pdf.Root.AcroForm = Dictionary(Fields=[], DR=Dictionary(Font=Dictionary(F1=font)))
    src = tmp_path / "a.pdf"
    pdf.save(src)
    assert compress(src).fonts == 0


def test_duplicates_from_merged_files_collapse(tmp_path):
    pdf = pikepdf.new()
    for _ in range(5):
        build.page(pdf, {"Im": build.rgb_jpeg(pdf)})
    src = tmp_path / "a.pdf"
    pdf.save(src)
    one = compress(build.single(tmp_path / "b.pdf", build.rgb_jpeg)).new_size
    r = compress(src)
    assert r.new_size < one * 1.1 and difference(src, r.output) <= 9


def test_private_data_goes_and_user_content_stays(tmp_path):
    pdf = pikepdf.new()
    p = build.page(pdf, {"Im": build.rgb_jpeg(pdf)})
    p.obj.PieceInfo = Dictionary(App=Dictionary(Private=pdf.make_stream(os.urandom(300_000))))
    p.obj.Annots = Array([Dictionary(Type=Name.Annot, Subtype=Name.Link, Rect=[0, 0, 50, 50],
                                     A=Dictionary(S=Name.URI, URI=b"https://example.com"))])
    pdf.docinfo["/Title"] = "Kept"
    pdf.attachments["note.txt"] = b"attached"
    with pdf.open_outline() as outline:
        outline.root.append(pikepdf.OutlineItem("Chapter", 0))
    src = tmp_path / "a.pdf"
    pdf.save(src)
    with pikepdf.open(compress(src).output) as out:
        assert "/PieceInfo" not in out.pages[0]
        assert out.pages[0].Annots[0].A.URI == b"https://example.com" or \
            str(out.pages[0].Annots[0].A.URI) == "https://example.com"
        assert str(out.docinfo["/Title"]) == "Kept"
        assert out.attachments["note.txt"].get_file().read_bytes() == b"attached"
        with out.open_outline() as outline:
            assert outline.root[0].title == "Chapter"


def test_inherited_resources(tmp_path):
    pdf = pikepdf.new()
    p = build.page(pdf, {"Im": build.rgb_jpeg(pdf)})
    pdf.Root.Pages.Resources = p.obj.Resources
    del p.obj["/Resources"]
    src = tmp_path / "a.pdf"
    pdf.save(src)
    r = compress(src, options=Options("strong"))
    assert not r.notes and r.new_size < r.original_size * 0.15
    assert difference(src, r.output) <= 14


def test_encrypted_file_stays_encrypted(tmp_path):
    src = build.single(tmp_path / "a.pdf", build.rgb_jpeg,
                       encryption=pikepdf.Encryption(user="pw", owner="own"))
    with pytest.raises(PasswordNeeded):
        compress(src)
    r = compress(src, options=Options(password="pw"))
    with pytest.raises(pikepdf.PasswordError):
        pikepdf.open(r.output)
    pdfium.PdfDocument(r.output, password="pw").close()


def test_signed_file_is_refused_unless_allowed(tmp_path):
    pdf = pikepdf.new()
    build.page(pdf, {"Im": build.rgb_jpeg(pdf)})
    pdf.Root.Sig = pdf.make_indirect(Dictionary(Type=Name.Sig, ByteRange=[0, 1, 2, 3], Contents=b"x"))
    src = tmp_path / "a.pdf"
    pdf.save(src)
    with pytest.raises(SignedDocument):
        compress(src)
    assert compress(src, options=Options(allow_signed=True)).output


def test_bad_input(tmp_path):
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"not a pdf")
    with pytest.raises(CompressError):
        compress(bad)
    with pytest.raises(CompressError):
        compress(tmp_path / "missing.pdf")


def test_corrupt_image_is_left_alone(tmp_path):
    def broken(pdf):
        return build.image(pdf, build.jpeg(build.photo(800, 900))[:9000], 800, 900,
                           Name.DeviceRGB, filt=Name.DCTDecode)
    pdf = pikepdf.new()
    build.page(pdf, {"Im": broken(pdf)})
    build.page(pdf, {"Im": build.rgb_jpeg(pdf)})
    src = tmp_path / "a.pdf"
    pdf.save(src)
    assert compress(src).output


def test_second_run_does_not_degrade_again(tmp_path):
    src = build.single(tmp_path / "a.pdf", build.rgb_jpeg)
    first = compress(src).output
    again = compress(first)
    assert again.status == "no_gain" and again.output is None


def test_names_do_not_collide_and_no_leftovers(tmp_path):
    src = build.single(tmp_path / "a.pdf", build.rgb_jpeg)
    a, b = compress(src).output, compress(src).output
    assert a != b
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a-compressed-2.pdf", "a-compressed.pdf", "a.pdf"]


def test_visible_damage_triggers_the_fallback(tmp_path, monkeypatch):
    """If an encoder ever goes wrong, the user must not receive that file."""
    src = build.single(tmp_path / "a.pdf", build.rgb_jpeg)
    good = engine._apply

    def sabotage(pdf, obj, job, r):
        good(pdf, obj, job, r)
        obj.Decode = Array([1, 0] * 3)

    monkeypatch.setattr(engine, "_apply", sabotage)
    r = compress(src)
    assert r.output is None or difference(src, r.output) <= verify.TOLERANCE


def test_missing_glyphs_are_detected(tmp_path, monkeypatch):
    if FONT is None:
        pytest.skip("no system TrueType font")
    pdf = pikepdf.new()
    font, hexed = composite_font(pdf, "Text that must not vanish")
    text_page(pdf, font, f"<{hexed}>")
    src = tmp_path / "a.pdf"
    pdf.save(src)
    monkeypatch.setattr(engine.fonts, "_composite_gids", lambda d, c: set())
    r = compress(src)
    assert r.fonts == 0 and (r.output is None or r.notes)


def test_uncompressed_streams_are_packed(tmp_path):
    pdf = pikepdf.new()
    build.page(pdf, {}, "0 0 1 RG " + " ".join(f"{i} 0 m {i} 500 l S" for i in range(400)) * 20)
    src = tmp_path / "a.pdf"
    pdf.save(src, compress_streams=False, stream_decode_level=pikepdf.StreamDecodeLevel.none)
    assert zlib and compress(src).new_size < src.stat().st_size * 0.1
