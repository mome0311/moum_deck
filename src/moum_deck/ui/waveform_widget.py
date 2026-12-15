"""Overview + zoom waveforms, v5: 3-band layered colouring (Traktor / rekordbox style).
Each band is drawn as its own symmetric layer from its own amplitude, back to front:
mid (amber, widest "body": vocals/snares/synths), low (deep blue, kick/bass in front of
the body) and high (cream, hi-hats/air, thinnest, on top). The three colours were picked
for contrast on the warm beige tile (theme.WAVE_*); the played part is dimmed to alpha 0.3.
`low_tint=False` falls back to the old single ink envelope. Drawn on a transparent
background over the tile.

Rendering is done with numpy into QImages and cached, so each UI tick is a blit plus a
handful of overlay lines - per-column QPainter loops were the cause of the earlier
"choppy waveform / heavy playback" reports (see L-15):
- overview: the whole track at widget width, rendered once per track/size/colour.
- zoom: the track pre-rendered at the zoom scale in fixed-width chunks (LRU cached),
  scrolled under a fixed centre playhead.
v6 (detail): the zoom lanes draw each band as a translucent PEAK outline with a solid
RMS "body" inside it (Traktor/rekordbox look), from a fine (32-sample, ~0.7 ms) waveform
computed on load from the decoded samples (analysis.compute_waveform_detail; the stored
128-sample peaks are the fallback), sub-pixel interpolated at close zoom, with
anti-aliased edges, and chunks are rendered at *physical* pixels (devicePixelRatio) so
HiDPI screens are not upscaled from half resolution.
v7 (display data): on load the deck draws analysis.compute_display_waveform instead of the
stored peaks - the three bands on one shared scale (a quiet pad no longer fills the lane
like the kick does), each band's peak held over about half a cycle of its lowest frequency
(bass notes are envelopes, not single waves), and only a 3 px smoothing (hits keep their edge).
The "played" dimming is an overlay of the tile colour at 70% (identical to alpha 0.3
over the tile), so no second image is needed.

Performance (4 decks = 4 lanes + 4 overviews repainted at 60 fps):
- chunks are built on worker threads (numpy releases the GIL, QImage is safe to build off
  the GUI thread) and handed back through a queued signal; the GUI thread only blits. A
  chunk that is not ready yet is covered by the previous zoom/size scaled to fit, so a zoom
  change or window resize never stalls a frame, and the chunks just ahead of / behind the
  playhead are prefetched.
- the lane/overview only repaint when the playhead moved by a whole *physical* pixel (a
  zoomed-out lane or a paused deck costs nothing); everything in the lane is positioned on
  that same pixel grid, so skipping the repaint is exact.
- the widgets are opaque (they paint their own tile-coloured background), so Qt does not
  repaint every ancestor's background under them on each frame.
"""
from __future__ import annotations

import queue
import threading
import weakref
from collections import OrderedDict

import numpy as np
from PySide6.QtCore import QObject, QPointF, QRectF, Qt, Signal, Slot
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QSizePolicy, QWidget

from . import theme

ZOOM_SECONDS = 14.0     # visible window when the track has no beat grid: pps = max(60, W / 14)
# With a beat grid the zoom is beat-based, like Traktor: a beat is always the same
# width on screen, whatever the track's BPM or tempo, so the grids of two decks line
# up visually. ZOOM_BEATS beats fill the lane.
ZOOM_BEATS = 16
MIN_ZOOM_BEATS = 1
MAX_ZOOM_BEATS = 128
CHUNK_PX = 1024
MAX_CHUNKS = 28         # visible + prefetched + the previous zoom's chunks (the stand-in while new ones render)
PREFETCH_CHUNKS = 1     # chunks rendered ahead of / behind the visible range
RENDER_THREADS = 1


def _column_envelopes(peaks: np.ndarray, bucket_seconds: float, x0: int, x1: int, pps: float):
    """Per-pixel-column (low, mid, high) in 0..1 for columns [x0, x1) at `pps` px/sec."""
    n = len(peaks)
    xs = np.arange(x0, x1 + 1, dtype=np.float64)
    idx = np.floor(xs / pps / bucket_seconds).astype(np.int64)
    valid = (idx[:-1] >= 0) & (idx[:-1] < n)
    out = np.zeros((3, x1 - x0), dtype=np.float32)
    if not valid.any():
        return out
    clipped = np.clip(idx, 0, n - 1)
    starts = clipped[:-1]
    # reduceat over each column's bucket range (repeated start index -> that element);
    # truncating makes the last column stop at its own end instead of the track's end
    limit = int(max(clipped[-1], starts[-1])) + 1
    # columns spanning many buckets (the overview): pure max saturates every band to ~1 and
    # the colours blur into one block, so blend toward the mean as the span grows
    counts = np.maximum(np.diff(clipped), 1).astype(np.float32)
    mix = np.clip((counts - 4.0) / 60.0, 0.0, 0.75)
    for k in range(3):
        col = peaks[:limit, k + 1]
        r = np.maximum.reduceat(col, starts).astype(np.float32)
        if mix.any():
            sums = np.add.reduceat(col.astype(np.float32), starts)
            r = r * (1.0 - mix) + (sums / counts) * mix
        out[k, valid] = r[valid] / 255.0
    return out


def _reduce_columns(cols: np.ndarray, bucket_seconds: float, x0: int, x1: int, pps: float):
    """cols: (n, k) uint8 -> (peak, mean) each (k, x1-x0) float32 in 0..1 for the pixel
    columns [x0, x1) at `pps` px/sec. Several buckets per pixel: max / mean over them.
    Sub-bucket zoom (a bucket spans more than a pixel): linear interpolation instead of
    repeating blocks."""
    n, k = cols.shape
    w = x1 - x0
    out_max = np.zeros((k, w), dtype=np.float32)
    if n == 0 or w <= 0:
        return out_max, out_max.copy()
    if bucket_seconds * pps <= 1.0:
        xs = np.arange(x0, x1, dtype=np.float64)
        idx = np.floor(xs / pps / bucket_seconds).astype(np.int64)
        edge = np.floor((xs + 1.0) / pps / bucket_seconds).astype(np.int64)
        valid = (idx >= 0) & (idx < n)
        if not valid.any():
            return out_max, out_max.copy()
        starts = np.clip(idx, 0, n - 1)
        counts = np.maximum(edge - idx, 1).astype(np.float32)
        limit = int(min(n, max(int(starts[-1]), int(np.clip(edge[-1], 0, n))) + 1))
        out_mean = np.zeros_like(out_max)
        for c in range(k):
            col = cols[:limit, c]
            r = np.maximum.reduceat(col, starts).astype(np.float32)
            sums = np.add.reduceat(col.astype(np.float32), starts)
            out_max[c, valid] = r[valid] / 255.0
            out_mean[c, valid] = (sums / counts)[valid] / 255.0
        return out_max, out_mean
    pos = (np.arange(x0, x1, dtype=np.float64) + 0.5) / pps / bucket_seconds - 0.5
    src = np.arange(n, dtype=np.float64)
    for c in range(k):
        out_max[c] = np.interp(pos, src, cols[:, c].astype(np.float32), left=0.0, right=0.0) / 255.0
    return out_max, out_max.copy()


