"""Desktop window."""

from __future__ import annotations

import multiprocessing
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QEvent, QRectF, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QDoubleSpinBox, QFileDialog, QFrame, QHBoxLayout,
    QInputDialog, QLabel, QLineEdit, QMainWindow, QPushButton, QRadioButton, QScrollArea,
    QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from .engine import Options, Result
from .worker import Job

APP_NAME = "PDF Shrink"
HERE = Path(__file__).parent

LIGHT = dict(bg="#F3F5F4", surface="#FFFFFF", line="#D8DFDB", text="#18201D", muted="#5A6761",
             accent="#0B7452", accent_hover="#095F43", on_accent="#FFFFFF", track="#DDE4E0",
             soft="#E4F1EB", error="#B3261E")
DARK = dict(bg="#141816", surface="#1D2320", line="#333C37", text="#E7EDEA", muted="#9BA9A2",
            accent="#45C496", accent_hover="#62D3AA", on_accent="#08251A", track="#333C37",
            soft="#1F3A2F", error="#FF9A8F")

LEVELS = [
    ("light", "Light", "Close to the original.\nGood for printing."),
    ("balanced", "Balanced", "Clear on any screen.\nGood for email."),
    ("strong", "Strong", "Smallest of the three.\nPhotos look softer."),
]


def theme() -> dict:
    dark = QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
    return DARK if dark else LIGHT


def stylesheet(c: dict) -> str:
    tick = (HERE / ("tick-dark.png" if c is DARK else "tick-light.png")).as_posix()
    return f"""
    QWidget {{ color: {c['text']}; font-size: 13px; }}
    QMainWindow, #page, #rows, QScrollArea, QDialog {{ background: {c['bg']}; }}
    QLabel, QCheckBox, QRadioButton {{ background: transparent; }}
    #panel {{ background: {c['surface']}; border-top: 1px solid {c['line']}; }}
    #drop {{ background: {c['surface']}; border: 2px dashed {c['line']}; border-radius: 12px; }}
    #drop[active="true"] {{ border-color: {c['accent']}; background: {c['soft']}; }}
    #dropTitle {{ font-size: 22px; font-weight: 600; }}
    #muted, #status {{ color: {c['muted']}; }}
    #status[kind="error"] {{ color: {c['error']}; }}
    #row {{ background: {c['surface']}; border: 1px solid {c['line']}; border-radius: 8px; }}
    #name {{ font-weight: 600; }}
    #saved {{ font-size: 20px; font-weight: 600; color: {c['accent']}; }}
    #total {{ font-weight: 600; }}
    #level {{ background: {c['bg']}; border: 1px solid {c['line']}; border-radius: 8px; }}
    #level[on="true"] {{ background: {c['soft']}; border-color: {c['accent']}; }}
    #level[focus="true"] {{ border: 2px solid {c['accent']}; }}
    QRadioButton {{ font-weight: 600; }}
    QRadioButton, QCheckBox {{ spacing: 8px; }}
    QRadioButton::indicator {{ width: 14px; height: 14px; border-radius: 8px;
                               border: 1px solid {c['muted']}; background: {c['surface']}; }}
    QRadioButton::indicator:checked {{ width: 6px; height: 6px; border: 5px solid {c['accent']}; }}
    QCheckBox::indicator {{ width: 14px; height: 14px; border-radius: 4px;
                            border: 1px solid {c['muted']}; background: {c['surface']}; }}
    QCheckBox::indicator:checked {{ border-color: {c['accent']}; background: {c['accent']};
                                    image: url("{tick}"); }}
    QCheckBox::indicator:focus {{ border: 2px solid {c['accent']}; }}
    QPushButton {{ background: {c['surface']}; border: 1px solid {c['line']}; border-radius: 6px;
                   padding: 6px 12px; }}
    QPushButton:hover {{ border-color: {c['accent']}; }}
    QPushButton:focus {{ border-color: {c['accent']}; }}
    QPushButton:disabled {{ color: {c['muted']}; background: {c['track']}; border-color: {c['track']}; }}
    QPushButton#primary {{ background: {c['accent']}; color: {c['on_accent']}; font-weight: 600;
                           border-color: {c['accent']}; padding: 9px 20px; }}
    QPushButton#primary:hover {{ background: {c['accent_hover']}; }}
    QPushButton#primary:focus {{ border: 2px solid {c['text']}; }}
    QPushButton#primary:disabled {{ background: {c['track']}; color: {c['muted']};
                                    border-color: {c['track']}; }}
    QPushButton#quiet {{ background: transparent; border-color: transparent; color: {c['muted']}; }}
    QPushButton#quiet:hover, QPushButton#quiet:focus {{ color: {c['text']}; border-color: {c['line']}; }}
    QDoubleSpinBox, QLineEdit {{ background: {c['surface']}; border: 1px solid {c['line']};
                      border-radius: 5px; padding: 3px 6px; selection-background-color: {c['accent']}; }}
    QDoubleSpinBox:focus, QLineEdit:focus {{ border-color: {c['accent']}; }}
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
    QScrollBar::handle:vertical {{ background: {c['line']}; border-radius: 3px; min-height: 30px; }}
    QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page
        {{ background: none; height: 0; }}
    """


