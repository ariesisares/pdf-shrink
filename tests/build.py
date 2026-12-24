"""Small PDFs that exercise one feature each."""

import functools
import io
import random
import zlib

import pikepdf
from PIL import Image, ImageChops, ImageDraw, ImageFilter
from pikepdf import Array, Dictionary, Name

N = Name


@functools.lru_cache
def photo(w, h):
    """Smooth colour, edges and texture: compresses roughly like a photograph."""
    base = Image.merge("RGB", [
        Image.linear_gradient("L").resize((w, h)),
        Image.radial_gradient("L").resize((w, h)),
        Image.linear_gradient("L").rotate(90).resize((w, h)),
    ])
    d = ImageDraw.Draw(base)
    for i in range(12):
        x, y = w * (i * 37 % 100) // 100, h * (i * 61 % 100) // 100
        d.ellipse([x, y, x + w // 6, y + h // 5], fill=(i * 20, 255 - i * 15, i * 53 % 256))
    noise = Image.effect_noise((w, h), 26).filter(ImageFilter.GaussianBlur(0.6))
    return ImageChops.overlay(base, Image.merge("RGB", [noise] * 3))


def line_art(w, h):
    im = Image.new("1", (w, h), 1)
    d = ImageDraw.Draw(im)
    rnd = random.Random(1)  # irregular strokes, like scanned handwriting
    for y in range(40, h - 40, 70):
        for x in range(40, w - 60, 38):
            pts = [(x + rnd.randrange(30), y + rnd.randrange(44)) for _ in range(5)]
            d.line(pts, fill=0, width=5)
    d.rectangle([w // 2, h // 2, w - 50, h - 50], fill=0)  # asymmetric on purpose
    return im


def jpeg(im, q=95):
    b = io.BytesIO()
    im.save(b, "JPEG", quality=q, subsampling=0)
    return b.getvalue()


def image(pdf, data, w, h, cs, bpc=8, filt=N.FlateDecode, parms=None, **extra):
    if filt == N.FlateDecode:
        data = zlib.compress(data, 1)
    s = pdf.make_stream(data, Type=N.XObject, Subtype=N.Image, Width=w, Height=h,
                        BitsPerComponent=bpc, Filter=filt)
    if cs is not None:
        s.ColorSpace = cs
    if parms:
        s.DecodeParms = Dictionary(parms)
    for k, v in extra.items():
        s[f"/{k}"] = v
    return s


def page(pdf, xobjects, content=None, size=(400, 500), resources=None):
    res = Dictionary(resources or {})
    res.XObject = Dictionary({f"/{k}": v for k, v in xobjects.items()})
    if content is None:
        content = "0.8 0.9 1 rg 0 0 400 500 re f 0.7 0.1 0.2 rg " + " ".join(
            f"q 360 0 0 460 20 20 cm /{k} Do Q" for k in xobjects)
    p = pdf.add_blank_page(page_size=size)
    p.obj.Resources = res
    p.obj.Contents = pdf.make_stream(content.encode())
    return p


def single(path, make, **save):
    pdf = pikepdf.new()
    page(pdf, {"Im": make(pdf)})
    pdf.save(path, **save)
    return path


W, H = 1500, 1900


def rgb_jpeg(pdf):
    return image(pdf, jpeg(photo(W, H)), W, H, N.DeviceRGB, filt=N.DCTDecode)


def gray_jpeg(pdf):
    return image(pdf, jpeg(photo(W, H).convert("L")), W, H, N.DeviceGray, filt=N.DCTDecode)


def cmyk_jpeg(pdf):  # Adobe style: inverted samples plus a Decode array
    return image(pdf, jpeg(photo(W, H).convert("CMYK")), W, H, N.DeviceCMYK, filt=N.DCTDecode,
                 Decode=Array([1, 0] * 4))


def cmyk_jpeg_plain(pdf):  # literal samples, no Decode
    im = ImageChops.invert(photo(W, H).convert("CMYK"))
    return image(pdf, jpeg(im), W, H, N.DeviceCMYK, filt=N.DCTDecode)


def cmyk_raw(pdf):
    return image(pdf, photo(W, H).convert("CMYK").tobytes(), W, H, N.DeviceCMYK)


def rgb_raw(pdf):
    return image(pdf, photo(W, H).tobytes(), W, H, N.DeviceRGB)


def rgb16_raw(pdf):
    raw = photo(600, 700).tobytes()
    return image(pdf, bytes(b for v in raw for b in (v, v)), 600, 700, N.DeviceRGB, bpc=16)


def indexed(pdf):
    im = photo(W, H).quantize(200)
    pal = bytes(im.getpalette()[: 200 * 3])
    return image(pdf, im.tobytes(), W, H, Array([N.Indexed, N.DeviceRGB, 199, pikepdf.String(pal)]))


def indexed4(pdf):
    im = photo(1600, H).quantize(16)
    px = im.tobytes()
    packed = bytes((px[i] << 4) | px[i + 1] for i in range(0, len(px), 2))
    pal = bytes(im.getpalette()[:48])
    return image(pdf, packed, 1600, H, Array([N.Indexed, N.DeviceRGB, 15, pikepdf.String(pal)]), bpc=4)


def flat_graphic(pdf):
    im = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(im)
    for i in range(400):
        d.rectangle([i * 97 % W, i * 53 % H, i * 97 % W + 90, i * 53 % H + 14],
                    fill=[(200, 30, 30), (20, 60, 160), (40, 40, 40)][i % 3])
    return image(pdf, im.tobytes(), W, H, N.DeviceRGB)


def separation(pdf):
    fn = Dictionary(FunctionType=2, Domain=[0, 1], C0=[0, 0, 0, 0], C1=[0, 1, 0.8, 0], N=1)
    cs = Array([N.Separation, N("/Spot"), N.DeviceCMYK, fn])
    return image(pdf, photo(W, H).convert("L").tobytes(), W, H, cs, Decode=Array([1, 0]))


def mono(pdf):
    return image(pdf, line_art(2400, 3100).tobytes(), 2400, 3100, N.DeviceGray, bpc=1)


def mono_decode(pdf):
    return image(pdf, line_art(2400, 3100).tobytes(), 2400, 3100, N.DeviceGray, bpc=1,
                 Decode=Array([1, 0]))


def mono_indexed(pdf):
    cs = Array([N.Indexed, N.DeviceRGB, 1, pikepdf.String(bytes([180, 20, 20, 250, 240, 200]))])
    return image(pdf, line_art(2400, 3100).tobytes(), 2400, 3100, cs, bpc=1)


def stencil(pdf):
    return image(pdf, line_art(2400, 3100).tobytes(), 2400, 3100, None, bpc=1, ImageMask=True)


def ccitt_big(pdf):
    from pdfshrink.images import _ccitt
    im = line_art(4000, 5100)
    r = _ccitt(im)
    return image(pdf, r.data, *im.size, N.DeviceGray, bpc=1, filt=N.CCITTFaxDecode,
                 parms={f"/{k}": v for k, v in r.parms.items()})


def jpx(pdf):
    b = io.BytesIO()
    photo(W, H).save(b, "JPEG2000", quality_mode="rates", quality_layers=[3])
    return image(pdf, b.getvalue(), W, H, None, filt=N.JPXDecode)


def smask(pdf):
    im = rgb_jpeg(pdf)
    im.SMask = image(pdf, Image.radial_gradient("L").resize((W, H)).tobytes(), W, H, N.DeviceGray)
    return im


def smask_opaque(pdf):
    im = rgb_jpeg(pdf)
    im.SMask = image(pdf, bytes([255]) * (W * H), W, H, N.DeviceGray)
    return im


def smask_matte(pdf):
    im = smask(pdf)
    im.SMask.Matte = Array([0, 0, 0])
    return im


def color_key(pdf):
    im = photo(W, H).quantize(64)
    pal = bytes(im.getpalette()[:192])
    return image(pdf, im.tobytes(), W, H, Array([N.Indexed, N.DeviceRGB, 63, pikepdf.String(pal)]),
                 Mask=Array([3, 9]))


IMAGE_KINDS = [
    rgb_jpeg, gray_jpeg, cmyk_jpeg, cmyk_jpeg_plain, cmyk_raw, rgb_raw, rgb16_raw, indexed,
    indexed4, flat_graphic, separation, mono, mono_decode, mono_indexed, stencil, ccitt_big,
    jpx, smask, smask_opaque, smask_matte, color_key,
]
UNTOUCHED = {smask_matte, color_key}