def _zoom_bands(peaks: np.ndarray, bucket_seconds: float, detail, detail_seconds: float,
                x0: int, x1: int, pps: float):
    """Per-column (peak (3,w), body (3,w)) for the zoom lanes. Uses the fine detail array
    (peak + RMS columns) when there is one; otherwise the stored coarse peaks, with the
    column mean of the buckets as the body."""
    if detail is not None and len(detail):
        pk, _ = _reduce_columns(detail[:, 0:3], detail_seconds, x0, x1, pps)
        _, body = _reduce_columns(detail[:, 3:6], detail_seconds, x0, x1, pps)
        return pk, np.minimum(body, pk)
    pk, mean = _reduce_columns(peaks[:, 1:4], bucket_seconds, x0, x1, pps)
    body = np.minimum(mean, pk) if bucket_seconds * pps <= 1.0 else pk * 0.55
    return pk, body


# Look: each band is a smooth, sculpted shape (light horizontal smoothing + a mild gamma so
# quiet passages still read), a solid RMS body inside a faint peak outline, and a subtle
# sheen - the colour lightens from the centre line towards the edge. Back to front:
# low (widest), mid, high (thin core).
_OUTLINE_ALPHA = 0.35
_GAMMA = 1.0      # the display data already carries the lift (x ** 0.8); a second one flattened the hits
_LAYERS = ((0, 1.0, 1.0), (1, 0.78, 1.0), (2, 0.42, 0.9))   # (band, extent scale, opacity)
_SMOOTH = np.array([1, 2, 1], dtype=np.float32) / 4.0   # 3 px: anti-aliasing only, hits keep their edge


def _smooth(x: np.ndarray) -> np.ndarray:
    """Light horizontal smoothing of (k, w) envelopes (edge-padded, so chunk seams match)."""
    if x.shape[1] < 3:
        return x
    p = np.pad(x, ((0, 0), (1, 1)), mode="edge")
    k = _SMOOTH
    return p[:, :-2] * k[0] + p[:, 1:-1] * k[1] + p[:, 2:] * k[2]


def _render_body(peak: np.ndarray, body: np.ndarray, height: int, three_band: bool = True) -> QImage:
    """Peak outline (faint) + RMS body (solid) per band, anti-aliased vertically, with a
    centre-to-edge sheen. peak/body: (3, w) low/mid/high in 0..1. Only the top half is
    computed and mirrored."""
    w = peak.shape[1]
    h = max(2, height)
    hh = (h + 1) // 2
    reach = h / 2.0 - 1
    dist = np.abs(h / 2.0 - np.arange(hh, dtype=np.float32) - 0.5)[:, None]   # (hh, 1)
    sheen = np.clip(dist / max(reach, 1.0), 0.0, 1.0)                          # 0 centre .. 1 edge
    rgb = np.zeros((hh, w, 3), dtype=np.float32)       # premultiplied, 0..255 (B, G, R)
    alpha = np.zeros((hh, w), dtype=np.float32)        # 0..1
    pk = _smooth(peak)
    bd = _smooth(np.minimum(body, peak))
    if _GAMMA != 1.0:
        pk **= _GAMMA
        bd **= _GAMMA
    if three_band:
        layers = [(pk[b], bd[b], scale, _BGRA_BANDS[b], opacity) for b, scale, opacity in _LAYERS]
    else:
        env = np.maximum(pk[1], np.maximum(pk[2] * 0.9, pk[0]))
        benv = np.maximum(bd[1], np.maximum(bd[2] * 0.9, bd[0]))
        layers = [(env, benv, 1.0, _BGRA_INK, 1.0)]
    tmp = np.empty((hh, w), dtype=np.float32)
    for pk_b, bd_b, scale, col, layer_opacity in layers:
        base = np.array(col[:3], dtype=np.float32)
        light = base + (255.0 - base) * theme.WAVE_SHEEN
        rows = base[None, :] * (1.0 - sheen) + light[None, :] * sheen          # (hh, 3)
        for ext, opacity in ((pk_b, _OUTLINE_ALPHA * layer_opacity), (bd_b, layer_opacity)):
            np.subtract(ext[None, :] * (scale * reach) + 0.5, dist, out=tmp)
            np.clip(tmp, 0.0, 1.0, out=tmp)
            tmp *= (ext > 0.002)[None, :]      # silence stays transparent (odd height centre row)
            if opacity != 1.0:
                tmp *= opacity
            keep = 1.0 - tmp
            rgb *= keep[:, :, None]
            alpha *= keep
            alpha += tmp
            rgb += tmp[:, :, None] * rows[:, None, :]
    if h % 2:   # odd height: the centre row is the last computed row, mirror the rest
        full_rgb = np.concatenate([rgb, rgb[-2::-1]], axis=0)
        full_a = np.concatenate([alpha, alpha[-2::-1]], axis=0)
    else:
        full_rgb = np.concatenate([rgb, rgb[::-1]], axis=0)
        full_a = np.concatenate([alpha, alpha[::-1]], axis=0)
    img = np.empty((h, w, 4), dtype=np.uint8)
    img[:, :, :3] = np.rint(np.minimum(full_rgb, 255.0))
    img[:, :, 3] = np.rint(full_a * 255.0)
    qimg = QImage(img.data, w, h, w * 4, QImage.Format_ARGB32_Premultiplied)
    return qimg.copy()


