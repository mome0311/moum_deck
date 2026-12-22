"""Shared v4 building blocks (pills, segments, round buttons, badges, two-line headings,
tiles, faders, meters). Custom-painted rather than stylesheet-driven so sizes, radii and
colours match the handoff exactly and stay cheap to repaint."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QFrame, QHBoxLayout, QLabel, QSizePolicy, QWidget,
)

from . import theme
from .i18n import TrStr


def _qc(c: str, alpha: float | None = None) -> QColor:
    col = QColor(c)
    if alpha is not None:
        col.setAlphaF(alpha)
    return col


def tight(f: QFont, em: float) -> QFont:
    f.setLetterSpacing(QFont.AbsoluteSpacing, f.pixelSize() * em)
    return f


class TrLabel(QLabel):
    """QLabel that remembers the `tr()` text it was given, so a language switch can
    re-translate it in place (ui/i18n.py retranslate_widgets). `upper` labels are rendered
    upper-case from the translated text."""

    def __init__(self, text="", parent=None, upper: bool = False):
        super().__init__("", parent)
        self._upper = upper
        self._tr = None
        self.setText(text)

    def setText(self, text):  # noqa: N802
        self._tr = (text.src, text.kw) if isinstance(text, TrStr) else None
        super().setText(text.upper() if self._upper else text)


def label(text: str = "", px: int = 13, weight: int = 500, color: str | None = None,
          upper: bool = False, spacing_em: float = 0.0, parent=None) -> QLabel:
    color = color or theme.INK     # read now, not at import: the palette can change
    lbl = TrLabel(text, parent, upper=upper)
    f = theme.font(px, weight)
    if spacing_em:
        tight(f, spacing_em)
    lbl.setFont(f)
    lbl.setStyleSheet(f"color:{color}; background:transparent;")
    return lbl


def small_label(text: str, parent=None) -> QLabel:
    """10-11px / 700 / uppercase / mute - the mockup's small label style."""
    return label(text, 11, 700, theme.MUTE, upper=True, spacing_em=0.05, parent=parent)


def set_label_color(lbl: QLabel, color: str):
    lbl.setStyleSheet(f"color:{color}; background:transparent;")


# ---- tiles ------------------------------------------------------------------------------
class Tile(QFrame):
    """Rounded flat surface (no shadow - README: tiles have no shadow)."""

    def __init__(self, color: str | None = None, radius: int = 24, parent=None):
        super().__init__(parent)
        self.color = color or theme.TILE
        self.radius = radius
        self.setAttribute(Qt.WA_StyledBackground, False)

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(_qc(self.color))
        p.drawRoundedRect(QRectF(self.rect()), self.radius, self.radius)
        p.end()


