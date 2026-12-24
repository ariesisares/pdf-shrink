"""Fitting documents under a size limit, whatever makes them large."""

import io
import random

import build
import numpy as np
import pikepdf
import pypdfium2 as pdfium
import pytest
from PIL import Image, ImageDraw, ImageFont
from pikepdf import Name as N

from pdfshrink import fit, layers
from pdfshrink.engine import Options, compress


def scan(seed, dpi=200, stamp=True):
    """A page of text on tinted, noisy paper, with a red stamp."""
    w, h, k = int(8.27 * dpi), int(11.69 * dpi), dpi / 200
    im = Image.new("RGB", (w, h), (244, 240, 230))
    d = ImageDraw.Draw(im)
    font, rnd = ImageFont.load_default(26 * k), random.Random(seed)
    letters = "abcdefghijklmnopqrstuvwxyz0123456789     "
    d.text((150 * k, 90 * k), f"Agreement {seed}", font=ImageFont.load_default(60 * k), fill=(20, 20, 30))
    for y in range(int(220 * k), int(h - 200 * k), int(62 * k)):
        d.text((150 * k, y), "".join(rnd.choice(letters) for _ in range(85)), font=font, fill=(30, 30, 40))
    if stamp:
        d.ellipse([w * 0.6, h * 0.75, w * 0.85, h * 0.75 + w * 0.25], outline=(205, 30, 35), width=int(10 * k))
    noise = np.random.default_rng(seed).normal(0, 5, (h, w, 1))
    return Image.fromarray(np.clip(np.asarray(im) + noise, 0, 255).astype(np.uint8))


def scans(path, count, dpi=200):
    pdf = pikepdf.new()
    for i in range(count):
        im = scan(i, dpi)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=88)
        x = build.image(pdf, buf.getvalue(), *im.size, N.DeviceRGB, filt=N.DCTDecode)
        page = pdf.add_blank_page(page_size=(595, 842))
        page.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im=x))
        page.Contents = pdf.make_stream(b"q 595 0 0 842 0 0 cm /Im Do Q")
    pdf.save(path)
    return path


def drawing(path, pages=3, curves=9000, heavy=None):
    pdf, rnd = pikepdf.new(), random.Random(4)
    for p in range(pages):
        page = pdf.add_blank_page(page_size=(600, 400))
        n = curves if heavy is None or p in heavy else 5
        s = [f"{rnd.random():.3f} 0.2 0.6 RG {rnd.random() * 600:.3f} {rnd.random() * 400:.3f} m "
             f"{rnd.random() * 600:.3f} {rnd.random() * 400:.3f} l S" for _ in range(n)]
        page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F=pikepdf.Dictionary(
            Type=N.Font, Subtype=N.Type1, BaseFont=N.Helvetica)))
        page.Contents = pdf.make_stream(
            ("0.2 w " + "\n".join(s) + f"\nBT /F 20 Tf 20 370 Td (Sheet {p}) Tj ET").encode())
        page.Annots = pdf.make_indirect(pikepdf.Array([pikepdf.Dictionary(
            Type=N.Annot, Subtype=N.Link, Rect=[10, 10, 60, 30],
            A=pikepdf.Dictionary(S=N.URI, URI=pikepdf.String("https://example.com")))]))
    pdf.save(path)
    return path


def render(path, page=0, scale=1.5):
    doc = pdfium.PdfDocument(path)
    try:
        return doc[page].render(scale=scale).to_pil().convert("RGB")
    finally:
        doc.close()


def text(path, page=0):
    doc = pdfium.PdfDocument(path)
    try:
        return doc[page].get_textpage().get_text_range()
    finally:
        doc.close()


@pytest.mark.parametrize("limit", [400_000, 150_000])
def test_scans_fit_and_use_the_budget(tmp_path, limit):
    src = scans(tmp_path / "a.pdf", 5)
    r = compress(src, options=Options(target_bytes=limit))
    assert r.status == "ok" and limit * 0.8 < r.new_size <= limit
    assert not any("hard to read" in n for n in r.notes)


def test_layers_keep_print_sharp_and_stamps_red(tmp_path):
    src = scans(tmp_path / "a.pdf", 2)
    r = compress(src, options=Options(target_bytes=70_000))
    with pikepdf.open(r.output) as pdf:
        assert pdf.pages[0].Resources.XObject.Im.Subtype == N.Form
    a, b = (np.asarray(render(p, scale=2), int) for p in (src, r.output))
    h, w = a.shape[:2]
    red = (a[..., 0] - a[..., 1] > 110)
    assert red.sum() > 500
    assert (b[red][:, 0] - b[red][:, 1]).mean() > 90, "the stamp is still red"
    black = a.max(2) < 90
    assert abs(b[black][:, 0] - b[black][:, 2]).mean() < 25, "print is not tinted by it"
    judge = fit._Judge(render(src, scale=1.8), 130)
    assert judge.loss(render(r.output, scale=1.8)) < 0.25


