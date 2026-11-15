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
            cued=bool(item.get("cued")), fader=_num(item.get("fader"), 0.0, 1.0, 1.0)))
    return out


def signature(decks: list[DeckState]) -> tuple:
    """Changes when something worth sending changed (the remaining time is sent on a timer instead)."""
    return tuple((d.deck_id, d.loaded, d.playing, d.title, d.artist, round(d.bpm, 1), d.key, d.cued,
                  round(d.fader, 2)) for d in decks)