# ---- two-line heading ------------------------------------------------------------------
class TwoLineHeading(QWidget):
    """Same size, weight 800: line 1 ink, line 2 soft. line-height ~1.02."""

    def __init__(self, line1: str = "", line2: str = "", px: int = 22, parent=None, spacing_em: float = -0.02,
                 wrap_first: bool = False):
        super().__init__(parent)
        self._l1, self._l2 = line1, line2
        # wrap_first (deck title): a line 1 too long for the width wraps onto line 2 (line 2 is
        # then not shown); whatever is not shown in full is in the tooltip
        self._wrap_first = wrap_first
        self._hint = ""
        self._tip = ""
        self._tr_lines = tuple((t.src, t.kw) if isinstance(t, TrStr) else None for t in (line1, line2))
        self._font = tight(theme.font(px, 800), spacing_em)
        self._px = px
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(int(px * 2.08) + 2)

    def set_lines(self, line1: str, line2: str):
        self._tr_lines = tuple((t.src, t.kw) if isinstance(t, TrStr) else None for t in (line1, line2))
        if (line1, line2) != (self._l1, self._l2):
            self._l1, self._l2 = line1, line2
            self.updateGeometry()
            self.update()
        self._refresh_tip()

    def set_px(self, px: int):
        self._font = tight(theme.font(px, 800), -0.02)
        self._px = px
        self.setFixedHeight(int(px * 2.08) + 2)
        self.update()
        self._refresh_tip()

    def _split_to_fit(self, fm: QFontMetrics, text: str, width: int) -> tuple[str, str]:
        """The longest start of text that fits width, at a space if there is one (else at a
        character, e.g. Japanese titles), and the rest."""
        if fm.horizontalAdvance(text) <= width:
            return text, ""
        cut = 0
        for i in range(1, len(text) + 1):
            if fm.horizontalAdvance(text[:i]) > width:
                break
            cut = i
        space = text.rfind(" ", 0, cut + 1)
        if space > 0:
            cut = space
        cut = max(cut, 1)
        return text[:cut].rstrip(), text[cut:].lstrip()

    def shown_lines(self, width: int | None = None) -> list[tuple[str, str]]:
        """(text, colour) of the two lines as painted at this width (texts already elided)."""
        fm = QFontMetrics(self._font)
        w = self.width() if width is None else width
        if self._wrap_first and fm.horizontalAdvance(self._l1) > w:
            first, rest = self._split_to_fit(fm, self._l1, w)
            lines = ((first, theme.INK), (rest, theme.INK))
        else:
            lines = ((self._l1, theme.INK), (self._l2, theme.SOFT))
        return [(fm.elidedText(t, Qt.ElideRight, w), c) for t, c in lines]

    def is_cut(self) -> bool:
        """True when part of either line is not shown (elided, or line 2 given way to a wrap)."""
        shown = "".join(t for t, _ in self.shown_lines()).replace(" ", "")
        full = (self._l1 + self._l2).replace(" ", "")
        return shown != full

    def set_hint(self, hint: str):
        """The tooltip's own hint (e.g. how to drag the track); the full lines go above it
        when the heading is cut."""
        self._hint = hint
        self._tip = None
        self._refresh_tip()

    def _refresh_tip(self):
        full = "\n".join(t for t in (self._l1, self._l2.strip()) if t) if self._wrap_first and self.is_cut() else ""
        tip = "\n\n".join(t for t in (full, self._hint) if t)
        if tip != self._tip:
            self._tip = tip
            self.setToolTip(tip)

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._refresh_tip()

    def sizeHint(self):  # noqa: N802
        fm = QFontMetrics(self._font)
        w = max(fm.horizontalAdvance(self._l1), fm.horizontalAdvance(self._l2)) + 2
        return QSize(w, self.height())

    def minimumSizeHint(self):  # noqa: N802
        return QSize(40, self.height())

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.TextAntialiasing)
        p.setFont(self._font)
        fm = QFontMetrics(self._font)
        line_h = self._px * 1.04
        for i, (elided, color) in enumerate(self.shown_lines()):
            p.setPen(_qc(color))
            baseline = i * line_h + (line_h + fm.ascent() - fm.descent()) / 2
            p.drawText(QPointF(0, baseline), elided)
        p.end()


# ---- badges / dots ---------------------------------------------------------------------
class Badge(QWidget):
    """Deck letter in a coloured circle, white text."""

    def __init__(self, letter: str, color: str, size: int = 44, parent=None):
        super().__init__(parent)
        self.letter = letter
        self.color = color
        self.set_size(size)

    def set_size(self, size: int):
        self._size = size
        self.setFixedSize(size, size)
        self.update()

    def set_color(self, color: str):
        if color != self.color:
            self.color = color
            self.update()

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(_qc(self.color))
        p.drawEllipse(QRectF(0, 0, self._size, self._size))
        p.setPen(_qc(theme.ON_ACCENT))
        p.setFont(theme.font(round(self._size * 0.5), 800))
        p.drawText(QRectF(0, 0, self._size, self._size), Qt.AlignCenter, self.letter)
        p.end()


class Dot(QWidget):
    def __init__(self, color: str, size: int = 12, parent=None):
        super().__init__(parent)
        self.color = color
        self.setFixedSize(size, size)

    def set_color(self, color: str):
        if color != self.color:
            self.color = color
            self.update()

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(_qc(self.color))
        p.drawEllipse(QRectF(self.rect()))
        p.end()