def _render(bands: np.ndarray, height: int, three_band: bool = True) -> QImage:
    """bands: (3, w) low/mid/high in 0..1 -> BGRA premultiplied image, layers back to front."""
    w = bands.shape[1]
    h = max(2, height)
    mid = h / 2.0
    dist = np.abs(np.arange(h, dtype=np.float32) + 0.5 - mid)[:, None]  # (h,1)
    img = np.zeros((h, w, 4), dtype=np.uint8)  # BGRA premultiplied (Format_ARGB32_Premultiplied)
    reach = mid - 1
    if three_band:
        low, mid_b, high = bands
        # layers: (amplitude, colour); amplitudes are tuned so the three stay distinguishable
        for amp, col in ((low, _BGRA_LOW), (mid_b * 0.78, _BGRA_MID), (high * 0.42, _BGRA_HIGH)):
            img[dist < np.maximum(amp[None, :] * reach, 0.5)] = col
    else:
        env = np.maximum(bands[1], np.maximum(bands[2] * 0.9, bands[0]))
        img[dist < np.maximum(env[None, :] * reach, 0.5)] = _BGRA_INK
    qimg = QImage(img.data, w, h, w * 4, QImage.Format_ARGB32_Premultiplied)
    return qimg.copy()  # detach from the numpy buffer


def _bgra(color: str) -> tuple[int, int, int, int]:
    c = QColor(color)
    return (c.blue(), c.green(), c.red(), 255)


def refresh_palette():
    """(Re)read the waveform colours from the active theme. The render functions look the
    module globals up at call time; chunks already built keep the old colours until the
    widgets drop them (WaveformWidget.theme_changed)."""
    global _BGRA_LOW, _BGRA_MID, _BGRA_HIGH, _BGRA_INK, _BGRA_BANDS
    _BGRA_LOW = _bgra(theme.WAVE_LOW)
    _BGRA_MID = _bgra(theme.WAVE_MID)
    _BGRA_HIGH = _bgra(theme.WAVE_HIGH)
    _BGRA_INK = _bgra(theme.INK)
    _BGRA_BANDS = (_BGRA_LOW, _BGRA_MID, _BGRA_HIGH)


refresh_palette()


def build_chunk_image(peaks, bucket_seconds, detail, detail_seconds, index: int, pps: float, h: int,
                      three_band: bool = True) -> QImage:
    """One CHUNK_PX-wide slice of the zoom waveform (physical px; `pps` and `h` already
    multiplied by the device pixel ratio). Pure function of its arguments: safe to call from
    any thread."""
    x0 = index * CHUNK_PX
    peak, body = _zoom_bands(peaks, bucket_seconds, detail, detail_seconds, x0, x0 + CHUNK_PX, pps)
    return _render_body(peak, body, h, three_band)


def compose_opaque(img: QImage, background: str) -> QImage:
    """Flatten a (premultiplied, translucent) chunk onto the lane background: an opaque
    image blits without per-pixel blending and lets the lane skip its own background fill.
    Pure function of its arguments: safe to call from any thread."""
    out = QImage(img.size(), QImage.Format_RGB32)
    out.fill(QColor(background))
    q = QPainter(out)
    q.drawImage(0, 0, img)
    q.end()
    return out


def build_chunk_opaque(peaks, bucket_seconds, detail, detail_seconds, index: int, pps: float, h: int,
                       three_band: bool = True, background: str = theme.TILE) -> QImage:
    """`build_chunk_image` flattened onto `background` - what the zoom lanes cache and blit."""
    return compose_opaque(build_chunk_image(peaks, bucket_seconds, detail, detail_seconds, index, pps, h,
                                            three_band), background)


class _Ticket:
    """What a lane currently wants, readable from the worker threads without touching the
    widget itself (a worker must never hold the last reference to a QWidget)."""
    __slots__ = ("gen", "sig", "centre")

    def __init__(self):
        self.gen = 0          # bumped when the data changes: older jobs / results are dropped
        self.sig = None       # (pps, h, dpr, low_tint) the lane is drawn at
        self.centre = 0       # chunk index under the playhead

    def wants(self, job: "_ChunkJob") -> bool:
        return job.gen == self.gen and job.key[1:] == self.sig and abs(job.key[0] - self.centre) <= 12


class _ChunkJob:
    __slots__ = ("owner", "ticket", "key", "gen", "args")

    def __init__(self, owner, ticket, key, gen, args):
        self.owner, self.ticket, self.key, self.gen, self.args = owner, ticket, key, gen, args


class _ChunkRenderer(QObject):
    """Worker threads that build waveform chunk images; results come back to the GUI thread
    through a queued signal. Jobs are served nearest-to-the-playhead first; a job whose
    widget has moved on (new track / zoom / far away) is dropped when it is dequeued."""
    finished = Signal(object, object)   # (job, QImage | None)

    def __init__(self, threads: int | None = None):
        super().__init__()
        threads = RENDER_THREADS if threads is None else threads
        self._q: queue.PriorityQueue = queue.PriorityQueue()
        self._seq = 0
        self._lock = threading.Lock()
        # a bound slot of this GUI-thread QObject, explicitly queued: the delivery (cache
        # insert + update()) always runs on the GUI thread, never on a worker
        self.finished.connect(self._deliver, Qt.QueuedConnection)
        for i in range(threads):
            threading.Thread(target=self._run, name=f"wave-chunk-{i}", daemon=True).start()

    def submit(self, job: _ChunkJob, priority: float):
        with self._lock:
            self._seq += 1
            seq = self._seq
        self._q.put((priority, seq, job))

    def _run(self):
        while True:
            _prio, _seq, job = self._q.get()
            img = None
            try:
                if job.ticket.wants(job):
                    img = build_chunk_opaque(*job.args)
            except Exception:  # noqa: BLE001 - a failed chunk is retried on the next paint
                img = None
            self.finished.emit(job, img)

    @Slot(object, object)
    def _deliver(self, job: _ChunkJob, img):
        widget = job.owner()
        if widget is not None:
            widget._chunk_arrived(job, img)


_renderer: _ChunkRenderer | None = None


def chunk_renderer() -> _ChunkRenderer:
    global _renderer
    if _renderer is None:
        _renderer = _ChunkRenderer()
    return _renderer


_C_DIM = _C_INK = _C_BAR = _C_BAR_HALO = QColor()


def _refresh_overlay_colors():
    global _C_DIM, _C_INK, _C_BAR, _C_BAR_HALO
    _C_DIM = QColor(theme.TILE)
    _C_DIM.setAlphaF(0.7 if theme.current_name() == "light" else 0.55)   # played side
    _C_INK = QColor(theme.INK)
    _C_BAR = QColor(theme.INK)
    _C_BAR.setAlphaF(0.9)
    _C_BAR_HALO = QColor(theme.PAPER)
    _C_BAR_HALO.setAlphaF(0.55)