def test_heading_is_not_mistaken_for_paper():
    im = scan(1)
    parts = layers.split(im, 200, layers.surroundings(im, 200))
    back = np.asarray(parts.back.convert("L"))
    assert back.min() > 150, "nothing dark is left behind in the background"


def test_heavy_drawing_becomes_a_picture_and_keeps_links(tmp_path):
    src = drawing(tmp_path / "a.pdf")
    assert src.stat().st_size > 400_000
    r = compress(src, options=Options(target_bytes=250_000))
    assert r.status == "ok" and r.new_size <= 250_000 and any("pictures" in n for n in r.notes)
    with pikepdf.open(r.output) as pdf:
        assert all(str(p.Annots[0].A.URI) == "https://example.com" for p in pdf.pages)


def test_only_the_heavy_page_is_redrawn(tmp_path):
    src = drawing(tmp_path / "a.pdf", pages=4, curves=20_000, heavy={2})
    r = compress(src, options=Options(target_bytes=200_000))
    assert r.status == "ok" and "1 detailed page was" in r.notes[0]
    assert [bool(text(r.output, i).strip()) for i in range(4)] == [True, True, False, True]


@pytest.mark.parametrize("rotate,box", [(90, None), (270, [50, 40, 500, 300]), (0, [50, 40, 500, 300])])
def test_redrawn_pages_keep_rotation_and_crop(tmp_path, rotate, box):
    src = drawing(tmp_path / "a.pdf", pages=1)
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        pdf.pages[0].Rotate = rotate
        if box:
            pdf.pages[0].CropBox = pikepdf.Array(box)
        pdf.save(src)
    r = compress(src, options=Options(target_bytes=90_000))
    assert r.status == "ok"
    a, b = render(src), render(r.output)
    assert a.size == b.size and fit._Judge(a, 108).loss(b) < 0.45


def test_text_only_file_already_under_after_packing_stays_text(tmp_path):
    pdf = pikepdf.new()
    page = pdf.add_blank_page(page_size=(400, 400))
    page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F=pikepdf.Dictionary(
        Type=N.Font, Subtype=N.Type1, BaseFont=N.Helvetica)))
    page.Contents = pdf.make_stream(b"BT /F 12 Tf 20 200 Td (Hello) Tj ET " + b"% padding\n" * 9000)
    pdf.save(tmp_path / "a.pdf", compress_streams=False)
    r = compress(tmp_path / "a.pdf", options=Options(target_bytes=20_000))
    assert r.status == "ok" and "Hello" in text(r.output) and not r.notes


def test_encrypted_scan_fits(tmp_path):
    scans(tmp_path / "p.pdf", 2)
    with pikepdf.open(tmp_path / "p.pdf") as pdf:
        pdf.save(tmp_path / "a.pdf", encryption=pikepdf.Encryption(user="x", owner="y"))
    r = compress(tmp_path / "a.pdf", options=Options(target_bytes=120_000, password="x"))
    assert r.status == "ok" and r.new_size <= 120_000
    with pytest.raises(pikepdf.PasswordError):
        pikepdf.open(r.output)


def test_noisy_page_saves_as_jpeg():
    from pdfshrink import images
    noise = Image.fromarray(np.random.default_rng(1).integers(0, 255, (900, 900, 3), np.uint8))
    assert images._jpeg(noise, 93).data


def test_split_keeps_every_page_within_the_limit(tmp_path):
    src = scans(tmp_path / "a.pdf", 6, dpi=150)
    whole = compress(src, options=Options(target_bytes=60_000))
    assert whole.suggest_split >= 2 and any("hard to read" in n for n in whole.notes)
    r = compress(src, options=Options(target_bytes=60_000, split_into=whole.suggest_split))
    assert r.status == "ok" and len(r.parts) == whole.suggest_split
    assert not any("hard to read" in n for n in r.notes)
    pages = 0
    for part in r.parts:
        with pikepdf.open(part) as pdf:
            pages += len(pdf.pages)
        assert (tmp_path / part).stat().st_size <= 60_000
    assert pages == 6
    assert not list(tmp_path.glob(".pdfshrink*"))


def test_split_parts_keep_the_password(tmp_path):
    scans(tmp_path / "p.pdf", 2, dpi=100)
    with pikepdf.open(tmp_path / "p.pdf") as pdf:
        pdf.save(tmp_path / "a.pdf", encryption=pikepdf.Encryption(user="x", owner="y"))
    r = compress(tmp_path / "a.pdf", options=Options(target_bytes=60_000, password="x", split_into=2))
    for part in r.parts:
        with pytest.raises(pikepdf.PasswordError):
            pikepdf.open(part)