# ---- buttons -----------------------------------------------------------------------------
class Pill(QAbstractButton):
    """Pill chip/button. variant: 'chip' (raised off / ink on), 'primary' (always ink),
    'secondary' (always raised), 'paper', 'dotted' (1.5px dotted groove border),
    'ghost' (transparent; used inside segments)."""

    def __init__(self, text: str = "", height: int = 28, px: int = 12, weight: int = 700,
                 variant: str = "chip", checkable: bool = False, pad: int | None = None, parent=None):
        super().__init__(parent)
        self.setText(text)
        self.setCheckable(checkable)
        self.variant = variant
        self._h = height
        self._font = theme.font(px, weight)
        self._pad = pad if pad is not None else max(10, int(height * 0.45))
        self.setFixedHeight(height)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.active_override: bool | None = None
        self.dot_color: str | None = None
        self._hover = False

    def setText(self, text):  # noqa: N802
        self._tr = (text.src, text.kw) if isinstance(text, TrStr) else None
        super().setText(text)
        if hasattr(self, "_font"):
            self.updateGeometry()

    def set_active(self, on: bool):
        """Visual on/off without changing the checkable state (for state-driven chips)."""
        if self.active_override != on:
            self.active_override = on
            self.update()

    def is_on(self) -> bool:
        return self.active_override if self.active_override is not None else self.isChecked()

    def sizeHint(self):  # noqa: N802
        fm = QFontMetrics(self._font)
        extra = 16 if self.dot_color else 0
        return QSize(fm.horizontalAdvance(self.text()) + 2 * self._pad + extra, self._h)

    def minimumSizeHint(self):  # noqa: N802
        return self.sizeHint()

    def enterEvent(self, e):  # noqa: N802
        self._hover = True
        self.update()

    def leaveEvent(self, e):  # noqa: N802
        self._hover = False
        self.update()

    def _colors(self) -> tuple[QColor | None, QColor]:
        on = self.is_on()
        v = self.variant
        if not self.isEnabled() and v in ("primary", "secondary", "chip"):
            return _qc(theme.RAISED), _qc(theme.SOFT)
        if v == "primary" or (v in ("chip", "ghost", "paper") and on):
            return _qc(theme.INK), _qc(theme.PAPER)
        if v == "secondary" or v == "chip":
            return _qc(theme.PAPER if self._hover and v == "chip" else theme.RAISED), _qc(theme.INK)
        if v == "paper":
            return _qc(theme.PAPER), _qc(theme.INK)
        return None, _qc(theme.INK)

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        fill, fg = self._colors()
        rad = r.height() / 2
        if fill is not None:
            p.setPen(Qt.NoPen)
            p.setBrush(fill)
            p.drawRoundedRect(r, rad, rad)
        if self.variant == "dotted":
            pen = QPen(_qc(theme.GROOVE), 1.5, Qt.DotLine)
            p.setPen(pen)
            p.setBrush(_qc(theme.RAISED) if self._hover else Qt.NoBrush)
            p.drawRoundedRect(r, rad, rad)
        if not self.isEnabled():
            fg = _qc(theme.SOFT)
        p.setFont(self._font)
        text_rect = self.rect()
        if self.dot_color:
            # identity dot before the label (controller switcher: S2 orange / DDJ blue)
            fm = QFontMetrics(self._font)
            total = 8 + 8 + fm.horizontalAdvance(self.text())
            x = (self.width() - total) / 2
            p.setPen(Qt.NoPen)
            p.setBrush(_qc(self.dot_color))
            p.drawEllipse(QRectF(x, self.height() / 2 - 4, 8, 8))
            text_rect = self.rect().adjusted(16, 0, 0, 0)
        p.setPen(fg)
        p.drawText(text_rect, Qt.AlignCenter, self.text())
        p.end()


