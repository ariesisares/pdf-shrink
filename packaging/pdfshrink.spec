# PyInstaller recipe for both platforms: pyinstaller packaging/pdfshrink.spec
import sys
from pathlib import Path

root = Path(SPECPATH).parent
sys.path.insert(0, str(root / "src"))
from pdfshrink import __version__

a = Analysis(
    [str(root / "packaging/launcher.py")],
    pathex=[str(root / "src")],
    datas=[(str(p), "pdfshrink") for p in (root / "src/pdfshrink").glob("*.png")],
    hiddenimports=["_cffi_backend"],  # used by mozjpeg, invisible to the analysis
    excludes=["tkinter", "PIL._avif", "PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick",
              "PySide6.QtOpenGL", "PySide6.QtSvg", "PySide6.QtDBus", "IPython", "pytest"],
)
mac = sys.platform == "darwin"
if not mac:
    # Qt extras this window never uses. On macOS each library is a framework with
    # links pointing into it; removing only the library breaks the app's signature.
    DROP = ("opengl32sw", "Qt6Quick", "Qt6Qml", "Qt6Pdf", "Qt6Network", "Qt6OpenGL", "Qt6Svg",
            "Qt6VirtualKeyboard", "QtQuick", "QtQml", "QtPdf", "QtNetwork", "QtSvg",
            "QtVirtualKeyboard", "translations")
    a.binaries = [b for b in a.binaries if not any(d in b[0] for d in DROP)]
a.datas = [d for d in a.datas if "translations" not in d[0]]

exe = EXE(
    PYZ(a.pure), a.scripts, exclude_binaries=True, name="PDF Shrink", console=False,
    icon=str(root / "packaging" / ("icon.icns" if mac else "icon.ico")),
)
files = COLLECT(exe, a.binaries, a.datas, name="PDF Shrink")
if mac:
    BUNDLE(
        files, name="PDF Shrink.app", icon=str(root / "packaging/icon.icns"),
        bundle_identifier="local.pdfshrink", version=__version__,
        info_plist={
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "15.0",
            "CFBundleDocumentTypes": [{
                "CFBundleTypeName": "PDF document", "CFBundleTypeRole": "Viewer",
                "LSItemContentTypes": ["com.adobe.pdf"], "LSHandlerRank": "Alternate",
            }],
        },
    )
