"""Setlist image export: renders a playlist (name + tracklist) as a shareable PNG in the
app's own look (warm paper / ink palette, Inter Tight, S2 orange + DDJ blue accents), plus
the export dialog (live preview, format / theme / subtitle / toggles, Save PNG, Copy).

`render_setlist_image` / `render_setlist_pages` are pure (QImage in, no widgets) so they can
be tested without a window. Japanese text uses the CJK fallbacks from theme.font() because
Inter Tight has no Japanese glyphs (see DEC-58)."""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import (
    QFont,
    QColor, QFontMetrics, QGuiApplication, QImage, QPainter, QPainterPath, QPen, QPixmap,
)
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QVBoxLayout, QWidget,
)

from . import theme
from .i18n import tr, trn

WIDTH = 1080
FORMATS = {                       # key -> (label, height)
    "square": ("Square 1080x1080", 1080),
    "portrait": ("Portrait 1080x1350", 1350),
    "story": ("Story 1080x1920", 1920),
}
THEMES = ("light", "dark")

MARGIN = 36            # outer frame
PAD = 72               # inner padding of the card
ROW_MAX = {"square": 64, "portrait": 76, "story": 92}
ROW_MIN = 40           # readable minimum; below this we paginate


@dataclass
class SetlistOptions:
    fmt: str = "square"
    theme: str = "light"
    subtitle: str = ""
    show_bpm_key: bool = True
    show_numbers: bool = True


def size_for(fmt: str) -> tuple[int, int]:
    return WIDTH, FORMATS.get(fmt, FORMATS["square"])[1]


# ---- palette -----------------------------------------------------------------------------
def _palette(name: str) -> dict:
    if name == "dark":
        return dict(ground="#0a0a09", card=theme.INK, text=theme.PAPER, mute="#a79e94",
                    faint="#4a443e", rule="#3a352f")
    return dict(ground=theme.GROUND, card=theme.PAPER, text=theme.INK, mute=theme.MUTE,
                faint=theme.GROOVE, rule="#d9d3ca")


# ---- layout ------------------------------------------------------------------------------
def _header_layout(title: str, fmt: str, has_subtitle: bool):
    """Headline lines (max 2, font shrinks for long names), their px size, line height
    and the total header height (eyebrow + headline + subtitle + gap to the rule)."""
    head_size = 84 if fmt != "story" else 96
    inner_w = WIDTH - 2 * MARGIN - 2 * PAD
    while True:
        hf = theme.font(head_size, 800)
        hf.setLetterSpacing(QFont.AbsoluteSpacing, -1.5)
        hfm = QFontMetrics(hf)
        lines = _wrap_title(title, hfm, inner_w, 2)
        fits = not (len(lines) == 2 and lines[-1].endswith("…") and hfm.horizontalAdvance(lines[-1]) > inner_w)
        fits = fits and all(hfm.horizontalAdvance(ln) <= inner_w for ln in lines)
        if fits or head_size <= 44:
            break
        head_size -= 4
    line_h = int(head_size * 1.08)
    height = 44 + len(lines) * line_h + (52 if has_subtitle else 0) + 36
    return lines, head_size, line_h, height


def _list_area_height(fmt: str, header_h: int) -> int:
    _w, h = size_for(fmt)
    footer = 96
    return h - 2 * MARGIN - int(PAD * 0.8) - header_h - footer - 32


