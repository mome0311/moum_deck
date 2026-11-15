"""Draws the frames of the mix video: the decks' tracks (with cover art), the elapsed time and the
setlist built up so far; then the closing screens - the finished setlist, the user's own logo (if
one is set) and the moum deck logo. Pure (QImage in, no widgets), so it runs in tests without a
window. Colours come from the fixed light / dark token sets, not from the live UI theme, so a
recording looks the same whatever the app is showing.

Text is never cut short with "...": it wraps, and shrinks until it fits its box."""
from __future__ import annotations

import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush, QColor, QConicalGradient, QFontMetrics, QFontMetricsF, QImage, QPainter, QPainterPath, QPen,
    QRadialGradient,
)

from ..video.options import MixVideoOptions
from ..video.session import DeckInfo, MixVideoSession, SetlistEntry
from . import theme
from .i18n import tr
from .jog_wheel import RPM

MARGIN = 64
ROW_MIN = 34                 # smallest setlist row; below it the live list scrolls / the final list uses columns
GAP = 28
MIN_PX = 13                  # text shrinks no further than this (it is never elided)
LOGO_FILE = Path(__file__).parent / "icons" / "moum_icon_512.png"

ArtProvider = Callable[[str], "QImage | None"]
_logo_cache: dict[str, QImage] = {}


def default_art(path: str) -> QImage | None:
    """The cover of an audio file via the app's artwork cache (None while it is still loading)."""
    if not path:
        return None
    from .artwork_cache import artwork_cache

    img = artwork_cache().image(path)
    return img if img is not None and not img.isNull() else None


