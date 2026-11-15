"""Re-render the app icon: moum_icon_<size>.png (every app_icon.SIZES) and moum_deck.ico.

Source: src/moum_deck/ui/icons/moum_icon.svg. Run from anywhere:

    python tools/render_app_icon.py

Needs PySide6 only (the .ico container is written by hand, no Pillow).
"""
from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRectF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter  # noqa: E402
from PySide6.QtSvg import QSvgRenderer  # noqa: E402

from moum_deck.ui import app_icon  # noqa: E402

ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)


def render(renderer: QSvgRenderer, size: int) -> QImage:
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QColor(0, 0, 0, 0))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    return image


def png_bytes(image: QImage) -> bytes:
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buf, "PNG"):
        raise RuntimeError("PNG encode failed")
    buf.close()
    return bytes(data)


def build_ico(pngs: dict[int, bytes]) -> bytes:
    sizes = sorted(pngs)
    head = struct.pack("<HHH", 0, 1, len(sizes))
    offset = 6 + 16 * len(sizes)
    entries, body = b"", b""
    for s in sizes:
        data = pngs[s]
        dim = 0 if s >= 256 else s                      # 0 means 256
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset)
        body += data
        offset += len(data)
    return head + entries + body


def main() -> int:
    _app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])  # noqa: F841
    svg = app_icon.ICON_DIR / "moum_icon.svg"
    renderer = QSvgRenderer(str(svg))
    if not renderer.isValid():
        print(f"invalid SVG: {svg}", file=sys.stderr)
        return 1
    pngs: dict[int, bytes] = {}
    for s in sorted(set(app_icon.SIZES) | set(ICO_SIZES)):
        data = png_bytes(render(renderer, s))
        pngs[s] = data
        if s in app_icon.SIZES:
            (app_icon.ICON_DIR / f"moum_icon_{s}.png").write_bytes(data)
            print(f"wrote moum_icon_{s}.png")
    app_icon.ICO_PATH.write_bytes(build_ico({s: pngs[s] for s in ICO_SIZES}))
    print(f"wrote {app_icon.ICO_PATH.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
