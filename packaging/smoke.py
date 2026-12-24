"""Check that the packaged app can compress scans and drawings to a size limit."""

import subprocess
import sys
import tempfile
from pathlib import Path

root = Path(__file__).parent.parent
sys.path.insert(0, str(root / "tests"))
import pikepdf  # noqa: E402
from test_fit import drawing, scans  # noqa: E402

exe = sys.argv[1]
with tempfile.TemporaryDirectory() as tmp:
    src, out = Path(tmp, "in"), Path(tmp, "out")
    src.mkdir()
    scans(src / "scan.pdf", 3)
    drawing(src / "map.pdf")
    subprocess.run([exe, "--cli", str(src / "scan.pdf"), str(src / "map.pdf"), "-t", "0.2",
                    "-o", str(out)], check=True, timeout=120)
    made = sorted(out.iterdir())
    assert len(made) == 2, made
    for p in made:
        assert p.stat().st_size <= 200_000, p
        with pikepdf.open(p) as pdf:
            assert len(pdf.pages) == 3
        print(p.name, "ok", p.stat().st_size, "bytes")