class Segment(QWidget):
    """Segmented pill control: groove (well/tile/raised) + ghost items; the selected item
    is ink-filled. Emits `changed(key)` on user clicks only."""
    changed = Signal(str)

    def __init__(self, items: list[tuple[str, str]], current: str | None = None, groove: str | None = None,
                 item_height: int = 24, px: int = 12, pad: int = 4, item_pad: int | None = None,
                 stretch: bool = False, parent=None):
        super().__init__(parent)
        self.groove = groove or theme.WELL
        self.buttons: dict[str, Pill] = {}
        self._pad = pad
        lay = QHBoxLayout(self)
        lay.setContentsMargins(pad, pad, pad, pad)
        lay.setSpacing(2)
        for key, text in items:
            b = Pill(text, height=item_height, px=px, variant="ghost", pad=item_pad)
            b.clicked.connect(lambda _c=False, k=key: self._clicked(k))
            self.buttons[key] = b
            lay.addWidget(b, 1 if stretch else 0)
        self.setFixedHeight(item_height + 2 * pad)
        self._current = None
        self.set_current(current if current is not None else (items[0][0] if items else None))

    def current(self) -> str | None:
        return self._current

    def set_current(self, key: str | None):
        self._current = key
        for k, b in self.buttons.items():
            b.set_active(k == key)

    def _clicked(self, key: str):
        self.set_current(key)
        self.changed.emit(key)

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(_qc(self.groove))
        r = QRectF(self.rect())
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        p.end()


class CircleButton(QAbstractButton):
    """Round transport button. variant 'raised' (CUE) or 'play' (2px ink border; filled
    ink while active/playing, paper otherwise)."""

    def __init__(self, text: str, diameter: int = 84, px: int = 15, variant: str = "raised", parent=None):
        super().__init__(parent)
        self.setText(text)
        self.variant = variant
        self._font = theme.font(px, 800)
        self.active = False
        self.set_diameter(diameter, px)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)

    def setText(self, text):  # noqa: N802
        self._tr = (text.src, text.kw) if isinstance(text, TrStr) else None
        super().setText(text)
        self.updateGeometry()

    def set_diameter(self, d: int, px: int | None = None, height: int | None = None):
        self._d = d
        if px:
            self._font = theme.font(px, 800)
        self.setFixedSize(d, height or d)
        self.update()

    def set_active(self, on: bool):
        if on != self.active:
            self.active = on
            self.update()

    def sizeHint(self):  # noqa: N802
        return self.size()

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if self.variant == "play":
            p.setPen(QPen(_qc(theme.INK), 2))
            p.setBrush(_qc(theme.INK if self.active else theme.PAPER))
            fg = theme.PAPER if self.active else theme.INK
        else:
            p.setPen(Qt.NoPen)
            p.setBrush(_qc(theme.INK if self.active else theme.RAISED))
            fg = theme.PAPER if self.active else theme.INK
        if self.isDown():
            p.setBrush(_qc(theme.WELL))
        p.drawEllipse(r)
        p.setPen(_qc(fg))
        p.setFont(self._font)
        p.drawText(self.rect(), Qt.AlignCenter, self.text())
        p.end()


