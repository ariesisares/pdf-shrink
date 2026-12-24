import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import build
import pikepdf
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QInputDialog

from pdfshrink.app import App, Window


@pytest.fixture(scope="session")
def app():
    a = App.instance() or App([])
    a.setStyle("Fusion")
    return a


@pytest.fixture
def window(app, tmp_path):
    w = Window(QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat))
    w.show()
    yield w
    w.close()


def wait(app, until, seconds=180):  # shared build machines are slow
    end = time.monotonic() + seconds
    while not until():
        assert time.monotonic() < end, "timed out"
        app.processEvents()
        time.sleep(0.01)


def test_compress_through_the_window(app, window, tmp_path):
    folder = tmp_path / "in"
    folder.mkdir()
    build.single(folder / "one.pdf", build.rgb_jpeg)
    build.single(folder / "two.pdf", build.gray_jpeg)
    (folder / "bad.pdf").write_bytes(b"nope")
    (folder / "notes.txt").write_text("ignored")
    window.add_paths([folder])
    assert len(window.rows) == 3 and window.go.text() == "Compress 3 files"
    window.go.click()
    assert window.go.text() == "Stop"
    wait(app, lambda: window.job is None)
    states = {r.path.name: r.state for r in window.rows}
    assert states == {"one.pdf": "done", "two.pdf": "done", "bad.pdf": "failed"}
    assert (folder / "one-compressed.pdf").exists() and (folder / "two-compressed.pdf").exists()
    assert "saved" in window.total.text() and not window.go.isEnabled()
    window.cards["strong"].radio.setChecked(True)
    assert window.go.isEnabled(), "changing the level allows another run"


def test_password_flow(app, window, tmp_path, monkeypatch):
    src = build.single(tmp_path / "locked.pdf", build.rgb_jpeg,
                       encryption=pikepdf.Encryption(user="pw", owner="o"))
    window.add_paths([src])
    window.go.click()
    wait(app, lambda: window.job is None)
    row = window.rows[0]
    assert row.state == "password" and row.button.text() == "Enter password"
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("pw", True))
    row.button.click()
    wait(app, lambda: window.job is None)
    assert row.state == "done" and row.result.output


def test_stop_leaves_nothing_behind(app, window, tmp_path):
    pdf = pikepdf.new()
    for i in range(12):
        im = build.photo(2600 + i, 3300)
        build.page(pdf, {"Im": build.image(pdf, build.jpeg(im), *im.size,
                                          pikepdf.Name.DeviceRGB, filt=pikepdf.Name.DCTDecode)})
    src = tmp_path / "big.pdf"
    pdf.save(src)
    window.add_paths([src])
    window.go.click()
    wait(app, lambda: window.rows[0].bar.fraction > 0.02)
    window.go.click()
    wait(app, lambda: window.job is None)
    assert window.rows[0].state == "waiting" and window.go.isEnabled()
    assert [p.name for p in tmp_path.iterdir() if "shrink" in p.name or "compressed" in p.name] == []


def test_settings_are_remembered(app, tmp_path):
    ini = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    w = Window(ini)
    w.target.setValue(2.5)
    w.gray.setChecked(True)
    w.close()
    again = Window(ini)
    assert again.level() == "target" and again.target.value() == 2.5 and again.gray.isChecked()
    again.close()


def test_starts_with_a_one_megabyte_limit_and_offers_to_split(app, window, tmp_path):
    from test_fit import scans
    assert window.level() == "target" and window.target.value() == 1.0
    window.target.setValue(0.1)
    window.add_paths([scans(tmp_path / "long.pdf", 10, dpi=150)])
    window.go.click()
    wait(app, lambda: window.job is None)
    row = window.rows[0]
    assert row.splitter.isVisible() and "Split into" in row.splitter.text()
    row.splitter.click()
    wait(app, lambda: window.job is None)
    assert len(row.result.parts) >= 2 and "files" in row.status.text() and not row.splitter.isVisible()
    assert all(os.path.getsize(p) <= 100_000 for p in row.result.parts)


def test_settings_from_the_first_version_move_to_the_limit(app, tmp_path):
    old = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    old.setValue("level", "balanced")
    old.setValue("target_mb", 5)
    w = Window(old)
    assert w.level() == "target" and w.target.value() == 1.0
    w.cards["strong"].radio.setChecked(True)
    w.close()
    again = Window(old)
    assert again.level() == "strong"
    again.close()
