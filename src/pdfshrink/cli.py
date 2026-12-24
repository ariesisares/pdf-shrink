"""Command line front end, handy for scripts and folders."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .engine import PRESETS, CompressError, Options, compress


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):  # old consoles lack many characters
        sys.stdout.reconfigure(errors="replace")
    p = argparse.ArgumentParser(prog="pdfshrink", description="Shrink PDF files locally.")
    p.add_argument("files", nargs="+", type=Path)
    p.add_argument("-l", "--level", choices=PRESETS, default="balanced")
    p.add_argument("-t", "--target-mb", type=float, help="aim for at most this many MB")
    p.add_argument("-s", "--split", type=int, default=1, metavar="N",
                   help="with --target-mb: write N files that each fit")
    p.add_argument("-g", "--grayscale", action="store_true", help="convert colour images to gray")
    p.add_argument("-o", "--out-dir", type=Path, help="default: next to each original")
    p.add_argument("--password", default="")
    p.add_argument("--allow-signed", action="store_true", help="compress signed files anyway")
    a = p.parse_args(argv)
    options = Options(a.level, int(a.target_mb * 1_000_000) if a.target_mb else None,
                      a.grayscale, a.allow_signed, a.password, max(1, a.split))
    if a.out_dir:
        a.out_dir.mkdir(parents=True, exist_ok=True)
    files: list[Path] = []
    for f in a.files:  # Windows shells pass wildcards through unexpanded
        files += sorted(f.parent.glob(f.name)) if "*" in f.name else [f]
    failed = False
    for f in files:
        try:
            r = compress(f, a.out_dir, options)
        except CompressError as e:
            failed = True
            print(f"{f.name}: {e}", file=sys.stderr)
            continue
        if r.output:
            saved = 100 * (1 - r.new_size / r.original_size)
            extra = "  (smallest possible, still above target)" if r.status == "above_target" else ""
            print(f"{f.name}: {r.original_size/1e6:.2f} MB -> {r.new_size/1e6:.2f} MB "
                  f"(-{saved:.0f}%)  {r.output}{extra}")
            if r.suggest_split:
                print(f"    --split {r.suggest_split} would keep small text readable")
            for note in r.notes:
                print(f"    {note}")
        else:
            print(f"{f.name}: {r.notes[0]}; nothing written")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