class _HiResCovers:
    """Full-size covers for the big jacket disc. The artwork cache keeps 256 px thumbnails, which
    turn soft when stretched over a 1400 px disc, so the disc reads the original picture from the
    file (once, on a worker thread) and keeps a few of them."""
    MAX_SIDE = 1800
    KEEP = 6

    def __init__(self):
        self._lock = threading.Lock()
        self._images: OrderedDict[str, QImage] = OrderedDict()      # a null QImage = the file has no cover
        self._pending: set[str] = set()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="hires-cover")

    def ready(self, path: str) -> bool:
        with self._lock:
            return path in self._images

    def get(self, path: str) -> QImage | None:
        if not path:
            return None
        with self._lock:
            if path in self._images:
                self._images.move_to_end(path)
                img = self._images[path]
                return None if img.isNull() else img
            if path not in self._pending:
                self._pending.add(path)
                self._pool.submit(self._load, path)
        return None

    def _load(self, path: str):
        img = QImage()
        try:
            from ..library.artwork import extract_artwork

            data = extract_artwork(Path(path))
            if data:
                raw = QImage.fromData(data)
                if not raw.isNull():
                    img = raw
                    if max(raw.width(), raw.height()) > self.MAX_SIDE:
                        img = raw.scaled(self.MAX_SIDE, self.MAX_SIDE, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        except Exception:  # noqa: BLE001 - a broken cover is just no cover
            img = QImage()
        with self._lock:
            self._pending.discard(path)
            self._images[path] = img
            while len(self._images) > self.KEEP:
                self._images.popitem(last=False)


_hires = _HiResCovers()


def hires_art(path: str) -> QImage | None:
    return _hires.get(path)


def hires_ready(path: str) -> bool:
    return not path or _hires.ready(path)


def palette_for(name: str, overrides: dict | None = None) -> dict:
    """The theme's colours with the user's own colours (options.colors) laid over them."""
    pal = _pal(name)
    o = overrides or {}
    if "ground" in o:
        pal["ground"] = o["ground"]
    if "card" in o:
        card = QColor(o["card"])
        pal["card"] = o["card"]
        pal["well"] = card.darker(135).name()           # the empty cover / sunken parts follow the card colour
        pal["raised"] = card.lighter(130).name()
    if "text" in o:
        pal["text"] = o["text"]
    if "mute" in o:
        pal["mute"] = o["mute"]
        ground, mute = QColor(pal["ground"]), QColor(o["mute"])
        pal["soft"] = QColor((ground.red() + mute.red() * 2) // 3, (ground.green() + mute.green() * 2) // 3,
                             (ground.blue() + mute.blue() * 2) // 3).name()
    if "accent" in o:
        pal["s2"] = o["accent"]
    if "accent2" in o:
        pal["ddj"] = o["accent2"]
    if "rule" in o:
        pal["rule"] = o["rule"]
    return pal


def _pal(name: str) -> dict:
    t = theme.DARK if name == "dark" else theme.LIGHT
    return dict(ground=t["GROUND"], card=t["TILE"], text=t["INK"], mute=t["MUTE"], soft=t["SOFT"],
                rule=t["GROOVE"], s2=t["S2"], ddj=t["DDJ"], on=t["ON_ACCENT"], well=t["WELL"], raised=t["RAISED"])


def _accent(pal: dict, deck_id: str) -> QColor:
    return QColor(pal["s2"] if deck_id in ("1", "2") else pal["ddj"])


def format_elapsed(sec: float) -> str:
    sec = int(max(0, sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def headline(options: MixVideoOptions, playlist_name: str = "") -> str:
    return options.title.strip() or playlist_name.strip() or "moum deck"


# ---- text ----------------------------------------------------------------------------------
def _flags(align=Qt.AlignLeft, valign=Qt.AlignVCenter, wrap=True, anywhere=False) -> int:
    f = align.value | valign.value
    if wrap:
        f |= Qt.TextWordWrap.value
        if anywhere:                      # a single word wider than the box: break inside it
            f |= Qt.TextWrapAnywhere.value
    return f


def _fit(p: QPainter, rect: QRectF, text: str, px: int, weight: int, color, align=Qt.AlignLeft,
         valign=Qt.AlignVCenter, min_px: int = MIN_PX) -> int:
    """Draw `text` wrapped inside `rect` (at word boundaries), shrinking from `px` until it fits.
    Never cut short. Returns the size used."""
    if not text:
        return px
    size = max(min_px, int(px))
    words = text.split()
    while True:
        f = theme.font(size, weight)
        fm = QFontMetricsF(f)
        anywhere = any(fm.horizontalAdvance(w) > rect.width() for w in words)
        flags = _flags(align, valign, anywhere=anywhere)
        height = fm.boundingRect(QRectF(0, 0, rect.width(), 1e6), flags, text).height()
        if height <= rect.height() or size <= min_px:
            break
        size = max(min_px, size - max(1, int(size * 0.07)))
    p.setFont(f)
    p.setPen(QColor(color))
    p.drawText(rect, flags, text)
    return size


def _line(p: QPainter, rect: QRectF, text: str, px: int, weight: int, color, align=Qt.AlignLeft):
    """A single line that must not wrap (numbers, times)."""
    p.setFont(theme.font(px, weight))
    p.setPen(QColor(color))
    p.drawText(rect, _flags(align, wrap=False), text)


def _width(text: str, px: int, weight: int) -> float:
    return QFontMetrics(theme.font(px, weight)).horizontalAdvance(text)


def _info_line(artist: str, bpm, key: str, options: MixVideoOptions) -> tuple[str, str]:
    left = artist if options.show_artist else ""
    bits = []
    if options.show_bpm_key:
        if bpm:
            bits.append(f"{bpm:.1f} BPM")
        if key:
            bits.append(key)
    return left, "  ·  ".join(bits)


# ---- pictures ------------------------------------------------------------------------------
def _draw_image(p: QPainter, rect: QRectF, img: QImage, radius: float):
    """Cover cropped to fill `rect` (square covers stay square), rounded corners."""
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    p.save()
    p.setClipPath(path)
    scaled = img.scaled(int(rect.width()), int(rect.height()), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    p.drawImage(rect.topLeft().x() - (scaled.width() - rect.width()) / 2,
                rect.topLeft().y() - (scaled.height() - rect.height()) / 2, scaled)
    p.restore()


def _draw_cover(p: QPainter, rect: QRectF, path: str, art: ArtProvider, pal: dict, options: MixVideoOptions):
    radius = rect.width() * 0.08
    img = art(path) if options.show_artwork else None
    if img is not None:
        _draw_image(p, rect, img, radius)
    else:
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(pal["well"]))
        p.drawRoundedRect(rect, radius, radius)


def moum_logo() -> QImage | None:
    if "moum" not in _logo_cache and LOGO_FILE.is_file():
        img = QImage(str(LOGO_FILE))
        if not img.isNull():
            _logo_cache["moum"] = img
    return _logo_cache.get("moum")


def load_custom_logo(path: str) -> QImage | None:
    if not path:
        return None
    img = QImage(path)
    return None if img.isNull() else img


# ---- the jacket of the track playing now -----------------------------------------------------
def now_playing(decks: list[DeckInfo]) -> DeckInfo | None:
    """The deck whose track is on air: playing with the loudest channel fader; when nothing is
    playing, a loaded deck that is not cued away (so the picture does not blink between tracks)."""
    live = [d for d in decks if d.loaded and d.title and not d.hidden]
    playing = [d for d in live if d.playing]
    pool = playing or live
    return max(pool, key=lambda d: (d.fader, d.deck_id == "1"), default=None)


def _silver(c: QPointF) -> QConicalGradient:
    """Bare brushed silver (the unprinted hub of a CD)."""
    metal = QConicalGradient(c, 40)
    for stop, level in ((0.00, 214), (0.12, 244), (0.25, 190), (0.37, 236), (0.50, 210),
                        (0.62, 246), (0.75, 186), (0.87, 238), (1.00, 214)):
        metal.setColorAt(stop, QColor(level, level, min(255, level + 5)))
    return metal


def style_disc(cover: QImage, style: str) -> QImage:
    """Dress the square cover (side 2r) as a vinyl record (the cover is its label) or a CD seen from
    its printed side (the cover is the disc's artwork, with a bare silver hub). The result keeps its
    transparent corners and hole, and turns as one piece with the platter angle."""
    if style not in ("record", "cd"):
        return cover
    side = cover.width()
    r = side / 2.0
    c = QPointF(r, r)
    out = QImage(side, side, QImage.Format_ARGB32_Premultiplied)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
    whole = QPainterPath()
    whole.addEllipse(c, r, r)

    def disc_clip(radius: float) -> QPainterPath:
        path = QPainterPath()
        path.addEllipse(c, radius, radius)
        return path

    if style == "record":
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#0c0c0c"))
        p.drawEllipse(c, r, r)
        groove = QPen(QColor(255, 255, 255, 16), max(1.0, r / 420))
        p.setPen(groove)
        p.setBrush(Qt.NoBrush)
        step = r / 64
        rad = r * 0.44
        while rad < r * 0.97:                                       # fine grooves
            p.drawEllipse(c, rad, rad)
            rad += step
        gap = QPen(QColor(0, 0, 0, 150), max(1.5, r / 150))
        p.setPen(gap)
        for f in (0.56, 0.70, 0.84):                                # the dark gaps between tracks
            p.drawEllipse(c, r * f, r * f)
        # two soft glints, opposite each other
        sheen = QConicalGradient(c, 25)
        for stop, alpha in ((0.0, 0), (0.05, 60), (0.10, 0), (0.50, 0), (0.55, 45), (0.60, 0), (1.0, 0)):
            sheen.setColorAt(stop, QColor(255, 255, 255, alpha))
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(sheen))
        p.drawEllipse(c, r * 0.985, r * 0.985)
        label = r * 0.40                                            # the cover is the label in the middle
        p.save()
        p.setClipPath(disc_clip(label))
        p.drawImage(QRectF(r - label, r - label, 2 * label, 2 * label),
                    cover.scaled(int(2 * label), int(2 * label), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation))
        p.restore()
        p.setPen(QPen(QColor(0, 0, 0, 120), max(1.0, r / 300)))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(c, label, label)
        p.setCompositionMode(QPainter.CompositionMode_Clear)        # the spindle hole
        p.setPen(Qt.NoPen)
        p.setBrush(Qt.black)
        p.drawEllipse(c, r * 0.04, r * 0.04)
    else:                                                           # a CD seen from its printed (design) side
        p.setClipPath(whole)
        p.drawImage(0, 0, cover)                                    # the artwork is printed over the whole disc
        gloss = QRadialGradient(QPointF(r * 0.7, r * 0.55), r * 1.3)  # a faint, even sheen of the lacquer
        gloss.setColorAt(0.0, QColor(255, 255, 255, 38))
        gloss.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(gloss))
        p.drawEllipse(c, r, r)
        hub = r * 0.31                                              # the middle is left unprinted: bare silver
        p.setBrush(QBrush(_silver(c)))
        p.drawEllipse(c, hub, hub)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(40, 44, 56, 120), max(1.0, r / 260)))  # where the print stops
        p.drawEllipse(c, hub, hub)
        p.setPen(QPen(QColor(255, 255, 255, 150), max(1.0, r / 330)))
        p.drawEllipse(c, hub * 0.55, hub * 0.55)                    # the step of the stacking ring
        p.setPen(QPen(QColor(0, 0, 0, 80), max(1.0, r / 300)))      # the edge of the disc
        p.drawEllipse(c, r * 0.985, r * 0.985)
        p.setClipping(False)
        p.setCompositionMode(QPainter.CompositionMode_Clear)        # the centre hole
        p.setPen(Qt.NoPen)
        p.setBrush(Qt.black)
        p.drawEllipse(c, r * 0.085, r * 0.085)
    p.end()
    return out


