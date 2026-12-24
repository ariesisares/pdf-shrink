# PDF Shrink

A desktop app for Windows and macOS that makes PDF files much smaller. It works
offline, and it never changes the original: each result is saved as
`name-compressed.pdf`.

## Install

Download the file for your computer from the
[Releases page](https://github.com/ariesisares/pdf-shrink/releases).

**macOS 13 or later**

1. Download the `arm64` dmg for Apple silicon (M1 or later), or the `x86_64` dmg
   for an Intel Mac.
2. Open it and drag PDF Shrink onto Applications.
3. The app is not signed by Apple, so the first launch is blocked. Click *Done*,
   then open System Settings, *Privacy & Security*, and choose *Open Anyway*.
   This is needed once.

Keep it in the Dock and drop PDFs on its icon, or right-click a PDF in
Finder and choose *Open With*, *PDF Shrink*.

**Windows:** unzip the download to a normal folder such as Documents and open
`PDF Shrink.exe`. If SmartScreen warns the first time, choose *More info*, then
*Run anyway*.

**From source, on either:** `uv run pdfshrink-app`

On Windows, keep the source in a folder with a short path. Very long paths stop
Python's libraries from loading.

## Levels

| Level | Photos and scans | Black-and-white scans |
|---|---|---|
| Light | 200 dpi, JPEG 82 | 300 dpi |
| Balanced | 144 dpi, JPEG 66 | 300 dpi |
| Strong | 96 dpi, JPEG 46 | 200 dpi |
| Fit to size | the gentlest setting that fits the size you enter | 150 to 300 dpi |

## What it does

- Resizes and re-encodes images according to how large they appear on the page.
  Flat graphics such as screenshots stay lossless when that is about as small.
- Removes unused characters from embedded TrueType fonts.
- Merges duplicate images and fonts, common in combined PDFs.
- Drops editor leftovers and repacks everything else.

Text stays as selectable text. Links, bookmarks, forms, tags, attachments, title
and password protection are kept.

After compressing, it renders the pages of both files and compares them (up to
200 pages, sampled evenly beyond that). If they differ visibly it retries with
gentler settings, and discards the copy if nothing matches.

## Limits

- PDFs that are mostly text or vector drawings, or were already optimised,
  shrink little. If nothing is gained, no file is written.
- JBIG2 images, and images with colour-key or matte transparency, are left as is.
- Compressing breaks digital signatures, so signed files need a confirmation.
- PDF/A-1 archive files may no longer conform.

## Command line

    uv run pdfshrink report.pdf --level strong
    uv run pdfshrink *.pdf --target-mb 5 --out-dir smaller

## Development

    uv run pytest -n auto

Every push to `main` is tested and built on Windows, Apple silicon and Intel. To
publish a new version, update the number in `pyproject.toml` and
`src/pdfshrink/__init__.py`, then push a tag such as `v1.0.1`. To build by hand,
use `packaging/build_macos.sh` or `packaging/build_windows.ps1`.

`engine.py` is the pipeline, `images.py` and `fonts.py` do the work,
`verify.py` compares pages, `worker.py` runs it in a separate process and
`app.py` is the window. Libraries: pikepdf (MPL-2.0), Pillow (MIT-CMU),
PDFium (BSD/Apache), fontTools (MIT) and Qt for Python (LGPL-3.0).
