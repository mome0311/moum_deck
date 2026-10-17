# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for the macOS app bundle (moum deck.app). Run through build_mac.sh,
# which prepares the .icns icon and wraps the result in a .dmg.
# Builds for the architecture of the Python running PyInstaller (Intel or Apple Silicon);
# a universal2 bundle is not possible because numpy / scipy ship no universal2 wheels.
import os
import re
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parents[1]          # repository root
SRC = ROOT / "src"
PKG = SRC / "moum_deck"
VERSION = re.search(r'__version__\s*=\s*"([^"]+)"', (PKG / "__init__.py").read_text(encoding="utf-8")).group(1)
ICNS = Path(SPECPATH) / "build" / "moum_deck.icns"   # made by build_mac.sh
MIN_MACOS = os.environ.get("MOUM_MIN_MACOS", "12.0")   # set by build_mac.sh

# Files the app reads next to its modules (Path(__file__)-relative). The Windows hidapi DLLs
# are left out of the macOS bundle.
_RESOURCE_DIRS = [
    "ui/fonts",
    "ui/icons",
    "ui/splash",
    "controllers/vendor/hidapi/macos",
    "controllers/vendor/mixxx_s2mk3",
]
datas = []
for rel in _RESOURCE_DIRS:
    for f in sorted((PKG / rel).iterdir()):
        if f.is_file() and f.name != ".DS_Store":
            datas.append((str(f), str(Path("moum_deck") / rel)))
datas.append((str(PKG / "controllers/vendor/hidapi/THIRD_PARTY_NOTICE.txt"),
              "moum_deck/controllers/vendor/hidapi"))

a = Analysis(
    [str(Path(SPECPATH) / "entry.py")],
    pathex=[str(SRC)],
    datas=datas,
    hiddenimports=["mido.backends.rtmidi", "rtmidi", "hid"],
    excludes=["tkinter", "pytest", "pytestqt", "_pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="moum deck",
    console=False,
    argv_emulation=False,
    codesign_identity=None,          # ad-hoc signature (no Apple Developer ID, see README_ja.md)
    entitlements_file=None,
)
coll = COLLECT(exe, a.binaries, a.datas, name="moum deck")
app = BUNDLE(
    coll,
    name="moum deck.app",
    icon=str(ICNS) if ICNS.exists() else None,
    bundle_identifier="io.github.mome0311.moumdeck",
    version=VERSION,
    info_plist={
        "CFBundleName": "moum deck",
        "CFBundleDisplayName": "moum deck",
        "CFBundleShortVersionString": VERSION,
        "CFBundleVersion": VERSION,
        "LSMinimumSystemVersion": MIN_MACOS,
        "NSHighResolutionCapable": True,
        "LSApplicationCategoryType": "public.app-category.music",
    },
)