def jacket_disc(radius: float, decks: list[DeckInfo], art: ArtProvider,
                options: MixVideoOptions) -> tuple[QImage, float] | None:
    """The now-playing cover as a square image (side 2r) and r. In the picture it is a circle of
    radius r (by default centred on the bottom-left corner), spinning like the deck's platter."""
    deck = now_playing(decks) if options.show_artwork else None
    img = art(deck.art_path) if deck is not None else None
    if img is None or radius < 2:
        return None
    side = int(2 * radius)
    cover = img.scaled(side, side, Qt.IgnoreAspectRatio if img.width() == img.height() else Qt.KeepAspectRatioByExpanding,
                       Qt.SmoothTransformation)
    return style_disc(cover, options.disc_style), radius


def spin_angle(position_sec: float, tempo_factor: float) -> float:
    """The platter angle of the UI deck (ui/jog_wheel.py), unwrapped: 33.3 rpm x tempo."""
    return position_sec * RPM * tempo_factor / 60.0 * 360.0


FADE_SEC = 0.8                                       # the jacket changes by cross-fading over this long


@dataclass
class FrameLayers:
    """A live frame in two layers so the jacket can spin without redrawing the text: the
    foreground (transparent, drawn about once a second) and the jacket disc behind it."""
    fg: QImage
    ground: QColor
    disc: QImage | None = None
    radius: float = 0.0
    opaque: bool = True                              # tall / square pictures: the jacket sits under the list, kept quiet
    key: str | None = None                           # which cover the disc shows (its file)
    prev_disc: QImage | None = None                  # the cover being faded out ...
    fade_start: float = -1e9                         # ... starting at this recording time
    line: tuple | None = None                        # the SETLIST rule (x0, x1, y): drawn per frame, it follows the sound
    line_color: QColor | None = None
    line_amp: float = 0.0                            # how far the rule may swing (px)
    center: tuple | None = None                      # where the jacket circle is centred (px); None = bottom-left corner