def paginate(count: int, fmt: str = "square", header_h: int = 220) -> tuple[list[tuple[int, int]], int]:
    """Split `count` tracks into page slices [(start, end), ...] and pick a shared row
    height: as tall as ROW_MAX allows, shrinking to ROW_MIN, and only then more pages."""
    area = _list_area_height(fmt, header_h)
    if count <= 0:
        return [(0, 0)], ROW_MAX.get(fmt, 64)
    cap = max(1, area // ROW_MIN)
    pages = -(-count // cap)
    per_page = -(-count // pages)
    row = max(ROW_MIN, min(ROW_MAX.get(fmt, 64), area // per_page))
    slices = [(i * per_page, min(count, (i + 1) * per_page)) for i in range(pages)]
    return slices, row


def page_count(title: str, tracks: list, options: SetlistOptions) -> int:
    fmt = options.fmt if options.fmt in FORMATS else "square"
    header_h = _header_layout(title, fmt, bool(options.subtitle.strip()))[3]
    return len(paginate(len(tracks), fmt, header_h)[0])


def _fmt_bpm(bpm) -> str:
    try:
        v = float(bpm)
    except (TypeError, ValueError):
        return ""
    if v <= 0:
        return ""
    return f"{v:.0f}" if abs(v - round(v)) < 0.05 else f"{v:.1f}"


def _bpm_key_text(track: dict) -> str:
    parts = [_fmt_bpm(track.get("bpm")), str(track.get("key") or "").strip()]
    return "   ".join(p for p in parts if p)


def _wrap_title(title: str, fm: QFontMetrics, width: int, max_lines: int) -> list[str]:
    """Greedy wrap by character width (works for Japanese too); last line elided."""
    text = title.strip() or tr("Untitled")
    lines: list[str] = []
    cur = ""
    for word in re.findall(r"\S+\s*|\s+", text):
        if fm.horizontalAdvance((cur + word).rstrip()) <= width or not cur:
            cur += word
            while fm.horizontalAdvance(cur.rstrip()) > width and len(cur) > 1:   # one long word
                k = len(cur)
                while k > 1 and fm.horizontalAdvance(cur[:k]) > width:
                    k -= 1
                lines.append(cur[:k])
                cur = cur[k:]
        else:
            lines.append(cur.rstrip())
            cur = word
    if cur.strip():
        lines.append(cur.rstrip())
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = fm.elidedText(lines[-1] + "…", Qt.ElideRight, width)
        if not lines[-1].endswith("…"):
            lines[-1] += "…"
    return lines


def render_setlist_pages(title: str, tracks: list[dict], options: SetlistOptions | None = None) -> list[QImage]:
    options = options or SetlistOptions()
    if options.fmt not in FORMATS:
        options = replace(options, fmt="square")
    subtitle = options.subtitle.strip()
    header = _header_layout(title, options.fmt, bool(subtitle))
    slices, row_h = paginate(len(tracks), options.fmt, header[3])
    n_pages = len(slices)
    return [_render_page(title, tracks, options, subtitle, header, s, row_h, i + 1, n_pages)
            for i, s in enumerate(slices)]


def render_setlist_image(title: str, tracks: list[dict], options: SetlistOptions | None = None,
                         page: int = 0) -> QImage:
    pages = render_setlist_pages(title, tracks, options)
    return pages[max(0, min(page, len(pages) - 1))]


def _render_page(title, tracks, options, subtitle, header, span, row_h, page_no, n_pages) -> QImage:
    pal = _palette(options.theme)
    w, h = size_for(options.fmt)
    img = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
    img.fill(QColor(pal["ground"]))
    p = QPainter(img)
    p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing | QPainter.SmoothPixmapTransform)

    card = QRectF(MARGIN, MARGIN, w - 2 * MARGIN, h - 2 * MARGIN)
    path = QPainterPath()
    path.addRoundedRect(card, 36, 36)
    p.fillPath(path, QColor(pal["card"]))

    left = card.left() + PAD
    right = card.right() - PAD
    inner_w = int(right - left)
    top = card.top() + PAD * 0.8

    # --- eyebrow: orange + blue dots, "SETLIST", page badge
    eyebrow_font = theme.font(20, 700)
    eyebrow_font.setLetterSpacing(QFont.AbsoluteSpacing, 3.0)
    p.setFont(eyebrow_font)
    p.setPen(QColor(pal["mute"]))
    p.setBrush(QColor(theme.S2))
    p.setPen(Qt.NoPen)
    p.drawEllipse(QRectF(left, top + 3, 16, 16))
    p.setBrush(QColor(theme.DDJ))
    p.drawEllipse(QRectF(left + 22, top + 3, 16, 16))
    p.setPen(QColor(pal["mute"]))
    p.setFont(eyebrow_font)
    p.drawText(QRectF(left + 52, top - 4, 400, 32), Qt.AlignVCenter | Qt.AlignLeft, "SETLIST")
    if n_pages > 1:
        p.drawText(QRectF(right - 200, top - 4, 200, 32), Qt.AlignVCenter | Qt.AlignRight,
                   f"{page_no}/{n_pages}")

    # --- headline (up to 2 lines, shrinks for long names)
    lines, head_size, line_h, header_h = header
    hf = theme.font(head_size, 800)
    hf.setLetterSpacing(QFont.AbsoluteSpacing, -1.5)
    hfm = QFontMetrics(hf)
    p.setFont(hf)
    p.setPen(QColor(pal["text"]))
    y = top + 44
    for line in lines:
        p.drawText(QRectF(left, y, inner_w, line_h), Qt.AlignVCenter | Qt.AlignLeft,
                   hfm.elidedText(line, Qt.ElideRight, inner_w))
        y += line_h
    if subtitle:
        sf = theme.font(30, 500)
        p.setFont(sf)
        p.setPen(QColor(pal["mute"]))
        sfm = QFontMetrics(sf)
        p.drawText(QRectF(left, y + 8, inner_w, 40), Qt.AlignVCenter | Qt.AlignLeft,
                   sfm.elidedText(subtitle, Qt.ElideRight, inner_w))

    # --- rule under header (orange short accent over a hairline)
    rule_y = top + header_h - 12
    p.setPen(QPen(QColor(pal["rule"]), 2))
    p.drawLine(int(left), int(rule_y), int(right), int(rule_y))
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(theme.S2))
    p.drawRoundedRect(QRectF(left, rule_y - 2, 72, 5), 2.5, 2.5)

    # --- tracklist
    rows = tracks[span[0]:span[1]]
    list_top = rule_y + 20
    title_px = max(18, min(36, int(row_h * 0.42)))
    sub_px = max(15, min(29, int(row_h * 0.34)))
    tf = theme.font(title_px, 700)
    af = theme.font(title_px, 500)
    mf = theme.font(sub_px, 600)
    tfm, afm, mfm = QFontMetrics(tf), QFontMetrics(af), QFontMetrics(mf)

    num_w = int(QFontMetrics(mf).horizontalAdvance("00") + 28) if options.show_numbers else 0
    meta_texts = [_bpm_key_text(t) if options.show_bpm_key else "" for t in rows]
    meta_w = max((mfm.horizontalAdvance(t) for t in meta_texts), default=0)
    meta_gap = 24 if meta_w else 0
    text_x = left + num_w
    text_w = int(right - text_x - meta_w - meta_gap)

    for i, t in enumerate(rows):
        ry = list_top + i * row_h
        if i > 0:
            p.setPen(QPen(QColor(pal["rule"]), 1))
            p.drawLine(int(left), int(ry), int(right), int(ry))
        if options.show_numbers:
            p.setFont(mf)
            p.setPen(QColor(theme.S2))
            p.drawText(QRectF(left, ry, num_w, row_h), Qt.AlignVCenter | Qt.AlignLeft,
                       f"{span[0] + i + 1:02d}")
        ttl = str(t.get("title") or "").strip() or tr("Untitled")
        art = str(t.get("artist") or "").strip()
        ttl_shown = tfm.elidedText(ttl, Qt.ElideRight, text_w)
        tw = tfm.horizontalAdvance(ttl_shown)
        p.setFont(tf)
        p.setPen(QColor(pal["text"]))
        p.drawText(QRectF(text_x, ry, text_w, row_h), Qt.AlignVCenter | Qt.AlignLeft, ttl_shown)
        sep = "  —  "
        rest = text_w - tw
        if art and ttl_shown == ttl and rest > afm.horizontalAdvance(sep + "WW"):
            p.setFont(af)
            p.setPen(QColor(pal["mute"]))
            p.drawText(QRectF(text_x + tw, ry, rest, row_h), Qt.AlignVCenter | Qt.AlignLeft,
                       afm.elidedText(sep + art, Qt.ElideRight, int(rest)))
        if meta_texts[i]:
            p.setFont(mf)
            p.setPen(QColor(pal["mute"]))
            p.drawText(QRectF(right - meta_w, ry, meta_w, row_h), Qt.AlignVCenter | Qt.AlignRight,
                       meta_texts[i])
    if not rows:
        p.setFont(af)
        p.setPen(QColor(pal["mute"]))
        p.drawText(QRectF(left, list_top, inner_w, row_h), Qt.AlignVCenter, tr("No tracks"))

    # --- footer mark
    ff = theme.font(22, 800)
    ff.setLetterSpacing(QFont.AbsoluteSpacing, 1.0)
    p.setFont(ff)
    fy = card.bottom() - 70
    p.setPen(QColor(pal["faint"]))
    p.setPen(QPen(QColor(pal["rule"]), 2))
    p.drawLine(int(left), int(fy - 14), int(right), int(fy - 14))
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(theme.S2))
    p.drawEllipse(QRectF(right - 62, fy + 8, 12, 12))
    p.setBrush(QColor(theme.DDJ))
    p.drawEllipse(QRectF(right - 44, fy + 8, 12, 12))
    p.setPen(QColor(pal["text"]))
    p.drawText(QRectF(left, fy, 400, 28), Qt.AlignVCenter | Qt.AlignLeft, "moum deck")
    count_font = theme.font(20, 600)
    p.setFont(count_font)
    p.setPen(QColor(pal["mute"]))
    p.drawText(QRectF(left + 150, fy, 400, 28), Qt.AlignVCenter | Qt.AlignLeft,
               trn("{n} track", "{n} tracks", len(tracks)))
    p.end()
    return img


# ---- file naming ---------------------------------------------------------------------------
def safe_file_stem(name: str) -> str:
    stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", name).strip(" ._")
    return stem or "setlist"


def default_file_stem(name: str, on: date | None = None) -> str:
    return f"{safe_file_stem(name)}_{(on or date.today()).isoformat()}"


def page_file_paths(path: str | Path, n_pages: int) -> list[Path]:
    """name.png for one page; name_1.png, name_2.png, ... for several."""
    path = Path(path)
    if path.suffix.lower() != ".png":
        path = path.with_name(path.name + ".png")
    if n_pages <= 1:
        return [path]
    return [path.with_name(f"{path.stem}_{i}{path.suffix}") for i in range(1, n_pages + 1)]


# ---- dialog --------------------------------------------------------------------------------
class SetlistExportDialog(QDialog):
    def __init__(self, title: str, tracks: list[dict], parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(tr("Export setlist image"))
        self._title = title
        self._tracks = tracks
        self._page = 0
        self._pages: list[QImage] = []
        self.options = SetlistOptions(subtitle=date.today().isoformat())

        root = QHBoxLayout(self)
        root.setContentsMargins(20, 20, 20, 20)
        root.setSpacing(20)

        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setMinimumSize(380, 460)
        root.addWidget(self.preview, 1)

        side = QVBoxLayout()
        side.setSpacing(10)
        root.addLayout(side)
        side.addWidget(self._caption(tr("Format")))
        self.format_combo = QComboBox()
        for key, (label, _h) in FORMATS.items():
            self.format_combo.addItem(tr(label), key)
        side.addWidget(self.format_combo)
        side.addWidget(self._caption(tr("Theme")))
        self.theme_combo = QComboBox()
        self.theme_combo.addItem(tr("Light (paper)"), "light")
        self.theme_combo.addItem(tr("Dark (ink)"), "dark")
        side.addWidget(self.theme_combo)
        side.addWidget(self._caption(tr("Subtitle (date / venue)")))
        self.subtitle_edit = QLineEdit(self.options.subtitle)
        side.addWidget(self.subtitle_edit)
        self.bpm_check = QCheckBox(tr("Show BPM / key"))
        self.bpm_check.setChecked(True)
        self.num_check = QCheckBox(tr("Show track numbers"))
        self.num_check.setChecked(True)
        side.addWidget(self.bpm_check)
        side.addWidget(self.num_check)

        nav = QHBoxLayout()
        self.prev_btn = QPushButton("<")
        self.next_btn = QPushButton(">")
        self.page_label = QLabel("")
        self.page_label.setAlignment(Qt.AlignCenter)
        nav.addWidget(self.prev_btn)
        nav.addWidget(self.page_label, 1)
        nav.addWidget(self.next_btn)
        side.addLayout(nav)
        side.addStretch(1)
        self.copy_btn = QPushButton(tr("Copy to clipboard"))
        self.save_btn = QPushButton(tr("Save PNG…"))
        self.save_btn.setDefault(True)
        side.addWidget(self.copy_btn)
        side.addWidget(self.save_btn)

        self.format_combo.currentIndexChanged.connect(self._update)
        self.theme_combo.currentIndexChanged.connect(self._update)
        self.subtitle_edit.textChanged.connect(self._update)
        self.bpm_check.toggled.connect(self._update)
        self.num_check.toggled.connect(self._update)
        self.prev_btn.clicked.connect(lambda: self._flip(-1))
        self.next_btn.clicked.connect(lambda: self._flip(1))
        self.copy_btn.clicked.connect(self.copy_to_clipboard)
        self.save_btn.clicked.connect(self.save_png)
        self._update()

    @staticmethod
    def _caption(text: str) -> QLabel:
        lab = QLabel(text.upper())
        lab.setStyleSheet(f"color:{theme.MUTE}; font-size:11px; font-weight:700; letter-spacing:1px;")
        return lab

    def current_options(self) -> SetlistOptions:
        return SetlistOptions(fmt=self.format_combo.currentData(), theme=self.theme_combo.currentData(),
                              subtitle=self.subtitle_edit.text(), show_bpm_key=self.bpm_check.isChecked(),
                              show_numbers=self.num_check.isChecked())

    def _flip(self, d: int):
        self._page = max(0, min(len(self._pages) - 1, self._page + d))
        self._show()

    def _update(self, *_):
        self.options = self.current_options()
        self._pages = render_setlist_pages(self._title, self._tracks, self.options)
        self._page = min(self._page, len(self._pages) - 1)
        self._show()

    def _show(self):
        img = self._pages[self._page]
        dpr = self.devicePixelRatioF()
        box_h = 560
        pm = QPixmap.fromImage(img.scaledToHeight(int(box_h * dpr), Qt.SmoothTransformation))
        pm.setDevicePixelRatio(dpr)
        self.preview.setPixmap(pm)
        n = len(self._pages)
        self.page_label.setText(f"{self._page + 1} / {n}" if n > 1 else tr("1 page"))
        self.prev_btn.setEnabled(self._page > 0)
        self.next_btn.setEnabled(self._page < n - 1)

    def copy_to_clipboard(self):
        QGuiApplication.clipboard().setImage(self._pages[0])

    def save_png(self):
        default = str(Path.home() / f"{default_file_stem(self._title)}.png")
        path, _ = QFileDialog.getSaveFileName(self, tr("Save setlist image"), default, "PNG image (*.png)")
        if not path:
            return []
        return self.save_to(path)

    def save_to(self, path: str) -> list[Path]:
        paths = page_file_paths(path, len(self._pages))
        for img, out in zip(self._pages, paths):
            img.save(str(out), "PNG")
        return paths
