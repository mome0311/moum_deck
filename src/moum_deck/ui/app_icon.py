"""The app icon (title bar, taskbar, dialogs, placeholder splash).

Source artwork: ui/icons/moum_icon.svg (copied from the design folder). The PNG sizes and
the multi-size Windows icon ui/icons/moum_deck.ico are rendered from it; point the
packaging tool's exe / installer icon at moum_deck.ico. To update the icon, replace the
SVG and regenerate the PNGs and the .ico (same file names).
"""
from __future__ import annotations

import sys
from pathlib import Path

ICON_DIR = Path(__file__).parent / "icons"
ICO_PATH = ICON_DIR / "moum_deck.ico"
SIZES = (16, 24, 32, 48, 64, 128, 256, 512, 1024)


def app_icon():
    """QIcon with every rendered size (Qt picks the sharpest one per use)."""
    from PySide6.QtGui import QIcon

    icon = QIcon()
    for s in SIZES:
        png = ICON_DIR / f"moum_icon_{s}.png"
        if png.exists():
            icon.addFile(str(png))
    if icon.isNull():
        svg = ICON_DIR / "moum_icon.svg"
        if svg.exists():
            icon = QIcon(str(svg))
    return icon


def icon_pixmap(size: int):
    """The icon at `size` logical px (for drawing it, e.g. on the placeholder splash)."""
    return app_icon().pixmap(size, size)


def set_windows_app_id(app_id: str = "moum.deck") -> None:
    """On Windows, give the process its own taskbar identity so the taskbar shows this
    icon (when run from source the taskbar would otherwise group it under python.exe)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
    except Exception:  # noqa: BLE001 - cosmetic only
        pass
