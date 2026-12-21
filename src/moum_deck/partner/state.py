"""What a PC tells its partner about its decks (Qt-free). Everything that arrives from the network is
re-checked here: strings are cut, numbers made finite and clamped, at most four decks."""
from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass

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


WAVE_POINTS = 400                      # points of a track's overview sent to the partner (about 1.6 KB)


def track_key(d: DeckState) -> str:
    """What identifies a track on the wire (the partner's deck ids mean nothing here): artist - title, length."""
    return f"{_norm(d)}|{round(d.duration)}"


def wave_summary(peaks, points: int = WAVE_POINTS) -> list[int]:
    """The loudest value of each stretch of `peaks` (a sequence or array of 0..255), `points` long."""
    n = len(peaks)
    if n == 0:
        return []
    points = min(points, n)
    out = []
    for i in range(points):
        a, b = i * n // points, max(i * n // points + 1, (i + 1) * n // points)
        out.append(int(max(peaks[a:b])))
    return out


def clean_wave(raw) -> tuple[str, str, list[int]] | None:
    """(deck_id, track key, points) of a `wave` message, or None when it is not one."""
    if not isinstance(raw, dict) or not isinstance(raw.get("peaks"), list):
        return None
    peaks = [int(_num(v, 0, 255)) for v in raw["peaks"][:WAVE_POINTS]]
    key = _text(raw.get("key"), 160)
    deck_id = _text(raw.get("deck_id"), 8)
    return (deck_id, key, peaks) if deck_id and key and peaks else None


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