# ---- faders / meters ---------------------------------------------------------------------
class Fader(QWidget):
    """Vertical or horizontal fader. groove: `groove_w` px wide, WELL, rounded; cap ink
    `cap` (w,h) radius 5 with an 18x2 ground centre line. Value 0..1 (bipolar callers map
    it). `center_line` draws the groove-coloured centre tick (tempo / crossfader)."""
    valueChanged = Signal(float)

    def __init__(self, orientation=Qt.Vertical, value: float = 0.0, groove_w: int = 12,
                 cap: tuple[int, int] = (32, 16), center_line: bool = False, parent=None, ticks: bool = False):
        super().__init__(parent)
        self.ticks = ticks            # a scale of 11 marks beside the groove (vertical faders only)
        self.orientation = orientation
        self._value = value
        self.groove_w = groove_w
        self.cap = cap
        self.center_line = center_line
        self._drag = False
        self.setCursor(Qt.PointingHandCursor)
        if orientation == Qt.Vertical:
            self.setMinimumSize(max(cap[0], groove_w) + 2, 60)
            self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        else:
            self.setMinimumSize(80, max(cap[1], groove_w) + 2)
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def value(self) -> float:
        return self._value

    def setValue(self, v: float):  # noqa: N802
        v = max(0.0, min(1.0, v))
        if abs(v - self._value) > 1e-6:
            self._value = v
            self.update()

    def sync_value(self, v: float):
        """Follow an external change (hardware fader) without emitting valueChanged."""
        if not self._drag and abs(v - self._value) > 0.002:
            self.setValue(v)

    def _track(self) -> tuple[float, float]:
        if self.orientation == Qt.Vertical:
            half = self.cap[1] / 2
            return half, self.height() - half
        half = self.cap[0] / 2
        return half, self.width() - half

    def _pos_for_value(self) -> float:
        a, b = self._track()
        if self.orientation == Qt.Vertical:
            return b - self._value * (b - a)
        return a + self._value * (b - a)

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        p.setPen(Qt.NoPen)
        p.setBrush(_qc(theme.WELL))
        g = self.groove_w
        if self.orientation == Qt.Vertical:
            p.drawRoundedRect(QRectF((w - g) / 2, 0, g, h), g / 2, g / 2)
            if self.ticks:
                a, b = self._track()
                p.setBrush(_qc(theme.GROOVE))
                gx = (w - g) / 2 - 3
                for i in range(11):
                    n = 8.0 if i % 5 == 0 else 4.0
                    if gx - n >= 0:
                        p.drawRect(QRectF(gx - n, a + i * (b - a) / 10 - 0.75, n, 1.5))
            if self.center_line:
                p.setBrush(_qc(theme.GROOVE))
                p.drawRect(QRectF((w - 18) / 2, h / 2 - 1, 18, 2))
            y = self._pos_for_value()
            cw, ch = self.cap
            p.setBrush(_qc(theme.INK))
            p.drawRoundedRect(QRectF((w - cw) / 2, y - ch / 2, cw, ch), 5, 5)
            p.setBrush(_qc(theme.GROUND))
            lw = min(18, cw - 10)
            p.drawRect(QRectF((w - lw) / 2, y - 1, lw, 2))
        else:
            p.drawRoundedRect(QRectF(0, (h - g) / 2, w, g), g / 2, g / 2)
            if self.center_line:
                p.setBrush(_qc(theme.GROOVE))
                p.drawRect(QRectF(w / 2 - 1, (h - 18) / 2, 2, 18))
            x = self._pos_for_value()
            cw, ch = self.cap
            p.setBrush(_qc(theme.INK))
            p.drawRoundedRect(QRectF(x - cw / 2, (h - ch) / 2, cw, ch), 5, 5)
            p.setBrush(_qc(theme.GROUND))
            lh = min(18, ch - 10)
            p.drawRect(QRectF(x - 1, (h - lh) / 2, 2, lh))
        p.end()

    def _set_from_pos(self, pos):
        a, b = self._track()
        if self.orientation == Qt.Vertical:
            v = (b - pos.y()) / max(1.0, b - a)
        else:
            v = (pos.x() - a) / max(1.0, b - a)
        v = max(0.0, min(1.0, v))
        if abs(v - self._value) > 1e-6:
            self._value = v
            self.update()
            self.valueChanged.emit(v)

    def mousePressEvent(self, e):  # noqa: N802
        self._drag = True
        self._set_from_pos(e.position())

    def mouseMoveEvent(self, e):  # noqa: N802
        if self._drag:
            self._set_from_pos(e.position())

    def mouseReleaseEvent(self, e):  # noqa: N802
        self._drag = False

    def mouseDoubleClickEvent(self, e):  # noqa: N802
        if self.center_line:
            self._value = 0.5
            self.update()
            self.valueChanged.emit(0.5)

    def wheelEvent(self, e):  # noqa: N802
        step = 0.02 if e.angleDelta().y() > 0 else -0.02
        self._value = max(0.0, min(1.0, self._value + step))
        self.update()
        self.valueChanged.emit(self._value)