def scaled_layers(layers: FrameLayers, width: int) -> FrameLayers:
    """The same layers at a smaller size (the settings preview animates at 24 fps on the GUI thread)."""
    k = width / layers.fg.width()
    fg = layers.fg.scaledToWidth(width, Qt.SmoothTransformation)
    side = int(2 * layers.radius * k)
    disc = layers.disc.scaled(side, side, Qt.IgnoreAspectRatio, Qt.SmoothTransformation) if layers.disc else None
    prev = layers.prev_disc.scaled(side, side, Qt.IgnoreAspectRatio, Qt.SmoothTransformation) if layers.prev_disc else None
    line = (layers.line[0] * k, layers.line[1] * k, layers.line[2] * k) if layers.line else None
    return FrameLayers(fg, layers.ground, disc, layers.radius * k, layers.opaque, layers.key, prev, layers.fade_start,
                       line, layers.line_color, layers.line_amp * k,
                       (layers.center[0] * k, layers.center[1] * k) if layers.center else None)


def fade_alpha(layers: FrameLayers, t: float | None) -> float:
    if t is None:
        return 1.0
    return max(0.0, min(1.0, (t - layers.fade_start) / FADE_SEC))


def _draw_disc(p: QPainter, img: QImage, r: float, cx: float, cy: float, angle: float, opacity: float):
    p.setOpacity(opacity)
    p.save()
    p.translate(cx, cy)
    p.rotate(angle % 360.0)
    p.drawImage(-r, -r, img)
    p.restore()


def compose_frame(layers: FrameLayers, angle: float = 0.0, t: float | None = None, wave=None) -> QImage:
    """Ground, the jacket rotated by `angle` degrees (cross-fading from the previous cover at
    recording time `t`), then the foreground on top."""
    w, h = layers.fg.width(), layers.fg.height()
    img = QImage(w, h, QImage.Format_RGB32)
    img.fill(layers.ground)
    p = QPainter(img)
    p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
    a = fade_alpha(layers, t)
    base = 1.0 if layers.opaque else 0.4
    if layers.disc is not None or (layers.prev_disc is not None and a < 1.0):
        r = layers.radius
        cx, cy = layers.center if layers.center else (0.0, float(h))
        clip = QPainterPath()
        clip.addEllipse(QRectF(cx - r, cy - r, 2 * r, 2 * r))
        p.setClipPath(clip)
        if layers.prev_disc is not None and a < 1.0:
            _draw_disc(p, layers.prev_disc, r, cx, cy, angle, base if layers.disc is not None else base * (1.0 - a))
        if layers.disc is not None:
            _draw_disc(p, layers.disc, r, cx, cy, angle, base * a)
        p.setClipping(False)
        p.setOpacity(1.0)
    p.drawImage(0, 0, layers.fg)
    if layers.line is not None:
        _draw_rule(p, layers, wave)
    p.end()
    return img


WAVE_POINTS = 160


