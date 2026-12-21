"""A partner deck as this PC's screen shows it (Qt-free): what the partner told us (`state`, `wave`) turned into
the same things one of our own decks gives the deck widgets - a snapshot, the beats, the waveform."""
from __future__ import annotations

import time

from ..audio.analysis import BeatGrid
from ..audio.deck import PITCH_RANGES
from ..audio.deck import DeckState as EngineDeckState
from .state import DeckState, PeerClock, position_now, track_key

# the partner's decks 1 and 2 stand in for our decks 3 and 4
LOCAL_FOR_PARTNER = {"1": "3", "2": "4"}
PARTNER_FOR_LOCAL = {v: k for k, v in LOCAL_FOR_PARTNER.items()}


class RemoteDeckView:
    def __init__(self, local_id: str):
        self.local_id = local_id
        self.state = DeckState()
        self.sent_at = time.monotonic()         # when (our clock) the partner made `state`
        self.wave_key = ""                      # the track the waveform below belongs to
        self.wave = None                        # (overview, overview s/col, detail, detail s/col)
        self.shown_key = ""                     # the track the deck widgets show now (info and waveform)
        self._beats: tuple | None = None

    # ---- what arrived ---------------------------------------------------------------
    def update(self, state: DeckState, sent_at: float):
        self.state, self.sent_at = state, sent_at

    def set_wave(self, key: str, wave) -> bool:
        """True when it is the waveform of the track on the deck now."""
        self.wave_key, self.wave = key, wave
        return key == self.key

    @property
    def key(self) -> str:
        return track_key(self.state) if self.state.loaded else ""

    @property
    def loaded(self) -> bool:
        return bool(self.state.loaded and self.state.duration > 0)

    # ---- what the widgets ask ---------------------------------------------------------
    def position(self, now: float | None = None) -> float:
        d = self.state
        now = time.monotonic() if now is None else now
        return min(d.duration, position_now(d, self.sent_at, now)) if d.duration else 0.0

    def snapshot(self, now: float | None = None) -> EngineDeckState:
        """The same snapshot an engine deck gives (the widgets only read it)."""
        d = self.state
        if not self.loaded:
            return EngineDeckState()
        pos = self.position(now)
        rate = d.rate if d.rate > 0 else 1.0
        need = abs(rate - 1.0)
        pitch_range = next((r for r in PITCH_RANGES if r + 1e-9 >= need), PITCH_RANGES[-1])
        tempo = max(-1.0, min(1.0, (rate - 1.0) / pitch_range))
        own = d.grid_bpm if d.grid_bpm > 0 else d.bpm
        return EngineDeckState(
            loaded=True, playing=d.playing, position_sec=pos, duration_sec=d.duration, bpm=own,
            effective_bpm=d.grid_bpm * rate if d.grid_bpm > 0 else d.bpm, musical_key=d.key, tempo_percent=tempo,
            pitch_range=pitch_range, remaining_sec=max(0.0, d.duration - pos), track_title=d.title)

    def beats(self) -> tuple[list[float], int]:
        """(beat times, first bar line index) of the partner's grid, cached while it does not change."""
        d = self.state
        if not self.loaded or d.grid_bpm <= 0:
            return [], 0
        key = (d.grid_bpm, d.grid_first, d.duration)
        if self._beats is None or self._beats[0] != key:
            times, bar = BeatGrid(d.grid_bpm, d.grid_first, 60.0 / d.grid_bpm).display_beats(d.duration)
            self._beats = (key, times.tolist(), bar)
        return self._beats[1], self._beats[2]

    def sync_target(self, clock: PeerClock | None = None, delay: float = 0.0) -> tuple[float, float] | None:
        """(BPM, place in the beat 0..1) of this deck now - what a deck of ours is synced to - or None without a grid.
        `delay`: how late the partner's sound reaches us (the beat we line up with is the one we hear)."""
        d = self.state
        if not self.loaded or d.grid_bpm <= 0:
            return None
        pos = position_now(d, self.sent_at, time.monotonic() - delay)
        phase = ((pos - d.grid_first) / (60.0 / d.grid_bpm)) % 1.0
        bpm = d.grid_bpm * (d.rate if d.rate > 0 else 1.0)
        return (bpm, phase) if bpm > 0 else None
