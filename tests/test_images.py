import build
import pikepdf
import pypdfium2 as pdfium
import pytest
from pikepdf import Name

from pdfshrink.engine import Options, compress
from pdfshrink.verify import page_difference


def difference(a, b, gray=False):
    x, y = pdfium.PdfDocument(a), pdfium.PdfDocument(b)
    try:
        assert len(x) == len(y)
        return max(page_difference(x[i], y[i], gray) for i in range(len(x)))
    finally:
        x.close()
        y.close()


@pytest.mark.parametrize("make", build.IMAGE_KINDS, ids=lambda f: f.__name__)
@pytest.mark.parametrize("preset", ["light", "balanced", "strong"])
def test_every_image_kind_looks_the_same(tmp_path, make, preset):
    src = build.single(tmp_path / "a.pdf", make)
    before = src.read_bytes()
    r = compress(src, options=Options(preset))
    assert src.read_bytes() == before, "the original must never change"
    assert not r.notes or make in build.UNTOUCHED, r.notes
    if r.output is None:
        assert make in build.UNTOUCHED
        return
    assert r.new_size < r.original_size
    limit = {"light": 9, "balanced": 12, "strong": 14}[preset]
    assert difference(src, r.output) <= limit


def test_photo_shrinks_a_lot_and_levels_are_ordered(tmp_path):
    src = build.single(tmp_path / "a.pdf", build.rgb_jpeg)
    sizes = [compress(src, options=Options(p)).new_size for p in ("light", "balanced", "strong")]
    assert sizes == sorted(sizes, reverse=True)
    assert sizes[1] < src.stat().st_size * 0.25


def test_downsampling_uses_the_largest_placement(tmp_path):
    pdf = pikepdf.new()
    im = pdf.make_indirect(build.rgb_jpeg(pdf))
    form = pdf.make_stream(b"q 1 0 0 1 0 0 cm /Im Do Q", Type=Name.XObject, Subtype=Name.Form,
                           BBox=[0, 0, 1, 1], Matrix=[360, 0, 0, 450, 0, 0],
                           Resources=pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im=im)))
    build.page(pdf, {"Im": im}, "q 72 0 0 90 0 0 cm /Im Do Q")
    build.page(pdf, {"F": form}, "/F Do", size=(360, 450))
    src = tmp_path / "a.pdf"
    pdf.save(src)
    r = compress(src)
    with pikepdf.open(r.output) as out:
        widths = {int(o.Width) for o in out.objects
                  if isinstance(o, pikepdf.Stream) and o.get("/Subtype") == Name.Image}
    assert widths == {720}  # five inches wide at 144 dpi, not one inch


def test_flat_graphics_stay_lossless(tmp_path):
    src = build.single(tmp_path / "a.pdf", build.flat_graphic)
    with pikepdf.open(compress(src, options=Options("light")).output) as out:
        im = out.pages[0].Resources.XObject.Im
        assert im.Filter == Name.FlateDecode and im.ColorSpace[0] == Name.Indexed


def test_grayscale(tmp_path):
    src = build.single(tmp_path / "a.pdf", build.rgb_jpeg)
    r = compress(src, options=Options(grayscale=True))
    assert not r.notes and difference(src, r.output, gray=True) <= 9
    with pikepdf.open(r.output) as out:
        assert out.pages[0].Resources.XObject.Im.ColorSpace == Name.DeviceGray


def test_target_size(tmp_path):
    src = build.single(tmp_path / "a.pdf", build.rgb_jpeg)
    r = compress(src, options=Options(target_bytes=150_000))
    assert r.status == "ok" and 60_000 < r.new_size <= 150_000


def test_unreachable_target_gives_smallest(tmp_path):
    src = build.single(tmp_path / "a.pdf", build.rgb_jpeg)
    r = compress(src, options=Options(target_bytes=2_000))
    assert r.status == "above_target" and r.new_size < r.original_size * 0.1
    assert any("hard to read" in n for n in r.notes)