def waveform_points(samples, n: int = WAVE_POINTS):
    """The latest bit of the master signal as `n` points in -1..1 for the swinging rule: bucket
    means (a gentle low-pass), boosted and soft-clipped so quiet music still moves it. Silence
    (or no signal) gives a straight line."""
    import numpy as np

    if samples is None or len(samples) < n:
        return None
    x = np.asarray(samples, dtype=np.float32)[: len(samples) // n * n].reshape(n, -1).mean(axis=1)
    return np.tanh(x * 3.0)


def _draw_rule(p: QPainter, layers: FrameLayers, wave):
    """The rule under SETLIST: straight at rest, swinging with the sound (ends stay put)."""
    import numpy as np

    x0, x1, y = layers.line
    pen = QPen(layers.line_color or QColor("#888888"), max(1.0, 2.0 * layers.fg.width() / 1920))
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setOpacity(1.0)
    if wave is None or len(wave) < 2:
        p.drawLine(QPointF(x0, y), QPointF(x1, y))
        return
    n = len(wave)
    u = np.linspace(0.0, 1.0, n)
    taper = np.sin(np.pi * u)                         # pinned at both ends, free in the middle
    ys = y - np.asarray(wave) * taper * layers.line_amp
    path = QPainterPath(QPointF(x0, ys[0]))
    for i in range(1, n):
        path.lineTo(x0 + (x1 - x0) * u[i], ys[i])
    p.setBrush(Qt.NoBrush)
    p.drawPath(path)


# ---- decks ---------------------------------------------------------------------------------
def _draw_decks(p: QPainter, rect: QRectF, decks: list[DeckInfo], options: MixVideoOptions, pal: dict,
                art: ArtProvider):
    shown = [d for d in decks if d.loaded and d.title and not d.hidden]     # cued with the fader down: not on air, not shown
    if not shown:
        _line(p, rect, "—", 64, 700, pal["soft"], Qt.AlignHCenter)
        return
    n = len(shown)
    gap = 20
    h = min(250.0, (rect.height() - gap * (n - 1)) / n)
    y = rect.top()
    for d in shown:
        _draw_deck(p, QRectF(rect.left(), y, rect.width(), h), d, options, pal, art)
        y += h + gap


def _draw_deck(p: QPainter, box: QRectF, d: DeckInfo, options: MixVideoOptions, pal: dict, art: ArtProvider):
    p.setPen(Qt.NoPen)
    card = QColor(pal["card"])
    card.setAlpha(228)                                       # the now-playing jacket shows faintly through
    p.setBrush(card)
    p.drawRoundedRect(box, 22, 22)
    accent = _accent(pal, d.deck_id)
    pad = box.height() * 0.12
    side = box.height() - 2 * pad
    cover = QRectF(box.left() + pad, box.top() + pad, side, side)
    _draw_cover(p, cover, d.art_path, art, pal, options)
    chip = side * 0.34                                       # deck letter, on the cover's corner
    chip_rect = QRectF(cover.left() - chip * 0.12, cover.top() - chip * 0.12, chip, chip)
    p.setPen(Qt.NoPen)
    p.setBrush(accent if d.playing else QColor(pal["raised"]))
    p.drawRoundedRect(chip_rect, chip * 0.25, chip * 0.25)
    _line(p, chip_rect, d.letter, int(chip * 0.58), 800,
          pal["on"] if d.playing else pal["soft"], Qt.AlignHCenter)

    left = cover.right() + pad
    inner = QRectF(left, box.top() + pad, box.right() - left - pad, side)
    artist, meta = _info_line(d.artist, d.bpm, d.key, options)
    title_h = inner.height() * (0.56 if (artist or meta) else 1.0)
    title_px = int(min(64, max(30, box.height() * 0.30)))
    _fit(p, QRectF(inner.left(), inner.top(), inner.width(), title_h), d.title, title_px, 800, pal["text"])
    y = inner.top() + title_h
    sub_px = int(title_px * 0.55)
    if artist:
        h_artist = inner.height() * (0.22 if meta else 0.44)
        _fit(p, QRectF(inner.left(), y, inner.width(), h_artist), artist, sub_px, 600, pal["mute"])
        y += h_artist
    if meta:
        _fit(p, QRectF(inner.left(), y, inner.width(), inner.bottom() - y), meta, sub_px, 700,
             accent.name() if d.playing else pal["soft"])


# ---- setlist -------------------------------------------------------------------------------
def _row_text(i: int, e: SetlistEntry, options: MixVideoOptions) -> tuple[str, str, str]:
    artist = f" — {e.artist}" if options.show_artist and e.artist else ""
    meta = ""
    if options.show_bpm_key:
        meta = "  ".join(x for x in ((f"{e.bpm:.0f}" if e.bpm else ""), e.key) if x)
    return f"{i:02d}", f"{e.title}{artist}", meta


def _draw_setlist(p: QPainter, rect: QRectF, entries: list[SetlistEntry], options: MixVideoOptions, pal: dict,
                  art: ArtProvider, *, finished: bool, live_line: list | None = None):
    """Heading + numbered rows. Live: the newest rows stay in view when the list outgrows the
    panel. Finished: every row, in as many columns as it takes."""
    head_h = 56.0
    _line(p, QRectF(rect.left(), rect.top(), rect.width(), head_h), tr("SETLIST"), 26, 800, pal["soft"])
    n = len(entries)
    if live_line is not None:                        # the live picture draws this rule itself, every frame (it moves)
        live_line.append((rect.left(), rect.right(), rect.top() + head_h))
    else:
        p.setPen(QPen(QColor(pal["rule"]), 2))
        p.drawLine(int(rect.left()), int(rect.top() + head_h), int(rect.right()), int(rect.top() + head_h))
    body = QRectF(rect.left(), rect.top() + head_h + 12, rect.width(), rect.height() - head_h - 12)
    if not entries:
        return
    row_max = 78.0
    fit = max(1, int(body.height() // ROW_MIN))
    if finished:
        cols = min(max(1, -(-n // fit)), 3)
        per_col = -(-n // cols)
        row_h = max(float(ROW_MIN), min(row_max, body.height() / per_col))
        visible = entries[:per_col * cols]
    else:
        cols, per_col = 1, fit
        row_h = max(float(ROW_MIN), min(row_max, body.height() / min(n, fit)))
        visible = entries[-per_col:]
    first_no = n - len(visible) + 1 if not finished else 1
    col_w = (body.width() - GAP * (cols - 1)) / cols
    px = int(max(18, min(34, row_h * 0.46)))
    thumb = row_h - 8 if options.show_artwork else 0.0
    for idx, e in enumerate(visible):
        col, row = divmod(idx, per_col)
        x = body.left() + col * (col_w + GAP)
        y = body.top() + row * row_h
        num, main, meta = _row_text(first_no + idx, e, options)
        newest = (not finished) and idx == len(visible) - 1
        num_w = _width("00", int(px * 0.8), 700) + 14
        meta_w = _width(meta, int(px * 0.8), 700) + 12 if meta else 0
        _line(p, QRectF(x, y, num_w, row_h), num, int(px * 0.8), 700, pal["soft"])
        tx = x + num_w
        if thumb:
            _draw_cover(p, QRectF(tx, y + 4, thumb, thumb), e.art_path, art, pal, options)
            tx += thumb + 14
        _fit(p, QRectF(tx, y, x + col_w - meta_w - tx, row_h), main, px, 700 if newest else 600,
             pal["text"] if (newest or finished) else pal["mute"])
        if meta:
            _line(p, QRectF(x + col_w - meta_w, y, meta_w, row_h), meta, int(px * 0.8), 700, pal["soft"], Qt.AlignRight)
    if not finished and n > len(visible):
        p.setPen(QColor(pal["soft"]))
        p.setFont(theme.font(18, 600))
        p.drawText(QRectF(rect.right() - 300, rect.top(), 300, head_h), _flags(Qt.AlignRight, wrap=False),
                   tr("+{n} earlier", n=n - len(visible)))


# ---- frames --------------------------------------------------------------------------------
def _canvas(options: MixVideoOptions, pal: dict, transparent: bool = False) -> tuple[QImage, QPainter]:
    w, h = options.size()
    if transparent:                              # the foreground layer: composed over the spinning jacket
        img = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
        img.fill(Qt.transparent)
    else:
        img = QImage(w, h, QImage.Format_RGB32)  # BGRA in memory: what encoder.video_command expects
        img.fill(QColor(pal["ground"]))
    p = QPainter(img)
    p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing | QPainter.SmoothPixmapTransform)
    return img, p


def _header(p: QPainter, width: int, session: MixVideoSession, pal: dict, show_elapsed: bool,
            show_logo: bool = True) -> float:
    head_h = 110.0
    x = float(MARGIN)
    logo = moum_logo() if show_logo else None
    if logo is not None:                                       # the moum deck logo, unless switched off
        size = 84.0
        _draw_image(p, QRectF(x, MARGIN + (head_h - size) / 2, size, size), logo, size * 0.22)
        x += size + 24
    elapsed_w = 320.0 if show_elapsed else 0.0
    _fit(p, QRectF(x, MARGIN, width - MARGIN - elapsed_w - x, head_h), session.title or "moum deck", 72, 800,
         pal["text"], min_px=28)
    if show_elapsed:
        _line(p, QRectF(width - MARGIN - elapsed_w, MARGIN, elapsed_w, head_h), format_elapsed(session.elapsed),
              64, 700, pal["mute"], Qt.AlignRight)
    return MARGIN + head_h


def _default_pixels(options: MixVideoOptions) -> dict:
    """Where every part sits when the user has not moved it (pixels), plus the full-width `body`."""
    w, h = options.size()
    head_h, elapsed_w = 110.0, 320.0
    top = MARGIN + head_h
    body = QRectF(MARGIN, top + 20, w - 2 * MARGIN, h - top - 20 - MARGIN)
    if w > h:                                          # landscape: decks left, list right
        deck_w = body.width() * 0.56
        decks = QRectF(body.left(), body.top(), deck_w, body.height())
        setlist = QRectF(body.left() + deck_w + GAP * 2, body.top(), body.width() - deck_w - GAP * 2, body.height())
    else:                                              # portrait / square: decks above, list below
        deck_h = body.height() * 0.46
        decks = QRectF(body.left(), body.top(), body.width(), deck_h)
        setlist = QRectF(body.left(), body.top() + deck_h + GAP, body.width(), body.height() - deck_h - GAP)
    title_w = w - 2 * MARGIN - (elapsed_w if options.show_elapsed else 0.0)
    return {
        "title": QRectF(MARGIN, MARGIN, title_w, head_h),
        "elapsed": QRectF(w - MARGIN - elapsed_w, MARGIN, elapsed_w, head_h),
        "decks": decks, "setlist": setlist, "body": body,
        "jacket": (0.0, float(h), min(0.38 * w, 0.68 * h)),            # centre x, centre y, radius
    }


def default_layout(options: MixVideoOptions) -> dict:
    """The default places as fractions of the picture (what options.layout overrides)."""
    w, h = options.size()
    px = _default_pixels(options)
    out = {part: [px[part].x() / w, px[part].y() / h, px[part].width() / w, px[part].height() / h]
           for part in ("title", "elapsed", "decks", "setlist")}
    cx, cy, r = px["jacket"]
    out["jacket"] = [cx / w, cy / h, r / w]
    return out


def effective_layout(options: MixVideoOptions) -> dict:
    """Default places with the user's moved / resized parts laid over them (fractions)."""
    out = default_layout(options)
    out.update(options.layout.get(options.fmt, {}))
    return out


def hit_part(layout: dict, fx: float, fy: float, aspect: float) -> tuple[str, str] | None:
    """Which part is under a point of the picture (fractions) and whether it would move or resize.
    `aspect` = picture width / height, so the corner handles are square on screen. Front to back."""
    handle = 0.03
    for part in ("title", "elapsed", "setlist", "decks"):
        x, y, rw, rh = layout[part]
        if abs(fx - (x + rw)) <= handle and abs(fy - (y + rh)) <= handle * aspect:
            return part, "resize"
        if x <= fx <= x + rw and y <= fy <= y + rh:
            return part, "move"
    cx, cy, r = layout["jacket"]
    if abs(fx - (cx + r)) <= handle and abs(fy - cy) <= handle * aspect:
        return "jacket", "resize"
    if ((fx - cx) ** 2 + ((fy - cy) / aspect) ** 2) ** 0.5 <= r:
        return "jacket", "move"
    return None


def _draw_title(p: QPainter, rect: QRectF, session: MixVideoSession, pal: dict, show_logo: bool):
    """The moum deck logo (unless switched off) and the title, in `rect`."""
    x = rect.left()
    logo = moum_logo() if show_logo else None
    if logo is not None:
        size = min(rect.height() * 0.76, rect.width() * 0.4)
        _draw_image(p, QRectF(x, rect.top() + (rect.height() - size) / 2, size, size), logo, size * 0.22)
        x += size + size * 0.29
    _fit(p, QRectF(x, rect.top(), max(1.0, rect.right() - x), rect.height()), session.title or "moum deck", 72, 800,
         pal["text"], min_px=14)


def _draw_elapsed(p: QPainter, rect: QRectF, session: MixVideoSession, pal: dict):
    _line(p, rect, format_elapsed(session.elapsed), int(max(10, min(64, rect.height() * 0.6))), 700, pal["mute"],
          Qt.AlignRight)


def render_layers(session: MixVideoSession, options: MixVideoOptions, art: ArtProvider | None = None,
                  hires: ArtProvider | None = None) -> FrameLayers:
    """The live picture, split into the foreground and the jacket (see compose_frame). `hires`
    supplies the full-size cover for the big disc (default: the file's own picture). Every part
    sits where options.layout puts it, else in its default place."""
    hires = hires or (art if art is not None else hires_art)
    art = art or default_art
    pal = palette_for(options.theme, options.colors)
    img, p = _canvas(options, pal, transparent=True)
    w, h = img.width(), img.height()
    lines: list = []
    lay = effective_layout(options)
    moved = options.layout.get(options.fmt, {})

    def rect(part: str) -> QRectF:
        x, y, rw, rh = lay[part]
        return QRectF(x * w, y * h, rw * w, rh * h)

    _draw_title(p, rect("title"), session, pal, options.show_logo)
    if options.show_elapsed:
        _draw_elapsed(p, rect("elapsed"), session, pal)
    with_list = options.show_setlist and bool(session.entries)
    if options.show_decks:
        # with nothing in the list (and the decks not moved) they use the whole body, as they always did
        decks_rect = rect("decks") if (with_list or "decks" in moved) else _default_pixels(options)["body"]
        _draw_decks(p, decks_rect, session.decks, options, pal, art)
    if with_list:
        tall_without_decks = not options.show_decks and w <= h and "setlist" not in moved
        _draw_setlist(p, _default_pixels(options)["body"] if tall_without_decks else rect("setlist"),
                      session.entries, options, pal, art, finished=False, live_line=lines)
    p.end()
    cx, cy, rad = lay["jacket"]
    jacket = jacket_disc(rad * w, session.decks, hires, options)
    playing = now_playing(session.decks) if jacket else None
    return FrameLayers(img, QColor(pal["ground"]), jacket[0] if jacket else None, jacket[1] if jacket else 0.0,
                       opaque=w > h, key=playing.art_path if playing is not None else None,
                       line=lines[0] if lines else None, line_color=QColor(pal["rule"]),
                       line_amp=max(8.0, 16.0 * w / 1920), center=(cx * w, cy * h))


def render_frame(session: MixVideoSession, options: MixVideoOptions, art: ArtProvider | None = None,
                 angle: float = 0.0) -> QImage:
    """The live picture, the jacket turned by `angle` degrees."""
    return compose_frame(render_layers(session, options, art), angle)


def render_end_card(session: MixVideoSession, options: MixVideoOptions, art: ArtProvider | None = None) -> QImage:
    """The closing setlist: the whole list, nothing else."""
    art = art or default_art
    pal = palette_for(options.theme, options.colors)
    img, p = _canvas(options, pal)
    w, h = img.width(), img.height()
    top = _header(p, w, session, pal, False, options.show_logo)
    body = QRectF(MARGIN, top + 20, w - 2 * MARGIN, h - top - 20 - MARGIN)
    _draw_setlist(p, body, session.entries, options, pal, art, finished=True)
    p.end()
    return img


def render_custom_logo_card(options: MixVideoOptions, logo: QImage) -> QImage:
    """The user's own logo, centred on the plain background."""
    pal = palette_for(options.theme, options.colors)
    img, p = _canvas(options, pal)
    w, h = img.width(), img.height()
    box = QRectF(w * 0.2, h * 0.2, w * 0.6, h * 0.6)
    scaled = logo.scaled(int(box.width()), int(box.height()), Qt.KeepAspectRatio, Qt.SmoothTransformation)
    p.drawImage(box.center().x() - scaled.width() / 2, box.center().y() - scaled.height() / 2, scaled)
    p.end()
    return img


def render_moum_card(options: MixVideoOptions) -> QImage:
    """The last screen: a small moum deck logo and name, centred (about a tenth of the width)."""
    pal = palette_for(options.theme, options.colors)
    img, p = _canvas(options, pal)
    w, h = img.width(), img.height()
    unit = min(w, h)
    size = unit * 0.18
    gap = unit * 0.012
    text_px = max(12, int(unit * 0.02))
    text_h = text_px * 1.4
    top = (h - (size + gap + text_h)) / 2                    # logo and name together sit on the centre
    logo = moum_logo()
    if logo is not None:
        _draw_image(p, QRectF(w / 2 - size / 2, top, size, size), logo, size * 0.22)
    _line(p, QRectF(0, top + size + gap, w, text_h), "moum deck", text_px, 800, pal["text"], Qt.AlignHCenter)
    p.end()
    return img


def frame_bytes(img: QImage) -> bytes:
    """Raw BGRA, tightly packed - what the ffmpeg pipe expects."""
    img = img.convertToFormat(QImage.Format_RGB32)
    return bytes(img.constBits())[: img.width() * img.height() * 4]
