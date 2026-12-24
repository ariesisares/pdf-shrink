# PDF Shrink

A desktop app for Windows and macOS that makes PDF files much smaller. It works
offline, and it never changes the original: each result is saved as
`name-compressed.pdf`.

## Install

Download the file for your computer from the
[Releases page](https://github.com/ariesisares/pdf-shrink/releases).

**macOS 15 or later, on Apple silicon (M1 or later)**

1. Download the `.dmg`.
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

## Fit to size

This is the setting the app starts with, at 1 MB. Each file comes out at or just
under the size you enter (1 MB is 1,000,000 bytes).

- The size is shared out over the pages, so busy pages get more of it.
- Scanned text is stored as sharp black, red or blue shapes over a soft
  background, which stays readable at sizes where a plain JPEG turns to mush.
- Pages made large by detailed drawings or fonts are turned into pictures if
  nothing else is enough. Their text can then no longer be selected, and the app
  says so.
- When a document is too long for the size, small text gets hard to read. The app
  warns you and offers to split it into several files that each fit and stay clear.

As a guide, 1 MB holds roughly 30 scanned pages of ordinary text, or 20 of
dense text.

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

- With Light, Balanced and Strong, PDFs that are mostly text or vector drawings,
  or were already optimised, shrink little. If nothing is gained, no file is written.
- JBIG2 images, and images with colour-key or matte transparency, are left as is.
- Compressing breaks digital signatures, so signed files need a confirmation.
- PDF/A-1 archive files may no longer conform.

## Command line

    uv run pdfshrink report.pdf --level strong
    uv run pdfshrink *.pdf --target-mb 1 --out-dir smaller
    uv run pdfshrink long.pdf --target-mb 1 --split 3

The packaged app accepts the same options after `--cli`.

## Development

    uv run pytest -n auto

Every push to `main` is tested and built on Windows and macOS. To
publish a new version, update the number in `pyproject.toml` and
`src/pdfshrink/__init__.py`, then push a tag such as `v1.0.1`. To build by hand,
use `packaging/build_macos.sh` or `packaging/build_windows.ps1`.

`engine.py` is the pipeline, `images.py` and `fonts.py` do the work,
`fit.py` shares out a size limit, `layers.py` separates print from paper,
`verify.py` compares pages, `worker.py` runs it in a separate process and
`app.py` is the window. Libraries: pikepdf (MPL-2.0), Pillow (MIT-CMU),
PDFium (BSD/Apache), fontTools (MIT), mozjpeg (BSD), NumPy (BSD) and Qt for Python (LGPL-3.0).
