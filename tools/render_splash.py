"""Render the start-up splash images from the design SVG.

    python tools/render_splash.py

Reads  _design/splash_v02/splash_v02.svg  (never modified) and writes
src/moum_deck/ui/splash/splash.png (560x340) and splash@2x.png (1120x680). The design's
background is a plain rectangle, so the images are fully opaque. Before rendering, the SVG
text is changed in memory:
  - the group id="live" (progress bar, status text, DB line, version) is removed: the app
    draws those parts itself while it starts (ui/splash.py). Nested <g> are matched, and the
    script stops with an error when the group or its closing tag cannot be found,
  - the logo is kept (it is vector already),
  - the design's font names (InterTight-ExtraBold etc.) are replaced by the bundled "Inter Tight".
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
SVG_PATH = ROOT / "_design" / "splash_v02" / "splash_v02.svg"
FONT_DIR = ROOT / "src" / "moum_deck" / "ui" / "fonts"
OUT_DIR = ROOT / "src" / "moum_deck" / "ui" / "splash"
SIZES = {"splash.png": (560, 340), "splash@2x.png": (1120, 680)}

LIVE_RE = re.compile(r'<g\b[^>]*\bid="live"[^>]*>')
G_TAG_RE = re.compile(r"<(/?)g\b[^>]*?(/?)>")
FONT_RE = re.compile(r"'InterTight-[A-Za-z]+',\s*")


def remove_live_group(text: str) -> str:
    starts = LIVE_RE.findall(text)
    if len(starts) != 1:
        raise SystemExit(f'error: expected exactly 1 <g id="live"> group, found {len(starts)}')
    start = LIVE_RE.search(text)
    if start.group(0).endswith("/>"):          # an empty self-closed group
        return text[:start.start()] + text[start.end():]
    depth = 1
    for m in G_TAG_RE.finditer(text, start.end()):
        closing, selfclosed = m.group(1), m.group(2)
        if closing:
            depth -= 1
        elif not selfclosed:
            depth += 1
        if depth == 0:
            return text[:start.start()] + text[m.end():]
    raise SystemExit('error: the closing </g> of <g id="live"> was not found')


def prepare_svg(text: str) -> str:
    text = remove_live_group(text)
    return FONT_RE.sub("", text)


def main() -> int:
    from PySide6.QtCore import QByteArray
    from PySide6.QtGui import QColor, QFontDatabase, QGuiApplication, QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    app = QGuiApplication.instance() or QGuiApplication(sys.argv)  # noqa: F841
    for ttf in sorted(FONT_DIR.glob("InterTight-*.ttf")):
        if QFontDatabase.addApplicationFont(str(ttf)) < 0:
            raise SystemExit(f"error: could not load font {ttf.name}")

    svg = prepare_svg(SVG_PATH.read_text(encoding="utf-8"))
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    if not renderer.isValid():
        raise SystemExit("error: the edited SVG could not be parsed")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for name, (w, h) in SIZES.items():
        image = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(QColor(0, 0, 0, 0))
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        renderer.render(painter)
        painter.end()
        if not image.save(str(OUT_DIR / name), "PNG"):
            raise SystemExit(f"error: could not write {name}")
        print(f"wrote {OUT_DIR / name} ({w}x{h})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