_refresh_overlay_colors()


@theme.on_apply
def _on_theme_applied():
    refresh_palette()
    _refresh_overlay_colors()


# finer grid between beats (zoomed lanes): a beat this wide (logical px) or more is split
# in quarters, from SUB_GRID_HALF_PX in halves; narrower beats show none (too dense)
SUB_GRID_QUARTER_PX = 56
SUB_GRID_HALF_PX = 18


class _GridStrip:
    __slots__ = ("src", "pps", "dpr", "h", "x0", "x1", "pm", "bar")


class WaveformWidget(QWidget):
    sync_render = False   # True: build missing chunks on the GUI thread (tests, screenshots)
    grid_dragged = Signal(float)         # GRID mode lane drag: grid slide in seconds (+ = later)
    grid_drag_finished = Signal()
    # hot cue editing on a zoom lane (cue_markers carry the pad number as a 3rd item)
    cue_dragged = Signal(int, float, bool)     # pad 1-8, new time (s), snap to the grid
    cue_drag_finished = Signal(int)
    cue_menu_requested = Signal(int, float, object)   # pad (0 = none hit), time under the mouse, global QPoint
    cue_add_requested = Signal(float)          # double-click on the lane: time

    def __init__(self, zoomed: bool = False, parent=None):
        super().__init__(parent)
        self.zoomed = zoomed
        self.setMinimumHeight(16)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding if zoomed else QSizePolicy.Fixed)
        self.setAttribute(Qt.WA_OpaquePaintEvent)   # paints its own background (see module doc)
        self.peaks: np.ndarray | None = None   # (n_buckets, 4) uint8: [peak, low, mid, high]
        self.detail: np.ndarray | None = None  # (n, 6) uint8 fine peak+RMS per band (zoom lanes)
        self.detail_seconds: float = 0.0
        self.bucket_seconds: float = 0.01
        self.duration_sec: float = 0.0
        self.position_sec: float = 0.0
        self.beat_times: list[float] = []
        self.bar_offset = 0                    # index in beat_times of a bar line (beat 1)
        self.cue_markers: list[tuple[float, str]] = []
        self.loop_region: tuple[float, float] | None = None
        self._accent_color = theme.S2
        self.low_tint = True
        self.zoom_beats = ZOOM_BEATS          # beats across the lane (display width)
        self.zoom_changed = None               # callback(step): mouse wheel on a zoom lane
        self.background = theme.TILE
        self.drop_hint = False
        self._overview_cache: QPixmap | None = None
        self._chunks: OrderedDict[tuple, QImage] = OrderedDict()      # opaque, on the lane background
        self._dim_chunks: OrderedDict[tuple, QImage] = OrderedDict()  # the same, dimmed (played side), made on demand
        self._pending: set[tuple] = set()      # chunk keys queued on / being built by the workers
        self._ticket = _Ticket()
        self._fallback_sig: tuple | None = None   # last sig that was drawn completely (stand-in source)
        self._grid: _GridStrip | None = None
        self._dash_cache: QPixmap | None = None
        self._sub_dash_cache: QPixmap | None = None
        self._bt_src = None                    # beat_times list the numpy copy below was made from
        self._bt_arr = np.empty(0)
        self._grid_edit = False                # GRID mode: strong grid, the lane drag slides the grid
        self._grid_drag_x: float | None = None
        self._cue_drag: int | None = None      # pad number of the cue marker being dragged
        if zoomed:
            self.setMouseTracking(True)        # hover cursor over cue markers
        self._paint_pos = None                 # whole physical px the playhead was last drawn at
        self._pps_p = 0.0                      # physical px per second of the last paint, for the skip test

    # accent colour only tints overlays drawn at paint time, not the cached images
    @property
    def accent_color(self) -> str:
        return self._accent_color

    @accent_color.setter
    def accent_color(self, color: str):
        if color != self._accent_color:
            self._accent_color = color
            self._paint_pos = None
            self.update()

    def theme_changed(self):
        """Palette switched: every cached image (chunks are flattened onto the lane colour,
        the beat strip / dashes carry ink and paper) is stale."""
        refresh_palette()
        _refresh_overlay_colors()
        self._dash_cache = None
        self._sub_dash_cache = None
        self._grid = None
        self._invalidate()
        self.update()

    def _invalidate(self):
        self._overview_cache = None
        self._reset_chunks()
        self._paint_pos = None

    def _reset_chunks(self):
        self._ticket.gen += 1
        self._chunks.clear()
        self._dim_chunks.clear()
        self._pending.clear()
        self._fallback_sig = None

    def set_waveform(self, peaks: np.ndarray, bucket_seconds: float, duration_sec: float):
        self.peaks = peaks
        self.bucket_seconds = bucket_seconds
        self.duration_sec = duration_sec
        self.detail = None
        self._invalidate()
        self.update()

    def set_waveform_detail(self, detail: np.ndarray | None, bucket_seconds: float):
        """Fine (n, 6) uint8 [peak l/m/h, rms l/m/h] data for the zoom lanes (call after set_waveform)."""
        self.detail = detail
        self.detail_seconds = bucket_seconds
        self._reset_chunks()
        self._paint_pos = None
        self.update()

    def clear(self):
        self.peaks = None
        self.detail = None
        self._invalidate()
        self.update()

    def set_playback_state(self, position_sec: float, beat_times: list[float], cue_markers: list[tuple[float, str]],
                            loop_region: tuple[float, float] | None = None, bar_offset: int = 0):
        """Called ~60x a second. Repaints only when something drawn would differ: the
        playhead moved a whole physical pixel, or markers / loop / grid changed.
        `bar_offset` is the index in beat_times of a bar line (beat 1)."""
        same_state = (beat_times is self.beat_times and loop_region == self.loop_region
                      and cue_markers == self.cue_markers and bar_offset == self.bar_offset)
        if same_state and position_sec == self.position_sec:
            return
        pos_px = self._playhead_px(position_sec)
        self.position_sec = position_sec
        if same_state and pos_px is not None and pos_px == self._paint_pos:
            return   # moved less than a physical pixel: the picture would be identical
        self.beat_times = beat_times
        self.bar_offset = bar_offset % 4
        self.cue_markers = cue_markers
        self.loop_region = loop_region
        self.update()

    def _playhead_px(self, position_sec: float):
        """Playhead in whole physical px, as the last paint computed it (None before one)."""
        if self._pps_p <= 0:
            return None
        if self.zoomed:
            return round(position_sec * self._pps_p)
        if self.duration_sec <= 0:
            return None
        return round(position_sec / self.duration_sec * self._pps_p)

    # ---- GRID mode: drag the lane to slide the beat grid -----------------------------------
    @property
    def grid_edit(self) -> bool:
        return self._grid_edit

    @grid_edit.setter
    def grid_edit(self, on: bool):
        on = bool(on)
        if on != self._grid_edit:
            self._grid_edit = on
            self._grid_drag_x = None
            self._grid = None                  # redrawn in the edit style
            self._paint_pos = None
            if self.zoomed:
                self.setCursor(Qt.SizeHorCursor if on else Qt.ArrowCursor)
            self.update()

    GRID_FINE_FACTOR = 0.1      # Shift held: a drag moves the grid a tenth as far

    # ---- hot cue markers: drag to move, right-click to edit, double-click to add ------------
    CUE_HIT_PX = 6

    def time_at(self, x: float) -> float:
        """Track time under logical x of a zoom lane."""
        pps = self._zoom_pps(max(1, self.width()))
        return self.position_sec + (x - self.width() / 2) / pps

    def cue_at(self, x: float) -> int | None:
        """Pad number of the cue marker under logical x (nearest within CUE_HIT_PX)."""
        if not self.zoomed or self.duration_sec <= 0:
            return None
        pps = self._zoom_pps(max(1, self.width()))
        best, best_d = None, self.CUE_HIT_PX + 0.01
        for marker in self.cue_markers:
            if len(marker) < 3 or marker[2] is None:
                continue
            mx = (marker[0] - self.position_sec) * pps + self.width() / 2
            d = abs(mx - x)
            if d < best_d:
                best, best_d = int(marker[2]), d
        return best

    def mouseDoubleClickEvent(self, event):  # noqa: N802 - Qt override
        if (self.zoomed and not self._grid_edit and event.button() == Qt.LeftButton
                and self.duration_sec > 0 and self.cue_at(event.position().x()) is None):
            self.cue_add_requested.emit(min(max(0.0, self.time_at(event.position().x())), self.duration_sec))
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event):  # noqa: N802 - Qt override
        if self.zoomed and not self._grid_edit and self.duration_sec > 0:
            x = float(event.pos().x())
            self.cue_menu_requested.emit(self.cue_at(x) or 0, self.time_at(x), event.globalPos())
            event.accept()
        else:
            super().contextMenuEvent(event)

    def mousePressEvent(self, event):  # noqa: N802 - Qt override
        if self.zoomed and self._grid_edit and event.button() == Qt.LeftButton:
            self._grid_drag_x = event.position().x()
            event.accept()
            return
        if self.zoomed and event.button() == Qt.LeftButton:
            index = self.cue_at(event.position().x())
            if index is not None:
                self._cue_drag = index
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802 - Qt override
        if self._cue_drag is not None:
            sec = min(max(0.0, self.time_at(event.position().x())), self.duration_sec)
            self.cue_dragged.emit(self._cue_drag, sec, not (event.modifiers() & Qt.ShiftModifier))
            event.accept()
            return
        if self._grid_drag_x is None:
            if self.zoomed and not self._grid_edit:
                over = self.cue_at(event.position().x()) is not None
                self.setCursor(Qt.SizeHorCursor if over else Qt.ArrowCursor)
            super().mouseMoveEvent(event)
            return
        x = event.position().x()
        dx, self._grid_drag_x = x - self._grid_drag_x, x
        if dx:
            delta = dx / self._zoom_pps(max(1, self.width()))      # logical px -> seconds at this zoom
            if event.modifiers() & Qt.ShiftModifier:
                delta *= self.GRID_FINE_FACTOR
            self.grid_dragged.emit(delta)
        event.accept()

    def mouseReleaseEvent(self, event):  # noqa: N802 - Qt override
        if self._cue_drag is not None:
            index, self._cue_drag = self._cue_drag, None
            self.cue_drag_finished.emit(index)
            event.accept()
            return
        if self._grid_drag_x is not None:
            self._grid_drag_x = None
            self.grid_drag_finished.emit()
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def wheelEvent(self, event):  # noqa: N802 - Qt override
        """Wheel over a zoomed lane: zoom in / out (handled by the window for all lanes)."""
        if self.zoomed and self.zoom_changed is not None:
            self.zoom_changed(-1 if event.angleDelta().y() > 0 else 1)
            event.accept()
        else:
            super().wheelEvent(event)

    def resizeEvent(self, event):  # noqa: N802 - Qt override
        # chunks are keyed by scale/height, so the old ones stay as the stand-in while the
        # new size renders; only the (cheap, whole-track) overview is rebuilt
        self._overview_cache = None
        self._paint_pos = None
        super().resizeEvent(event)

    # ---- painting -----------------------------------------------------
    def _dim(self, painter: QPainter, x0: float, x1: float):
        if x1 > x0:
            painter.fillRect(QRectF(x0, 0, x1 - x0, self.height()), _C_DIM)

    def set_drop_hint(self, on: bool):
        """Outline the lane while a library track is dragged over it (drop = load)."""
        if on != self.drop_hint:
            self.drop_hint = on
            self.update()

    def paintEvent(self, event):  # noqa: N802 - Qt override
        painter = QPainter(self)
        has_data = self.peaks is not None and len(self.peaks) > 0 and self.duration_sec > 0
        if not (has_data and self.zoomed):    # the zoom chunks are opaque and fill their own gaps
            painter.fillRect(event.rect(), QColor(self.background))
        painter.setRenderHint(QPainter.Antialiasing)
        if not has_data:
            painter.fillRect(QRectF(0, self.height() / 2 - 0.5, self.width(), 1), QColor(theme.WELL))
            if self.zoomed:
                # idle lane: a faint centre line + playhead, like an empty deck in the mockup
                self._paint_zoom_playhead(painter)
        elif self.zoomed:
            self._paint_zoom(painter)
        else:
            self._paint_overview(painter)
        if self.drop_hint:
            painter.setPen(QPen(QColor(theme.INK), 2))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 8, 8)
        painter.end()

    def _paint_overview(self, painter: QPainter):
        w, h = self.width(), self.height()
        dpr = self.devicePixelRatioF()
        if self._overview_cache is None or self._overview_cache.devicePixelRatio() != dpr:
            wp, hp = max(1, round(w * dpr)), max(2, round(h * dpr))
            bands = _column_envelopes(self.peaks, self.bucket_seconds, 0, wp, wp / self.duration_sec)
            self._overview_cache = QPixmap.fromImage(_render(bands, hp, self.low_tint))
            self._overview_cache.setDevicePixelRatio(dpr)
        painter.drawPixmap(0, 0, self._overview_cache)
        self._pps_p = w * dpr          # physical px across the whole track (see _playhead_px)
        self._paint_pos = round(self.position_sec / self.duration_sec * self._pps_p)
        px = self._paint_pos / dpr
        self._dim(painter, 0, px)
        painter.fillRect(QRectF(0, h - 2, px, 2), QColor(self._accent_color))   # played: deck colour
        if self.loop_region:
            a, b = self.loop_region
            x = a / self.duration_sec * w
            lw = max(3.0, (b - a) / self.duration_sec * w)
            region = QColor(theme.LOOP)
            region.setAlphaF(0.32)
            painter.fillRect(QRectF(x, 0, lw, h), region)              # green region over the bars
            painter.fillRect(QRectF(x, h - 3, lw, 3), QColor(theme.LOOP))
        for sec, color, *_ in self.cue_markers:
            x = sec / self.duration_sec * w
            self._triangle(painter, x, 8, 6, color)
        painter.fillRect(QRectF(px - 1, 0, 2, h), _C_INK)

    # ---- zoom chunks ----------------------------------------------------
    def _chunk_key(self, index: int, pps: float, h: int, dpr: float) -> tuple:
        return (index, round(pps, 3), h, dpr, self.low_tint)

    def _chunk_args(self, index: int, pps: float, h: int):
        return (self.peaks, self.bucket_seconds, self.detail, self.detail_seconds, index, pps, h, self.low_tint,
                self.background)

    def _chunk(self, index: int, pps: float, h: int, dpr: float = 1.0) -> QImage:
        """Chunk `index` in *physical* pixel space (`pps` px/sec and height `h` already
        multiplied by the device pixel ratio), built right here if it is not cached."""
        key = self._chunk_key(index, pps, h, dpr)
        img = self._chunks.get(key)
        if img is not None:
            self._chunks.move_to_end(key)
            return img
        img = build_chunk_opaque(*self._chunk_args(index, pps, h))
        self._store_chunk(key, img, dpr)
        return img

    def _store_chunk(self, key: tuple, img: QImage, dpr: float):
        img.setDevicePixelRatio(dpr)
        self._chunks[key] = img
        while len(self._chunks) > MAX_CHUNKS:
            self._chunks.popitem(last=False)
        while len(self._dim_chunks) > MAX_CHUNKS // 2:
            self._dim_chunks.popitem(last=False)

    def _dimmed(self, key: tuple, img: QImage) -> QImage:
        """The played-side look of a chunk: tile colour laid over it at 70% (identical to
        drawing the bars at alpha 0.3). Made once per chunk, on the GUI thread (~0.1 ms)."""
        dim = self._dim_chunks.get(key)
        if dim is None:
            dim = img.copy()
            q = QPainter(dim)
            q.fillRect(dim.rect(), _C_DIM)
            q.end()
            self._dim_chunks[key] = dim
        else:
            self._dim_chunks.move_to_end(key)
        return dim

    def _request_chunk(self, index: int, pps: float, h: int, dpr: float, priority: float):
        key = self._chunk_key(index, pps, h, dpr)
        if key in self._pending or key in self._chunks:
            return
        self._pending.add(key)
        chunk_renderer().submit(_ChunkJob(weakref.ref(self), self._ticket, key, self._ticket.gen,
                                          self._chunk_args(index, pps, h)),
                                priority)

    def _chunk_arrived(self, job: _ChunkJob, img):
        """GUI thread: a worker finished (or dropped) a chunk."""
        if job.gen != self._ticket.gen:
            return
        self._pending.discard(job.key)
        if img is None:
            return   # dropped as stale: a later paint asks again if it is wanted
        self._store_chunk(job.key, img, job.key[3])
        if job.key[1:] == self._ticket.sig:
            self._paint_pos = None
            self.update()

    def pending_chunks(self) -> int:
        return len(self._pending)

    def wait_for_chunks(self, timeout: float = 10.0) -> bool:
        """Block (keeping the event loop alive) until every requested chunk has arrived and
        been painted - for tests and screenshots."""
        import time as _time

        from PySide6.QtWidgets import QApplication

        end = _time.monotonic() + timeout
        while self._pending and _time.monotonic() < end:
            QApplication.processEvents()
            _time.sleep(0.002)
        QApplication.processEvents()
        return not self._pending

    def _zoom_pps(self, w: int) -> float:
        """Pixels per second of track time. Beat-based when a grid is known."""
        bt = self.beat_times
        if len(bt) >= 2 and bt[1] > bt[0]:
            beat_px = max(4.0, w / self.zoom_beats)
            return beat_px / (bt[1] - bt[0])
        return max(60.0, w / ZOOM_SECONDS)

    def _beat_array(self) -> np.ndarray:
        if self._bt_src is not self.beat_times:
            self._bt_src = self.beat_times
            self._bt_arr = np.asarray(self.beat_times)
        return self._bt_arr

    def _draw_stand_ins(self, painter: QPainter, missing: list[int], start_p: int, pps_p: float,
                        dpr: float, h: int):
        """Cover not-yet-rendered chunks with the last complete zoom/size, scaled to fit."""
        sig = self._fallback_sig
        if sig is None or sig == self._ticket.sig:
            return
        old = [(k, img) for k, img in self._chunks.items() if k[1:] == sig]
        if not old:
            return
        painter.save()
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        centre = self.width() / 2
        for ci in missing:
            clip = QRectF((ci * CHUNK_PX - start_p) / dpr, 0, CHUNK_PX / dpr, h)
            painter.setClipRect(clip, Qt.IntersectClip)
            for k, img in old:
                pps_o = k[1]
                x0 = ((k[0] * CHUNK_PX / pps_o) * pps_p - start_p) / dpr
                width = CHUNK_PX * (pps_p / pps_o) / dpr
                if x0 + width <= clip.left() or x0 >= clip.right():
                    continue
                painter.drawImage(QRectF(x0, 0, width, h), img)
            if clip.left() < centre:
                painter.fillRect(QRectF(clip.left(), 0, min(clip.right(), centre) - clip.left(), h), _C_DIM)
            painter.setClipping(False)
        painter.restore()

    def _paint_zoom(self, painter: QPainter):
        w, h = self.width(), self.height()
        dpr = self.devicePixelRatioF()
        pps = self._zoom_pps(w)
        pps_p, hp = pps * dpr, max(2, round(h * dpr))
        center_p = w / 2 * dpr
        start_p = round(self.position_sec * pps_p - center_p)   # whole physical px: crisp scroll
        self._pps_p = pps_p
        self._paint_pos = round(self.position_sec * pps_p)
        sig = self._chunk_key(0, pps_p, hp, dpr)[1:]
        self._ticket.sig = sig

        def X(t: float) -> float:  # noqa: N802 - logical x of track time t, on the physical-px grid
            return (t * pps_p - start_p) / dpr

        # bars from cached opaque chunks (track-pixel space: sec * pps); the left of the
        # playhead (already played) is blitted from the dimmed variant
        first = max(0, int(np.floor(start_p / CHUNK_PX)))
        n_chunks = int(self.duration_sec * pps_p // CHUNK_PX) + 1
        last = min(int(np.floor((start_p + w * dpr) / CHUNK_PX)), n_chunks - 1)
        self._ticket.centre = int(np.floor((start_p + center_p) / CHUNK_PX))
        split = round(center_p)                       # physical x of the playhead
        missing: list[int] = []
        for ci in range(first, last + 1):
            key = self._chunk_key(ci, pps_p, hp, dpr)
            img = self._chunks.get(key)
            if img is None and self.sync_render:
                img = self._chunk(ci, pps_p, hp, dpr)
            if img is None:
                missing.append(ci)
                self._request_chunk(ci, pps_p, hp, dpr, abs(ci - self._ticket.centre))
                continue
            self._chunks.move_to_end(key)
            x0p = ci * CHUNK_PX - start_p             # physical x of the chunk's left edge
            if x0p >= split:
                painter.drawImage(QPointF(x0p / dpr, 0), img)
            elif x0p + CHUNK_PX <= split:
                painter.drawImage(QPointF(x0p / dpr, 0), self._dimmed(key, img))
            else:
                cut = split - x0p                     # straddles the playhead: dimmed | normal
                painter.drawImage(QRectF(x0p / dpr, 0, cut / dpr, h), self._dimmed(key, img), QRectF(0, 0, cut, hp))
                painter.drawImage(QRectF(split / dpr, 0, (CHUNK_PX - cut) / dpr, h), img,
                                  QRectF(cut, 0, CHUNK_PX - cut, hp))
        # uncovered parts (before the track starts / chunks still rendering) show the lane colour
        covered_l = first * CHUNK_PX - start_p
        covered_r = (last + 1) * CHUNK_PX - start_p
        bg = QColor(self.background)
        if covered_l > 0:
            painter.fillRect(QRectF(0, 0, covered_l / dpr, h), bg)
        if covered_r < w * dpr:
            painter.fillRect(QRectF(covered_r / dpr, 0, w - covered_r / dpr, h), bg)
        for ci in missing:
            painter.fillRect(QRectF((ci * CHUNK_PX - start_p) / dpr, 0, CHUNK_PX / dpr, h), bg)
        if missing:
            self._draw_stand_ins(painter, missing, start_p, pps_p, dpr, h)
        else:
            self._fallback_sig = sig
            if not self.sync_render:   # idle: render just ahead of / behind the playhead
                for k in range(1, PREFETCH_CHUNKS + 1):
                    if last + k < n_chunks:
                        self._request_chunk(last + k, pps_p, hp, dpr, 8 + k)
                    if first - k >= 0:
                        self._request_chunk(first - k, pps_p, hp, dpr, 8 + k)
        if self.loop_region:     # tint over the bars (they are opaque now)
            la, lb = X(self.loop_region[0]), X(self.loop_region[1])
            tint = QColor(theme.LOOP)
            tint.setAlphaF(0.30)
            painter.fillRect(QRectF(la, 0, lb - la, h), tint)
            edge = QColor(theme.LOOP)
            painter.fillRect(QRectF(la - 1, 0, 2, h), edge)             # loop in / out edges
            painter.fillRect(QRectF(lb - 1, 0, 2, h), edge)
            painter.fillRect(QRectF(la, 0, lb - la, 3), edge)
            painter.fillRect(QRectF(la, h - 3, lb - la, 3), edge)
        self._paint_beat_grid(painter, X, w, h, start_p, pps_p, dpr)

        for sec, color, *_ in self.cue_markers:
            x = X(sec)
            if x < -10 or x > w + 10:
                continue
            ink = QColor(theme.INK)
            ink.setAlphaF(0.5)
            painter.fillRect(QRectF(x - 0.5, 0, 1, h), ink)
            self._triangle(painter, x, 12, 8, color)
        self._paint_zoom_playhead(painter)

    def _dash_pixmap(self, h: int) -> QPixmap:
        if self._dash_cache is None or self._dash_cache.height() != h:
            col = QPixmap(3, h)   # 1px ink dash with a light halo so it reads over blue too
            col.fill(Qt.transparent)
            cp = QPainter(col)
            beat_color = QColor(theme.INK)
            beat_color.setAlphaF(0.7)
            halo = QColor(theme.PAPER)
            halo.setAlphaF(0.45)
            for y in range(0, h, 5):
                cp.fillRect(0, y, 3, 3, halo)
                cp.fillRect(1, y, 1, 3, beat_color)
            cp.end()
            self._dash_cache = col
        return self._dash_cache

    def _sub_dash_pixmap(self, h: int) -> QPixmap:
        """The finer grid between beats: a light dotted line (fainter than the beat dashes)."""
        if self._sub_dash_cache is None or self._sub_dash_cache.height() != h:
            col = QPixmap(3, h)
            col.fill(Qt.transparent)
            cp = QPainter(col)
            dot = QColor(theme.INK)
            dot.setAlphaF(0.5)
            for y in range(1, h, 4):          # 1 px dots: clearly lighter than the beat dashes
                cp.fillRect(1, y, 1, 1, dot)
            cp.end()
            self._sub_dash_cache = col
        return self._sub_dash_cache

    @staticmethod
    def sub_beat_division(beat_px: float) -> int:
        """How finely to split a beat on screen: quarters (16th notes) when a beat is wide,
        halves (8th notes) when there is room, nothing when beats are packed tight."""
        if beat_px >= SUB_GRID_QUARTER_PX:
            return 4
        if beat_px >= SUB_GRID_HALF_PX:
            return 2
        return 1

    def _draw_edit_grid(self, q: QPainter, i0: int, xs: list[int], h: int, beat_px: float):
        """GRID mode: every beat a solid line, bars heavier in the alert colour, and the
        beat number (1-2-3-4) at the top - easy to judge against the kicks."""
        halo = QColor(theme.PAPER)
        halo.setAlphaF(0.6)
        beat = QColor(theme.INK)
        beat.setAlphaF(0.95)
        bar = QColor(theme.METER_CLIP)
        numbers = beat_px >= 16
        q.setFont(theme.font(10, 800))
        for i, x in zip(range(i0, i0 + len(xs)), xs):
            if (i - self.bar_offset) % 4 == 0:
                q.fillRect(QRectF(x - 3, 0, 6, h), halo)
                q.fillRect(QRectF(x - 1.5, 0, 3, h), bar)
            else:
                q.fillRect(QRectF(x - 2, 0, 4, h), halo)
                q.fillRect(QRectF(x - 1, 0, 2, h), beat)
            if numbers:
                text = str((i - self.bar_offset) % 4 + 1)
                tag = QRectF(x + 3, 1, 12, 13)
                q.fillRect(tag, QColor(theme.PAPER) if (i - self.bar_offset) % 4 else bar)
                q.setPen(QColor(theme.INK) if (i - self.bar_offset) % 4 else QColor("#ffffff"))
                q.drawText(tag, Qt.AlignCenter, text)

    def _build_grid(self, bt: np.ndarray, x_lo: float, x_hi: float, pps_p: float, dpr: float, h: int) -> _GridStrip:
        """Beat grid of a window around the visible range drawn once into one transparent
        strip (track space), so a frame is a single blit instead of ~4 Qt calls per beat
        (a 128-beat lane shows 128 beats). Rebuilt when the grid / scale changes or the view
        leaves the window."""
        width = x_hi - x_lo
        x0 = int(np.floor(x_lo))
        wl = max(1, int(np.ceil(width)) + 8)
        wl = min(wl, int(30000 / dpr))
        i0 = int(np.searchsorted(bt, (x0 - 4) * dpr / pps_p))
        i1 = int(np.searchsorted(bt, (x0 + wl + 4) * dpr / pps_p, side="right"))
        strip = QPixmap(max(1, round(wl * dpr)), max(1, round(h * dpr)))
        strip.setDevicePixelRatio(dpr)
        strip.fill(Qt.transparent)
        q = QPainter(strip)
        dash = self._dash_pixmap(h)
        xs = np.round(bt[i0:i1] * pps_p / dpr).astype(np.int64) - x0
        if self._grid_edit:
            self._draw_edit_grid(q, i0, xs.tolist(), h, pps_p / dpr * (bt[1] - bt[0]) if len(bt) > 1 else 0.0)
            xs = xs[:0]
        # the finer grid first (under the beat / bar lines): 1/2 or 1/4 of each beat
        if len(xs) and i1 - i0 > 1:
            span = bt[i0 + 1:i1] - bt[i0:i1 - 1]
            beat_px = float(np.median(span)) * pps_p / dpr if len(span) else 0.0
            div = self.sub_beat_division(beat_px)
            if div > 1:
                sub = self._sub_dash_pixmap(h)
                fr = np.arange(1, div) / div
                pos = (bt[i0:i1 - 1, None] + span[:, None] * fr[None, :]).ravel()
                for x in (np.round(pos * pps_p / dpr).astype(np.int64) - x0).tolist():
                    q.drawPixmap(x - 1, 0, sub)
        for i, x in zip(range(i0, i1), xs.tolist()):
            if (i - self.bar_offset) % 4 == 0:
                q.fillRect(QRectF(x - 2, 0, 4, h), _C_BAR_HALO)
                q.fillRect(QRectF(x - 1, 0, 2, h), _C_BAR)
                q.fillRect(QRectF(x - 3, 0, 6, 2), _C_BAR)
                q.fillRect(QRectF(x - 3, h - 2, 6, 2), _C_BAR)
            else:
                q.drawPixmap(x - 1, 0, dash)
        q.end()
        g = _GridStrip()
        g.src, g.pps, g.dpr, g.h, g.x0, g.x1, g.pm = self.beat_times, round(pps_p, 3), dpr, h, x0, x0 + wl, strip
        g.bar = self.bar_offset
        return g

    def _paint_beat_grid(self, painter: QPainter, X, w: int, h: int, start_p: int, pps_p: float, dpr: float):
        """Beat grid drawn *over* the waveform (it used to sit underneath at alpha
        0.16-0.4 and was hard to see): every beat a dashed line, the first beat of each
        bar a solid 2px line with a small tab at top and bottom."""
        if not self.beat_times:
            return
        v0, v1 = start_p / dpr, (start_p + w * dpr) / dpr      # visible range, track space (logical px)
        g = self._grid
        if (g is None or g.src is not self.beat_times or g.bar != self.bar_offset or g.pps != round(pps_p, 3) or g.dpr != dpr
                or g.h != h or v0 - 4 < g.x0 or v1 + 4 > g.x1):
            g = self._grid = self._build_grid(self._beat_array(), v0 - w, v1 + w, pps_p, dpr, h)
        painter.drawPixmap(QPointF(g.x0 - v0, 0), g.pm)

    def _paint_zoom_playhead(self, painter: QPainter):
        w, h = self.width(), self.height()
        painter.fillRect(QRectF(w / 2 - 1, 0, 2, h), _C_INK)
        painter.fillRect(QRectF(w / 2 - 6, 0, 12, 3), _C_INK)
        painter.fillRect(QRectF(w / 2 - 6, h - 3, 12, 3), _C_INK)

    @staticmethod
    def _triangle(painter: QPainter, x: float, tw: float, th: float, color: str):
        path = QPainterPath()
        path.moveTo(x - tw / 2, 0)
        path.lineTo(x + tw / 2, 0)
        path.lineTo(x, th)
        path.closeSubpath()
        painter.fillPath(path, QColor(theme.cue_color(color)))
