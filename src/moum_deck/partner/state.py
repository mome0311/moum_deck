"""What a PC tells its partner about its decks (Qt-free). Everything that arrives from the network is
re-checked here: strings are cut, numbers made finite and clamped, at most four decks."""
from __future__ import annotations

import base64
import math
import re
import struct
import zlib
from dataclasses import asdict, dataclass

import numpy as np

MAX_DECKS = 4
_TEXT = 120


def _text(value, limit: int = _TEXT) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _num(value, low: float, high: float, default: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return default
    return max(low, min(high, float(value)))


@dataclass
class DeckState:
    deck_id: str = ""
    letter: str = ""
    loaded: bool = False
    playing: bool = False
    title: str = ""
    artist: str = ""
    bpm: float = 0.0
    key: str = ""
    remaining: float = 0.0           # seconds left
    cued: bool = False               # CUE (headphones) is on
    fader: float = 1.0               # channel fader, 0..1
    # where the track is and how its beats lie (for the partner's waveform and SYNC); all optional on the
    # wire: a partner that does not send them (an older version) just shows no waveform and cannot be synced to
    position: float = 0.0            # seconds into the track when the message was made
    duration: float = 0.0            # track length, seconds
    rate: float = 1.0                # track seconds per real second (pitch / tempo fader)
    grid_bpm: float = 0.0            # the track's own BPM (beat grid); 0 = no grid
    grid_first: float = 0.0          # time of the first beat, seconds into the track

    def to_dict(self) -> dict:
        return asdict(self)

    def same_track_as(self, other: "DeckState") -> bool:
        """Do both decks hold the same piece? (Compared by artist and title, as another PC has other ids.)"""
        return bool(self.loaded and other.loaded and self.title and _norm(self) == _norm(other))


def _norm(d: DeckState) -> str:
    return re.sub(r"\s+", " ", f"{d.artist} - {d.title}".strip().lower())


def clean_decks(raw) -> list[DeckState]:
    """The decks in a `state` message, or [] when it is not one."""
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw[:MAX_DECKS]:
        if not isinstance(item, dict):
            continue
        out.append(DeckState(
            deck_id=_text(item.get("deck_id"), 8), letter=_text(item.get("letter"), 2),
            loaded=bool(item.get("loaded")), playing=bool(item.get("playing")),
            title=_text(item.get("title")), artist=_text(item.get("artist")), bpm=_num(item.get("bpm"), 0, 400),
            key=_text(item.get("key"), 8), remaining=_num(item.get("remaining"), 0, 86400),
            cued=bool(item.get("cued")), fader=_num(item.get("fader"), 0.0, 1.0, 1.0),
            position=_num(item.get("position"), 0, 86400), duration=_num(item.get("duration"), 0, 86400),
            rate=_num(item.get("rate"), 0.25, 4.0, 1.0), grid_bpm=_num(item.get("grid_bpm"), 0, 400),
            grid_first=_num(item.get("grid_first"), -86400, 86400)))
    return out


def track_key(d: DeckState) -> str:
    """What identifies a track on the wire (the partner's deck ids mean nothing here): artist - title, length."""
    return f"{_norm(d)}|{round(d.duration)}"


# ---- a track's waveform for the partner's screen ------------------------------------------------------
# The overview (the whole track in one lane) is (m, 4) uint8 [peak, low, mid, high]; the zoom lanes' fine data
# is (n, 6) uint8 [peak l/m/h, rms l/m/h] - the layouts of audio/analysis.compute_display_waveform. Both are
# pooled down before they are sent (the zoom data from ~1380 to ~100 columns a second), packed, compressed and
# cut into lines of at most WAVE_PART_CHARS characters; the receiver puts them together again.
OVERVIEW_COLUMNS = 1600                # the overview lane is never wider than this many pixels
DETAIL_PER_SEC = 100.0                 # zoom columns per second sent
MAX_DETAIL_COLUMNS = 60000             # 10 minutes at 100/s; longer tracks are sent coarser
WAVE_PART_CHARS = 40000                # base64 characters in one message (a line may not pass 64 KiB)
MAX_WAVE_PARTS = 48
MAX_WAVE_RAW = 2 * 1024 * 1024         # what a wave may expand to
_WAVE_HEAD = struct.Struct("<2sHIff")  # magic, overview columns, detail columns, overview s/column, detail s/column


def _pool(a: np.ndarray, columns: int, how: str) -> np.ndarray:
    """`a` (rows, k) reduced to at most `columns` rows by max or mean over equal stretches."""
    n = len(a)
    if n <= columns:
        return a
    edges = (np.arange(columns + 1, dtype=np.int64) * n) // columns
    reduce = np.maximum.reduceat if how == "max" else np.add.reduceat
    out = reduce(a.astype(np.uint16 if how == "mean" else a.dtype), edges[:-1], axis=0)
    if how == "mean":
        out = out // np.maximum(1, np.diff(edges))[:, None]
    return out.astype(np.uint8)


def pack_wave(overview: np.ndarray, overview_sec: float, detail: np.ndarray, detail_sec: float) -> list[str]:
    """The messages' data fields (base64 text, in order) of one track's waveform."""
    ov = _pool(np.asarray(overview, dtype=np.uint8).reshape(-1, 4), OVERVIEW_COLUMNS, "max")
    ov_sec = overview_sec * (len(overview) / max(1, len(ov)))
    det = np.asarray(detail, dtype=np.uint8).reshape(-1, 6)
    want = int(min(MAX_DETAIL_COLUMNS, max(1, len(det) * detail_sec * DETAIL_PER_SEC)))
    pooled = np.empty((min(want, len(det)), 6), dtype=np.uint8)
    if len(det) > want:
        pooled[:, :3] = _pool(det[:, :3], want, "max")
        pooled[:, 3:] = _pool(det[:, 3:], want, "mean")
    else:
        pooled = det
    det_sec = detail_sec * (len(det) / max(1, len(pooled)))
    raw = _WAVE_HEAD.pack(b"W2", len(ov), len(pooled), ov_sec, det_sec) + ov.tobytes() + pooled.tobytes()
    text = base64.b64encode(zlib.compress(raw, 6)).decode("ascii")
    return [text[i:i + WAVE_PART_CHARS] for i in range(0, len(text), WAVE_PART_CHARS)] or [""]


WAVE_DECK_IDS = frozenset({"1", "2", "3", "4"})


class WaveAssembler:
    """Puts `wave` parts together, one track per deck; anything out of order, oversized or wrong is dropped."""

    def __init__(self):
        self._open: dict[str, dict] = {}

    def reset(self):
        self._open.clear()

    def add(self, msg) -> tuple[str, str, np.ndarray, float, np.ndarray, float] | None:
        """(deck_id, key, overview, overview s/col, detail, detail s/col) when the last part arrived, else None."""
        if not isinstance(msg, dict):
            return None
        deck_id, key = _text(msg.get("deck_id"), 8), _text(msg.get("key"), 160)
        part, parts, data = msg.get("part"), msg.get("parts"), msg.get("data")
        if deck_id not in WAVE_DECK_IDS or not key or not isinstance(data, str) or len(data) > WAVE_PART_CHARS:
            return None
        if any(isinstance(v, bool) or not isinstance(v, int) for v in (part, parts)) \
                or not 1 <= parts <= MAX_WAVE_PARTS or not 0 <= part < parts:
            return None
        cur = self._open.get(deck_id)
        if part == 0:
            cur = self._open[deck_id] = {"key": key, "parts": parts, "data": [data]}
        elif cur is None or cur["key"] != key or cur["parts"] != parts or len(cur["data"]) != part:
            self._open.pop(deck_id, None)                          # a gap or another track: start again at part 0
            return None
        else:
            cur["data"].append(data)
        if len(cur["data"]) < parts:
            return None
        del self._open[deck_id]
        return _unpack_wave(deck_id, key, "".join(cur["data"]))


def _unpack_wave(deck_id: str, key: str, text: str):
    try:
        d = zlib.decompressobj()
        raw = d.decompress(base64.b64decode(text, validate=True), MAX_WAVE_RAW)
        if d.unconsumed_tail or len(raw) < _WAVE_HEAD.size:
            return None
        magic, m, n, ov_sec, det_sec = _WAVE_HEAD.unpack_from(raw)
        if magic != b"W2" or m < 1 or n < 1 or len(raw) != _WAVE_HEAD.size + m * 4 + n * 6:
            return None
        if not (math.isfinite(ov_sec) and math.isfinite(det_sec) and 0 < ov_sec < 60 and 0 < det_sec < 60):
            return None
        body = np.frombuffer(raw, dtype=np.uint8, offset=_WAVE_HEAD.size)
        return (deck_id, key, body[:m * 4].reshape(m, 4).copy(), float(ov_sec),
                body[m * 4:].reshape(n, 6).copy(), float(det_sec))
    except (ValueError, zlib.error):
        return None


class PeerClock:
    """The partner's monotonic clock against ours. Each `state` carries the sender's clock; the smallest
    (arrival - sent) of the recent ones is the trip with the least waiting, and half the round-trip time
    is taken off it as the way one-way."""

    KEEP = 24

    def __init__(self):
        self._gaps: list[float] = []
        self.rtt_sec = 0.0

    def note(self, peer_time: float, arrived: float, rtt_ms: float | None = None):
        if isinstance(peer_time, bool) or not isinstance(peer_time, (int, float)) or not math.isfinite(peer_time):
            return
        self._gaps.append(arrived - peer_time)
        del self._gaps[:-self.KEEP]
        if rtt_ms is not None:
            self.rtt_sec = max(0.0, rtt_ms) / 1000.0

    @property
    def known(self) -> bool:
        return bool(self._gaps)

    def to_local(self, peer_time: float) -> float:
        """A time on the partner's clock as a time on ours."""
        return peer_time + min(self._gaps) - self.rtt_sec / 2.0 if self._gaps else peer_time

    def reset(self):
        self._gaps.clear()
        self.rtt_sec = 0.0


def position_now(d: DeckState, sent_local: float, now: float) -> float:
    """Where the partner's deck is now: its position when it was sent, carried on at its speed."""
    pos = d.position + (max(0.0, now - sent_local) * d.rate if d.playing else 0.0)
    return min(pos, d.duration) if d.duration else pos


def beat_phase_now(d: DeckState, sent_local: float, now: float) -> float | None:
    """Where in its beat the partner's deck is now, 0..1 (None without a beat grid)."""
    if d.grid_bpm <= 0:
        return None
    period = 60.0 / d.grid_bpm
    return ((position_now(d, sent_local, now) - d.grid_first) / period) % 1.0


def effective_bpm(d: DeckState) -> float:
    return d.grid_bpm * d.rate if d.grid_bpm > 0 else d.bpm


def signature(decks: list[DeckState]) -> tuple:
    """Changes when something worth sending changed (the remaining time is sent on a timer instead)."""
    return tuple((d.deck_id, d.loaded, d.playing, d.title, d.artist, round(d.bpm, 1), d.key, d.cued,
                  round(d.fader, 2)) for d in decks)