class LegendMark(QWidget):
    """Controller Setup legend glyphs: 'done' ink dot, 'todo' dotted ring, 'selected'
    ink-outlined rounded square."""

    def __init__(self, kind: str, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.setFixedSize(14, 14)

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(2, 2, 10, 10)
        if self.kind == "done":
            p.setPen(Qt.NoPen)
            p.setBrush(_qc(theme.INK))
            p.drawEllipse(r)
        elif self.kind == "todo":
            p.setPen(QPen(_qc(theme.GROOVE), 2, Qt.DotLine))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(r)
        else:
            p.setPen(QPen(_qc(theme.INK), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(1, 1, 12, 12), 3, 3)
        p.end()


class Meter(QWidget):
    """Vertical level meter: 6px wide groove (WELL), ink level from the bottom. Like a DJ
    mixer the top of the scale lights up: orange from HOT_DB, red from CLIP_DB."""

    SCALE_DB = 60.0      # the bar spans -60 .. 0 dBFS
    HOT_DB = -6.0
    CLIP_DB = -1.0

    def __init__(self, width: int = 6, parent=None):
        super().__init__(parent)
        self.setFixedWidth(width)
        self.setMinimumHeight(30)
        self._level = 0.0

    def set_db(self, db: float):
        level = max(0.0, min(1.0, (db + self.SCALE_DB) / self.SCALE_DB))
        if abs(level - self._level) > 0.01:
            self._level = level
            self.update()

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        w, h = self.width(), self.height()
        p.setBrush(_qc(theme.WELL))
        p.drawRoundedRect(QRectF(0, 0, w, h), w / 2, w / 2)
        lh = h * self._level
        if lh > 0.5:
            path = QPainterPath()
            path.addRoundedRect(QRectF(0, 0, w, h), w / 2, w / 2)
            p.setClipPath(path)
            top = h - lh                                   # y of the bar's top edge
            hot_y = h * (1.0 - (self.SCALE_DB + self.HOT_DB) / self.SCALE_DB)
            clip_y = max(h * (1.0 - (self.SCALE_DB + self.CLIP_DB) / self.SCALE_DB), 3.0)   # >= 3px so it reads
            zones = ((hot_y, h, theme.INK), (clip_y, hot_y, theme.METER_HOT), (0.0, clip_y, theme.METER_CLIP))
            for y0, y1, color in zones:
                y0 = max(y0, top)
                if y1 > y0:
                    p.setBrush(_qc(color))
                    p.drawRect(QRectF(0, y0, w, y1 - y0))
        p.end()


def hbox(*widgets, spacing: int = 8, margins=(0, 0, 0, 0)) -> QHBoxLayout:
    lay = QHBoxLayout()
    lay.setSpacing(spacing)
    lay.setContentsMargins(*margins)
    for w in widgets:
        if w is None:
            lay.addStretch(1)
        elif isinstance(w, int):
            lay.addSpacing(w)
        elif isinstance(w, QWidget):
            lay.addWidget(w)
        else:
            lay.addLayout(w)
    return lay


def dispose(widget: QWidget | None):
    """Remove a widget that was taken out of a layout: hide it right away (deleteLater
    only runs on a later event-loop pass, and until then the orphan would still paint at
    its old position over the rebuilt layout), detach it, then delete it."""
    if widget is None:
        return
    # Keep the keyboard focus inside the window (e.g. the "Next" button that started this
    # rebuild): on macOS a full-screen window whose focus widget leaves it lets the system
    # switch to another Space - pressing Next in the setup guide jumped to the desktop.
    focus = QApplication.focusWidget()
    if focus is not None and (focus is widget or widget.isAncestorOf(focus)):
        host = widget.parentWidget()
        if host is not None:
            host.setFocus(Qt.OtherFocusReason)
        else:
            focus.clearFocus()
    widget.hide()
    # no setParent(None): that briefly turned the widget into a window of its own (the same
    # macOS Space switch); hidden, it no longer paints, and deleteLater removes it
    widget.deleteLater()