def size_text(n: float) -> str:
    if n < 1_000_000:
        return f"{max(1, round(n / 1000))} KB"
    return f"{n / 1_000_000:.1f} MB" if n < 1_000_000_000 else f"{n / 1_000_000_000:.2f} GB"


def set_property(w: QWidget, name: str, value) -> None:
    w.setProperty(name, value)
    w.style().unpolish(w)
    w.style().polish(w)


def reveal(path: str) -> None:
    if sys.platform == "win32":
        subprocess.Popen(f'explorer /select,"{Path(path)}"')
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", path])
    else:
        subprocess.Popen(["xdg-open", str(Path(path).parent)])


class SizeBar(QWidget):
    """The whole track is the original file; the fill is what is left of it."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(8)
        self.fraction, self.final = 0.0, False

    def set(self, fraction: float, final: bool = False) -> None:
        self.fraction, self.final = max(0.0, min(1.0, fraction)), final
        self.update()

    def paintEvent(self, _):
        c, p = theme(), QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        r = QRectF(self.rect())
        p.setBrush(QColor(c["track"]))
        p.drawRoundedRect(r, 4, 4)
        if self.fraction > 0:
            r.setWidth(max(8.0, r.width() * self.fraction))
            p.setBrush(QColor(c["accent"] if self.final else c["muted"]))
            p.drawRoundedRect(r, 4, 4)


class ElidedLabel(QLabel):
    def __init__(self, text: str):
        super().__init__()
        self._full = text
        self.setToolTip(text)
        self.setAccessibleName(text)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.setText(self.fontMetrics().elidedText(
            self._full, Qt.TextElideMode.ElideMiddle, self.width()))


class FileRow(QFrame):
    removed = Signal(object)
    action = Signal(object)
    split = Signal(object)

    def __init__(self, path: Path):
        super().__init__(objectName="row")
        self.path = path
        self.size = path.stat().st_size
        self.state = "waiting"
        self.password = ""
        self.allow_signed = False
        self.split_into = 1
        self.attempted = None  # settings used for the last finished run
        self.result: Result | None = None

        self.bar = SizeBar()
        self.status = QLabel(size_text(self.size), objectName="status")
        self.status.setWordWrap(True)
        self.saved = QLabel("", objectName="saved")
        self.saved.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.button = QPushButton()
        self.button.clicked.connect(lambda: self.action.emit(self))
        self.button.hide()
        self.remove = QPushButton("Remove", objectName="quiet")
        self.remove.setAccessibleName(f"Remove {path.name}")
        self.remove.clicked.connect(lambda: self.removed.emit(self))

        left = QVBoxLayout()
        left.setSpacing(6)
        name = ElidedLabel(path.name)
        name.setObjectName("name")
        left.addWidget(name)
        left.addWidget(self.bar)
        left.addWidget(self.status)
        self.splitter = QPushButton()
        self.splitter.setToolTip("Save it as several files, each within the size limit, so the text stays clear")
        self.splitter.clicked.connect(lambda: self.split.emit(self))
        self.splitter.hide()
        left.addWidget(self.splitter, 0, Qt.AlignmentFlag.AlignLeft)
        box = QHBoxLayout(self)
        box.setContentsMargins(14, 10, 10, 10)
        box.setSpacing(10)
        box.addLayout(left, 1)
        # Fixed width, so the bars of all rows line up and can be compared.
        side = QWidget()
        side.setFixedWidth(280)
        right = QHBoxLayout(side)
        right.setContentsMargins(0, 0, 0, 0)
        right.addStretch()
        for w in (self.saved, self.button, self.remove):
            right.addWidget(w)
        box.addWidget(side)

    def show_state(self, state: str, text: str, button: str = "", error: bool = False) -> None:
        self.state = state
        self.status.setText(text)
        set_property(self.status, "kind", "error" if error else "")
        self.button.setVisible(bool(button))
        self.button.setText(button)
        self.remove.setVisible(state != "working")
        self.splitter.hide()
        if state != "done":
            self.saved.setText("")
            self.bar.set(0)

    def show_result(self, r: Result) -> None:
        self.result = r
        if not r.output:
            self.show_state("done", f"{size_text(self.size)}. {r.notes[0]}, so no copy was made")
            self.bar.set(1.0, True)
            return
        text = f"{size_text(r.original_size)} → {size_text(r.new_size)}"
        if r.parts:
            text += f" in {len(r.parts)} files"
        if r.status == "above_target":
            text += ". This is the smallest it can go"
        for note in r.notes:
            text += f". {note}"
        self.show_state("done", text, "Show file")
        if r.suggest_split:
            self.splitter.setText(f"Split into {r.suggest_split} files instead")
            self.splitter.show()
        percent = 100 * (1 - r.new_size / r.original_size)
        # Never round up to "100%".
        self.saved.setText(f"−{int(percent * 10) / 10}%" if percent > 99 else f"−{percent:.0f}%")
        self.bar.set(r.new_size / r.original_size, True)


class LevelCard(QFrame):
    """A radio button with a description; the whole card is clickable."""

    def __init__(self, title: str, body: QWidget):
        super().__init__(objectName="level")
        self.radio = QRadioButton(title)
        self.radio.toggled.connect(lambda on: set_property(self, "on", on))
        self.radio.installEventFilter(self)
        box = QVBoxLayout(self)
        box.setContentsMargins(12, 10, 12, 10)
        box.setSpacing(4)
        box.addWidget(self.radio)
        box.addWidget(body)
        box.addStretch()

    def eventFilter(self, obj, e):
        if e.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            by_key = e.type() == QEvent.Type.FocusIn and e.reason() in (
                Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason)
            set_property(self, "focus", by_key)
        return False

    def mousePressEvent(self, _):
        self.radio.setChecked(True)


class Window(QMainWindow):
    def __init__(self, settings: QSettings | None = None):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setAcceptDrops(True)
        self.resize(820, 640)
        self.setMinimumSize(700, 480)
        self.settings = settings or QSettings(
            QSettings.Format.IniFormat, QSettings.Scope.UserScope, "PDFShrink", "PDFShrink")
        self.rows: list[FileRow] = []
        self.queue: list[FileRow] = []
        self.current: FileRow | None = None
        self.job: Job | None = None
        self.out_dir: Path | None = None

        self._build()
        self._restore()
        self.timer = QTimer(self, interval=60)
        self.timer.timeout.connect(self._poll)
        QGuiApplication.styleHints().colorSchemeChanged.connect(self._restyle)
        QShortcut(QKeySequence.StandardKey.Open, self, self.choose_files)
        self._restyle()
        self._refresh()

    # ---- layout

    def _build(self) -> None:
        self.drop = QFrame(objectName="drop")
        title = QLabel("Drop PDF files here", objectName="dropTitle")
        note = QLabel("Everything stays on this computer. Originals are never changed.",
                      objectName="muted")
        choose = QPushButton("Choose files…")
        choose.clicked.connect(self.choose_files)
        d = QVBoxLayout(self.drop)
        d.setSpacing(12)
        d.addStretch()
        for w in (title, note, choose):
            d.addWidget(w, 0, Qt.AlignmentFlag.AlignHCenter)
        d.addStretch()
        empty = QWidget(objectName="page")
        e = QVBoxLayout(empty)
        e.setContentsMargins(20, 20, 20, 20)
        e.addWidget(self.drop)

        self.list = QWidget(objectName="rows")
        self.list_box = QVBoxLayout(self.list)
        self.list_box.setContentsMargins(20, 4, 20, 16)
        self.list_box.setSpacing(8)
        self.list_box.addStretch()
        scroll = QScrollArea(widgetResizable=True, frameShape=QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(self.list)
        self.total = QLabel("", objectName="total")
        add = QPushButton("Add files…")
        add.clicked.connect(self.choose_files)
        self.clear = QPushButton("Clear list", objectName="quiet")
        self.clear.clicked.connect(self.clear_rows)
        top = QHBoxLayout()
        top.setContentsMargins(20, 14, 20, 6)
        top.addWidget(self.total, 1)
        top.addWidget(self.clear)
        top.addWidget(add)
        filled = QWidget(objectName="page")
        f = QVBoxLayout(filled)
        f.setContentsMargins(0, 0, 0, 0)
        f.setSpacing(0)
        f.addLayout(top)
        f.addWidget(scroll, 1)

        self.stack = QStackedWidget()
        self.stack.addWidget(empty)
        self.stack.addWidget(filled)

        self.panel = QFrame(objectName="panel")
        p = QVBoxLayout(self.panel)
        p.setContentsMargins(20, 16, 20, 16)
        p.setSpacing(14)
        self.options = QWidget()
        cards = QHBoxLayout(self.options)
        cards.setContentsMargins(0, 0, 0, 0)
        cards.setSpacing(10)
        self.group, self.cards = QButtonGroup(self), {}
        for key, label, text in LEVELS:
            body = QLabel(text, objectName="muted")
            self._card(cards, key, LevelCard(label, body))
        self.target = QDoubleSpinBox(minimum=0.1, maximum=2000, decimals=1, value=1, suffix=" MB")
        self.target.setAccessibleName("Target size in megabytes")
        self.target.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.NoButtons)
        body = QWidget()
        b = QVBoxLayout(body)
        b.setContentsMargins(0, 0, 0, 0)
        b.setSpacing(4)
        b.addWidget(QLabel("Largest size per file", objectName="muted"))
        b.addWidget(self.target)
        card = LevelCard("Fit to size", body)
        self._card(cards, "target", card)
        self.target.valueChanged.connect(lambda: (card.radio.setChecked(True), self._refresh()))
        p.addWidget(self.options)

        self.gray = QCheckBox("Make images grayscale")
        self.gray.setToolTip("Turns colour pictures and scans into shades of gray. Text keeps its colour.")
        self.gray.toggled.connect(self._refresh)
        self.folder = QPushButton()
        self.folder.setToolTip("Choose where the compressed copies are saved")
        self.folder.clicked.connect(self.choose_folder)
        self.same = QPushButton("Reset", objectName="quiet")
        self.same.setAccessibleName("Save next to each original")
        self.same.clicked.connect(lambda: self._set_folder(None))
        self.go = QPushButton(objectName="primary")
        self.go.clicked.connect(self.toggle_run)
        line = QHBoxLayout()
        line.setSpacing(8)
        line.addWidget(self.gray)
        line.addSpacing(12)
        line.addWidget(QLabel("Save to", objectName="muted"))
        line.addWidget(self.folder)
        line.addWidget(self.same)
        line.addStretch()
        line.addWidget(self.go)
        p.addLayout(line)

        root = QWidget(objectName="page")
        r = QVBoxLayout(root)
        r.setContentsMargins(0, 0, 0, 0)
        r.setSpacing(0)
        r.addWidget(self.stack, 1)
        r.addWidget(self.panel)
        self.setCentralWidget(root)

    def _card(self, layout, key: str, card: LevelCard) -> None:
        self.cards[key] = card
        self.group.addButton(card.radio)
        card.radio.toggled.connect(self._refresh)
        layout.addWidget(card, 1)

    def _restyle(self, *_) -> None:
        QApplication.instance().setStyleSheet(stylesheet(theme()))

    # ---- settings

    def _restore(self) -> None:
        s = self.settings
        # Version 1.1 made a 1 MB limit the starting point; later choices are kept.
        current = int(s.value("settings_version", 1)) >= 2
        self.target.setValue(float(s.value("target_mb", 1)) if current else 1.0)
        level = s.value("level", "target") if current else "target"
        self.cards.get(level, self.cards["target"]).radio.setChecked(True)
        self.gray.setChecked(s.value("grayscale", "false") in (True, "true"))
        saved = s.value("folder", "")
        self._set_folder(Path(saved) if saved and Path(saved).is_dir() else None)

    def _save(self) -> None:
        s = self.settings
        s.setValue("settings_version", 2)
        s.setValue("level", self.level())
        s.setValue("target_mb", self.target.value())
        s.setValue("grayscale", self.gray.isChecked())
        s.setValue("folder", str(self.out_dir or ""))

    def level(self) -> str:
        return next(k for k, c in self.cards.items() if c.radio.isChecked())

    def _signature(self) -> tuple:
        level = self.level()
        size = self.target.value() if level == "target" else None
        return level, size, self.gray.isChecked(), self.out_dir

    def _options(self, row: FileRow) -> Options:
        level, size, gray, _ = self._signature()
        return Options(
            preset="balanced" if size else level,
            target_bytes=int(size * 1_000_000) if size else None,
            grayscale=gray, allow_signed=row.allow_signed, password=row.password,
            split_into=row.split_into if size else 1)

    def _set_folder(self, folder: Path | None) -> None:
        self.out_dir = folder
        text = folder.name or str(folder) if folder else "Same folder as original"
        self.folder.setText(self.folder.fontMetrics().elidedText(
            text, Qt.TextElideMode.ElideMiddle, 190))
        self.folder.setToolTip(str(folder) if folder else "Choose where the compressed copies are saved")
        self.same.setVisible(folder is not None)
        if hasattr(self, "timer"):
            self._refresh()

    def choose_folder(self) -> None:
        picked = QFileDialog.getExistingDirectory(self, "Save compressed files to", str(self.out_dir or ""))
        if picked:
            self._set_folder(Path(picked))

    # ---- files

    def choose_files(self) -> None:
        if self.job:
            return
        files, _ = QFileDialog.getOpenFileNames(
            self, "Choose PDF files", self.settings.value("last_dir", ""), "PDF files (*.pdf)")
        if files:
            self.settings.setValue("last_dir", str(Path(files[0]).parent))
            self.add_paths(map(Path, files))

    def add_paths(self, paths) -> None:
        known = {r.path for r in self.rows}
        for path in paths:
            if path.is_dir():
                found = sorted(f for f in path.rglob("*") if f.suffix.lower() == ".pdf"
                               and "-compressed" not in f.stem)
            else:
                found = [path] if path.suffix.lower() == ".pdf" and path.is_file() else []
            for f in found:
                f = f.resolve()
                if f in known:
                    continue
                known.add(f)
                row = FileRow(f)
                row.removed.connect(self.remove_row)
                row.action.connect(self.row_action)
                row.split.connect(self.split_row)
                self.rows.append(row)
                self.list_box.insertWidget(self.list_box.count() - 1, row)
        self._refresh()

    def remove_row(self, row: FileRow) -> None:
        if row is self.current:
            return
        self.rows.remove(row)
        if row in self.queue:
            self.queue.remove(row)
        self.list_box.removeWidget(row)
        row.deleteLater()
        self._refresh()

    def clear_rows(self) -> None:
        for row in list(self.rows):
            self.remove_row(row)

    def row_action(self, row: FileRow) -> None:
        if row.state == "done" and row.result and row.result.output:
            if Path(row.result.output).exists():
                reveal(row.result.output)
            else:
                row.show_state("done", "The compressed file was moved or deleted")
        elif row.state == "password":
            text, ok = QInputDialog.getText(
                self, "Password", f"Password for {row.path.name}", QLineEdit.EchoMode.Password)
            if ok and text:
                row.password = text
                self._start([row])
        elif row.state == "signed":
            row.allow_signed = True
            self._start([row])

    def split_row(self, row: FileRow) -> None:
        if row.result and row.result.suggest_split and not self.job:
            row.split_into = row.result.suggest_split
            self._start([row])

    # ---- running

    def _eligible(self) -> list[FileRow]:
        sig = self._signature()
        return [r for r in self.rows if r.attempted != sig]

    def toggle_run(self) -> None:
        if self.job:
            for r in self.queue:
                r.show_state("waiting", size_text(r.size))
            self.queue.clear()
            self.job.cancel()
            self.go.setEnabled(False)
            self.go.setText("Stopping…")
        else:
            rows = self._eligible()
            for r in rows:
                r.split_into = 1
            self._start(rows)

    def _start(self, rows: list[FileRow]) -> None:
        for r in rows:
            if r not in self.queue and r is not self.current:
                self.queue.append(r)
                r.show_state("waiting", f"{size_text(r.size)}. Waiting")
        self._save()
        self._next()

    def _next(self) -> None:
        if self.job is None and self.queue:
            row = self.queue.pop(0)
            if not row.path.exists():
                row.attempted = self._signature()
                row.show_state("failed", "The file was moved or deleted", error=True)
                self._next()
                return
            self.current = row
            row.show_state("working", "Reading")
            self.job = Job(row.path, self.out_dir, self._options(row))
            self.timer.start()
        elif self.job is None:
            self.timer.stop()
        self._refresh()

    def _poll(self) -> None:
        if not self.job:
            return
        for kind, *data in self.job.poll():
            row = self.current
            if kind == "progress":
                row.bar.set(data[0])
                row.status.setText(f"{data[1]}, {data[0]:.0%}")
                continue
            row.attempted = self._signature()
            if kind == "done":
                row.show_result(data[0])
            elif kind == "password":
                row.show_state("password", data[0], "Enter password", error=True)
            elif kind == "signed":
                row.show_state("signed", data[0], "Compress anyway", error=True)
            elif kind == "cancelled":
                row.attempted = None
                row.show_state("waiting", size_text(row.size))
            else:
                row.show_state("failed", data[0], error=True)
            self.current = self.job = None
            self._next()
            break

    def _refresh(self, *_) -> None:
        self.stack.setCurrentIndex(1 if self.rows else 0)
        busy = self.job is not None
        self.options.setEnabled(not busy)
        for w in (self.gray, self.folder, self.same):
            w.setEnabled(not busy)
        self.clear.setVisible(not busy)
        n = len(self._eligible())
        self.go.setEnabled(busy or n > 0)
        self.go.setText("Stop" if busy else "Compress" if n < 2 else f"Compress {n} files")
        done = [r.result for r in self.rows if r.state == "done" and r.result and r.result.output]
        count = f"{len(self.rows)} file" + ("s" if len(self.rows) != 1 else "")
        if done:
            before, after = sum(r.original_size for r in done), sum(r.new_size for r in done)
            self.total.setText(f"{count}, {size_text(before - after)} saved")
        else:
            self.total.setText(f"{count}, {size_text(sum(r.size for r in self.rows))}")

    # ---- window events

    def _dropped(self, e) -> list[Path]:
        return [Path(u.toLocalFile()) for u in e.mimeData().urls() if u.isLocalFile()]

    def dragEnterEvent(self, e):
        if not self.job and any(p.is_dir() or p.suffix.lower() == ".pdf" for p in self._dropped(e)):
            e.acceptProposedAction()
            set_property(self.drop, "active", True)

    def dragLeaveEvent(self, _):
        set_property(self.drop, "active", False)

    def dropEvent(self, e):
        set_property(self.drop, "active", False)
        e.acceptProposedAction()
        self.add_paths(self._dropped(e))

    def closeEvent(self, e):
        self._save()
        self.queue.clear()
        if self.job:
            self.timer.stop()
            self.job.stop_now()
        e.accept()


class App(QApplication):
    """Also accepts files dropped on the macOS Dock icon or sent by Open With."""

    window: Window | None = None

    def event(self, e):
        if e.type() == QEvent.Type.FileOpen and self.window:
            if not self.window.job:
                self.window.add_paths([Path(e.file())])
            return True
        return super().event(e)


def prepare(app: QApplication) -> None:
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    if sys.platform == "win32":
        font = app.font()
        font.setFamilies(["Segoe UI", "Microsoft YaHei UI", "Yu Gothic UI", "Malgun Gothic"])
        app.setFont(font)
    if sys.platform != "darwin":  # macOS uses the bundle's icon
        app.setWindowIcon(QIcon(str(HERE / "icon.png")))


def main() -> int:
    multiprocessing.freeze_support()
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PDFShrink")
    app = App(sys.argv)
    prepare(app)
    app.window = Window()
    app.window.show()
    app.window.add_paths(Path(a) for a in sys.argv[1:])
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
