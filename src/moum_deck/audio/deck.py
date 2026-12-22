"""A single playback deck: transport, tempo/key-lock, EQ/filter/gain, hot cues, loops,
beat jump, quantize (F-00's deck feature set for stage 1)."""
from __future__ import annotations

import itertools
import math
import threading
import time

from dataclasses import dataclass, field

import numpy as np

from .analysis import BeatGrid
from .decode import LoadedTrack, ENGINE_SAMPLERATE
from .dsp import DeckChain, ThreeBandEQ, SweepFilter, LevelMeter
from .stretch import VariableRateReader

MAX_HOT_CUES = 8
DEFAULT_PITCH_RANGE = 0.08  # +-8%, matches both target controllers' default tempo range
PITCH_RANGES = (0.06, 0.08, 0.10, 0.16, 0.50)  # F-06: switchable tempo range


@dataclass
class HotCue:
    index: int
    position_sec: float
    color: str = "#3B82F6"
    name: str = ""


@dataclass
class LoopRegion:
    start_sec: float
    end_sec: float
    name: str = ""


@dataclass
class DeckState:
    """Snapshot used by the UI thread; avoids the UI reaching into engine internals
    from a different thread than the audio callback."""
    loaded: bool = False
    playing: bool = False
    position_sec: float = 0.0
    duration_sec: float = 0.0
    bpm: float = 0.0
    effective_bpm: float = 0.0
    musical_key: str = ""
    tempo_percent: float = 0.0
    pitch_range: float = DEFAULT_PITCH_RANGE
    keylock: bool = False
    quantize: bool = True
    loop_active: bool = False
    synced: bool = False
    sync_master: str | None = None   # deck id whose BPM this (synced) deck follows; None = not following
    is_sync_master: bool = False     # this deck is the tempo leader that synced decks follow
    grid_edit: bool = False
    grid_offset_ms: float = 0.0      # grid at the playhead vs the analysed grid
    grid_edited: bool = False        # the grid differs from the analysed one
    grid_can_undo: bool = False
    hot_cues: dict = field(default_factory=dict)
    remaining_sec: float = 0.0
    track_title: str = ""


# Ordering stamps for the automatic sync master (who has been playing / loaded the longest)
_STAMPS = itertools.count(1)


def next_stamp() -> int:
    return next(_STAMPS)


class Deck:
    def __init__(self, deck_id: str, samplerate: int = ENGINE_SAMPLERATE):
        self.deck_id = deck_id
        self.samplerate = samplerate

        self.track: LoadedTrack | None = None
        self.reader: VariableRateReader | None = None
        self.beat_grid: BeatGrid | None = None
        self.analysed_grid: BeatGrid | None = None   # the grid as analysed (GRID RESET target)
        self._grid_undo: list[BeatGrid] = []         # grids before the last edits (newest last)
        self._grid_undo_key: str | None = None       # edit kind of the last undo entry (coalescing)
        self._grid_undo_t = 0.0
        self.track_title: str = ""

        self.eq = ThreeBandEQ(samplerate=samplerate)
        self.filter = SweepFilter(samplerate=samplerate)
        self._chain = DeckChain(self.eq, self.filter)    # EQ + filter in one sosfilt call
        self.trim_gain = 1.0       # manual gain knob
        self.auto_gain = 1.0       # computed at analysis time to match loudness across tracks
        self.meter = LevelMeter()

        self._playing = False
        self.play_stamp = 0        # when this deck last started playing (auto sync master order)
        self.load_stamp = 0        # when the current track was loaded
        self.scratching = False
        self._nudge_until = 0.0
        self._scratch_target = 0.0
        self._scratch_rate = 0.0
        self._cue_preview = False
        self._hotcue_preview: int | None = None   # pad held while previewing from a stop
        self.synced = False
        self.sync_master: str | None = None   # deck id this one is phase-locked to
        self.sync_octave = 1.0                # 0.5 / 1 / 2: which octave of the master's tempo
        self._sync_master_bpm = 0.0           # master tempo the deck was last synced to
        self._sync_bend = 1.0                 # tiny rate correction from the phase lock
        self._bend = 0.0                      # current jog pitch bend (smoothed)
        self._jog_last_t = 0.0
        self._auto_scratch = False            # jog search / rewind (not a hand scratch)
        self._auto_scratch_until = 0.0
        self.grid_edit = False                # GRID mode: the jog moves the beat grid
        self.tempo_percent = 0.0   # -1.0..+1.0 fraction of pitch_range
        self.pitch_range = DEFAULT_PITCH_RANGE
        self.keylock = False
        self.quantize = True

        self.hot_cues: dict[int, HotCue] = {}
        self.loop: LoopRegion | None = None
        self.loop_active = False
        self.temp_cue_sec = 0.0

        self.tapped_bpm = 0.0
        self._tap_times: list[float] = []

        self._ended = False
        self.last_silent = True               # the last render() was a stopped deck's silence
        self.dry_block = None                 # the last block as read from the track (tempo / key / loop applied), before GAIN / EQ / FILTER
        # Held by render() and by load()/unload()'s swap of reader/track/grid, so the audio
        # thread never sees a half-loaded deck (decoding happens before load(): the swap
        # itself is a few attribute assignments), and by the scratch / search controls
        # (jog touch comes from HID/MIDI threads) whose state render() also updates.
        # Re-entrant: render() itself ends a finished search with scratch_stop().
        self._swap_lock = threading.RLock()
        self.eq.update()
        self.filter.update()

    @property
    def playing(self) -> bool:
        return self._playing

    @playing.setter
    def playing(self, value: bool):
        if value and not self._playing:
            self.play_stamp = next_stamp()
        self._playing = bool(value)

    @property
    def in_hand(self) -> bool:
        """Playing, or a paused deck the DJ is scratching / jog-searching right now: a modal
        question would get in the way of either."""
        return self.playing or self.scratching or self._auto_scratch

    # ---- loading -----------------------------------------------------
    def load(self, track: LoadedTrack, *, beat_grid: BeatGrid | None = None,
             hot_cues: dict[int, HotCue] | None = None, loop: LoopRegion | None = None,
             track_title: str = "", auto_gain: float = 1.0, analysed_grid: BeatGrid | None = None):
        reader = VariableRateReader(track.samples, track.samplerate)
        # The reader is new for every track: carry the deck's key lock over to it (it
        # used to start unlocked while the KEY LOCK button still showed "on").
        reader.set_keylock(self.keylock)
        with self._swap_lock:
            self.playing = False
            self.scratching = False
            self.loop_active = False
            self.track = track
            self.load_stamp = next_stamp()
            self.reader = reader
            self.beat_grid = beat_grid
            self.analysed_grid = analysed_grid if analysed_grid is not None else beat_grid
            self._grid_undo.clear()
            self._grid_undo_key = None
            self.hot_cues = dict(hot_cues) if hot_cues else {}
            # the previous track's sync state belongs to the previous track (a new grid /
            # tempo): the UI re-syncs the deck afterwards when SYNC was on
            self._reset_sync()
            self.loop = self.fit_loop(loop.start_sec, loop.end_sec, loop.name) if loop is not None else None
            self.auto_gain = auto_gain
            self.track_title = track_title
            self.temp_cue_sec = 0.0
            self._ended = False
            # per-track transient state must not leak into the next track (a held cue /
            # pad preview, a jog bend, a half-finished scratch, grid editing)
            self._cue_preview = False
            self._hotcue_preview = None
            self._nudge_until = 0.0
            self._bend = 0.0
            self._jog_last_t = 0.0
            self._auto_scratch = False
            self._auto_scratch_until = 0.0
            self._scratch_rate = 0.0
            self._scratch_target = 0.0
            self.grid_edit = False
            self._apply_rate()

    def unload(self):
        with self._swap_lock:
            self.playing = False
            self.loop_active = False
            self.scratching = False
            self.track = None
            self.reader = None
            self.beat_grid = None
            self.analysed_grid = None
            self._grid_undo.clear()
            self.hot_cues = {}
            self.loop = None
            self.track_title = ""
            self.temp_cue_sec = 0.0
            self._cue_preview = False
            self._hotcue_preview = None
            self._nudge_until = 0.0
            self._bend = 0.0
            self._auto_scratch = False
            self.grid_edit = False
            self._reset_sync()

    def _reset_sync(self):
        self.synced = False
        self.sync_master = None
        self.sync_octave = 1.0
        self._sync_master_bpm = 0.0
        self._sync_bend = 1.0

    # ---- transport -----------------------------------------------------
    @property
    def position_sec(self) -> float:
        reader = self.reader
        if not reader:
            return 0.0
        return reader.audible_position / self.samplerate

    @property
    def duration_sec(self) -> float:
        return self.track.duration_sec if self.track else 0.0

    @property
    def effective_bpm(self) -> float:
        if not self.beat_grid:
            return 0.0
        return self.beat_grid.bpm * (1.0 + self.tempo_percent * self.pitch_range)

    def play(self):
        if self.track:
            self.playing = True

    def pause(self):
        self.playing = False

    def play_pause_toggle(self):
        if self._cue_preview or self._hotcue_preview is not None:
            # PLAY while holding CUE / a hot cue pad: keep playing after it is released
            self._cue_preview = False
            self._hotcue_preview = None
            if self.playing:
                return
            # (a stale flag on a stopped deck must not swallow the press)
        self.pause() if self.playing else self.play()

    def cue_button_press(self):
        """CDJ-style CUE (press):
        - playing: jump back to the cue point and stop;
        - paused away from the cue point: this position becomes the new cue point, and
          playback previews from it while CUE is held;
        - paused on the cue point: preview from it while CUE is held.
        The old version only ever set the cue point silently while paused, so pressing
        CUE on a stopped deck appeared to do nothing."""
        if not self.reader:
            return
        self._hotcue_preview = None       # previews are mutually exclusive
        if self.playing and not self._cue_preview:
            self.pause()
            self._seek_sec(self.temp_cue_sec)
            return
        if abs(self.position_sec - self.temp_cue_sec) > 0.01:
            self.temp_cue_sec = self._quantize_sec(self.position_sec) if self.quantize else self.position_sec
        self._seek_sec(self.temp_cue_sec)
        self._cue_preview = True
        self.play()

    def cue_button_release(self):
        """CUE released: end a preview by returning to the cue point and stopping - unless
        PLAY was pressed during the preview, in which case playback just continues."""
        if not self._cue_preview:
            return
        self._cue_preview = False
        if self.playing:
            self.pause()
            self._seek_sec(self.temp_cue_sec)

    def _seek_sec(self, sec: float):
        reader = self.reader
        if reader:
            # whole samples: at rate 1 the zero-copy read path can then be used (half a
            # sample is ~11 us, inaudible)
            reader.seek(float(round(max(0.0, sec) * self.samplerate)))

    # ---- tempo / key lock -----------------------------------------------------
    def set_tempo_percent(self, pct: float):
        self.tempo_percent = max(-1.0, min(1.0, pct))
        self.synced = False          # moved by hand -> no longer in sync (SYNC LED off)
        self.sync_master = None
        self.sync_octave = 1.0
        self._sync_bend = 1.0
        self._apply_rate()

    def set_pitch_range(self, range_fraction: float):
        self.pitch_range = range_fraction
        if self.synced:
            # the fader position now means another tempo: re-run sync_to_bpm on the next
            # block (like a grid BPM change) so a synced deck keeps its synced tempo
            self._sync_master_bpm = 0.0
        self._apply_rate()

    def cycle_pitch_range(self):
        idx = PITCH_RANGES.index(self.pitch_range) if self.pitch_range in PITCH_RANGES else 1
        self.set_pitch_range(PITCH_RANGES[(idx + 1) % len(PITCH_RANGES)])

    def set_keylock(self, enabled: bool):
        self.keylock = enabled
        if self.reader:
            self.reader.set_keylock(enabled)

    def set_quantize(self, enabled: bool):
        self.quantize = enabled

    NUDGE_HOLD_SEC = 0.12      # a pitch bend lasts this long after the last jog movement
    NUDGE_LIMIT = 0.08         # never bend by more than +-8%

    def nudge(self, delta_percent: float):
        """Temporary pitch bend by a fixed fraction (on-screen / keyboard use). Wears off
        NUDGE_HOLD_SEC after the last call (checked from the audio callback)."""
        if self.reader:
            bend = max(-self.NUDGE_LIMIT, min(self.NUDGE_LIMIT, delta_percent))
            self.reader.set_rate(self._base_rate() * (1.0 + bend))
            self._nudge_until = time.monotonic() + self.NUDGE_HOLD_SEC

    JOG_BEND_PER_SPEED = 0.04    # 1 platter turn per second (1.8 s/s) -> ~7% faster

    def jog_bend(self, delta_sec: float):
        """Pitch bend from the jog's *speed* (outer ring / untouched top while playing).
        Each jog report carries a small movement; bending by that movement directly (the
        old way) made the speed flicker between reports - heard as the jog "fighting"
        the playback. Speed = movement / time between reports, smoothed."""
        if not self.reader:
            return
        now = time.monotonic()
        dt = min(0.1, max(0.001, now - self._jog_last_t)) if self._jog_last_t else 0.02
        self._jog_last_t = now
        speed = delta_sec / dt
        target = max(-self.NUDGE_LIMIT, min(self.NUDGE_LIMIT, speed * self.JOG_BEND_PER_SPEED))
        self._bend = 0.6 * self._bend + 0.4 * target
        self.reader.set_rate(self._base_rate() * (1.0 + self._bend))
        self._nudge_until = now + self.NUDGE_HOLD_SEC

    def end_nudge(self):
        self._nudge_until = 0.0
        self._bend = 0.0
        self._apply_rate()

    def _base_rate(self) -> float:
        return (1.0 + self.tempo_percent * self.pitch_range) * self._sync_bend

    def _apply_rate(self):
        if self.reader:
            self.reader.set_rate(self._base_rate())

    def unsync(self):
        """SYNC off: stop following the master, keep the current tempo (SYNC LED off)."""
        self.synced = False
        self.sync_master = None
        self.set_sync_bend(1.0)

    def set_sync_bend(self, factor: float):
        """Phase-lock correction (called every audio block by the mixer)."""
        if abs(factor - self._sync_bend) > 1e-7:
            self._sync_bend = factor
            if not self.scratching and not self._nudge_until:
                self._apply_rate()

    # ---- sync -----------------------------------------------------
    def sync_to_bpm(self, target_bpm: float, target_phase_sec: float | None = None,
                    target_period_sec: float | None = None):
        """F-05: match tempo (and, if a target phase is given, beat phase) to another deck.

        Phase alignment moves this deck by the *shortest* beat-phase difference (at most
        half a beat, in this deck's own beats), so it is right even when the two tracks'
        native bpms differ; the mixer's phase lock then keeps it there. The target phase
        is in seconds into the target's beat of length `target_period_sec` (default: this
        deck's own beat length). The chosen half / double-time octave is kept in
        `sync_octave` so the lock compares against the same tempo and phase.
        """
        if not self.beat_grid or self.beat_grid.bpm <= 0 or target_bpm <= 0:
            return
        own = self.beat_grid.bpm
        # half / double time: match whichever octave of the target is nearest (a 70 BPM
        # track syncs to a 140 BPM one at 70, not by trying to double its speed)
        octave = min((0.5, 1.0, 2.0), key=lambda f: abs(target_bpm * f / own - 1.0))
        ratio = target_bpm * octave / own
        needed = abs(ratio - 1.0)
        if needed > self.pitch_range + 1e-9:
            # the tempo fader range can't reach it: widen the range (like Traktor) - the
            # old code clamped here, so "synced" decks ended up at different BPMs
            self.pitch_range = next((r for r in PITCH_RANGES if r + 1e-9 >= needed), PITCH_RANGES[-1])
        pct = (ratio - 1.0) / self.pitch_range if self.pitch_range else 0.0
        master = self.sync_master
        self.set_tempo_percent(pct)
        self.synced = True
        self.sync_master = master
        self.sync_octave = octave
        self._sync_master_bpm = target_bpm
        if target_phase_sec is not None:
            own_period = self.beat_grid.beat_period_sec
            err = self.sync_phase_error((target_phase_sec / (target_period_sec or own_period)) % 1.0)
            self._seek_sec(self.position_sec + err * own_period)

    def _beat_phase_sec(self) -> float:
        if not self.beat_grid or self.beat_grid.beat_period_sec <= 0:
            return 0.0
        period = self.beat_grid.beat_period_sec
        return (self.position_sec - self.beat_grid.first_beat_sec) % period

    def beat_fraction(self) -> float:
        """Where the playhead is within the current beat, 0..1 (audible position)."""
        grid = self.beat_grid
        if not grid or grid.beat_period_sec <= 0:
            return 0.0
        return self._beat_phase_sec() / grid.beat_period_sec

    def sync_phase_error(self, master_fraction: float) -> float:
        """Phase error against a master that is at `master_fraction` of its beat, in this
        deck's beats, wrapped to the nearest alignment (+-0.5 beat; +-0.25 at half time,
        where only every other master beat lines up with one of ours)."""
        octave = self.sync_octave
        period = min(1.0, octave)
        return (octave * master_fraction - self.beat_fraction() + period / 2) % period - period / 2

    # ---- quantize helper -----------------------------------------------------
    def _quantize_sec(self, sec: float) -> float:
        if not self.quantize or not self.beat_grid or self.beat_grid.beat_period_sec <= 0:
            return sec
        period = self.beat_grid.beat_period_sec
        n = round((sec - self.beat_grid.first_beat_sec) / period)
        snapped = self.beat_grid.first_beat_sec + n * period
        # the nearest beat can lie just before the start / after the end of the track (a
        # cue or loop point there is unreachable and was saved as a negative position)
        return max(0.0, min(snapped, self.duration_sec)) if self.track else snapped

    MIN_LOOP_SEC = 0.01

    def fit_loop(self, start: float, end: float, name: str = "") -> LoopRegion:
        """A loop region inside the track: at least MIN_LOOP_SEC long, never reaching past
        the end (a loop whose end is beyond the track can never wrap, so playback ran off
        the end and the deck kept "playing" silence). A loop that does not fit is moved
        back so that it keeps its length."""
        dur = self.duration_sec
        length = max(self.MIN_LOOP_SEC, end - start)
        start = max(0.0, start)
        if dur > 0:
            length = min(length, dur)
            start = min(start, dur - length)
        return LoopRegion(start_sec=start, end_sec=start + length, name=name)

    # ---- hot cues (F-07) -----------------------------------------------------
    # hot cue colours by pad number (1-8), the same palette the UI uses
    HOTCUE_COLORS = ["#ff6a1a", "#2f6bff", "#f2c300", "#e8453c", "#2bb673", "#8a5cf6", "#141312", "#ff9ec2"]

    def set_hot_cue(self, index: int, color: str | None = None, name: str = ""):
        """`index` is the pad number, 1-8."""
        if not self.reader or not 1 <= index <= MAX_HOT_CUES:
            return
        pos = self._quantize_sec(self.position_sec) if self.quantize else self.position_sec
        if color is None:
            color = self.HOTCUE_COLORS[(index - 1) % len(self.HOTCUE_COLORS)]
        self.hot_cues[index] = HotCue(index=index, position_sec=pos, color=color, name=name)

    def trigger_hot_cue(self, index: int):
        """Hot cue pad pressed (CDJ / Traktor behaviour):
        - playing: jump to the cue and keep playing;
        - stopped: play from the cue only while the pad is held (hot_cue_release goes
          back to the cue and stops), unless PLAY is pressed meanwhile."""
        cue = self.hot_cues.get(index)
        if not cue:
            return
        if self.playing and not self._cue_preview and self._hotcue_preview is None:
            self._seek_sec(cue.position_sec)
            return
        self._seek_sec(cue.position_sec)
        self._cue_preview = False         # previews are mutually exclusive
        self._hotcue_preview = index
        self.play()

    def hot_cue_release(self, index: int):
        """Hot cue pad released: ends a preview started from a stopped deck."""
        if self._hotcue_preview != index:
            return
        self._hotcue_preview = None
        cue = self.hot_cues.get(index)
        if self.playing:
            self.pause()
        if cue:
            self._seek_sec(cue.position_sec)

    def delete_hot_cue(self, index: int):
        self.hot_cues.pop(index, None)

    # ---- hot cue editing with the mouse (pads' menu / waveform markers) ------------------
    def first_free_hot_cue(self) -> int | None:
        return next((i for i in range(1, MAX_HOT_CUES + 1) if i not in self.hot_cues), None)

    def _cue_time(self, sec: float, snap: bool) -> float:
        dur = self.track.duration_sec if self.track is not None else 0.0
        sec = min(max(0.0, float(sec)), dur) if dur > 0 else max(0.0, float(sec))
        g = self.beat_grid
        if not snap or not g or g.beat_period_sec <= 0:
            return sec
        snapped = g.first_beat_sec + round((sec - g.first_beat_sec) / g.beat_period_sec) * g.beat_period_sec
        return min(max(0.0, snapped), dur) if dur > 0 else max(0.0, snapped)

    def set_hot_cue_at(self, index: int, sec: float, snap: bool = False, color: str | None = None,
                       name: str = "") -> bool:
        """Put hot cue `index` (1-8) at `sec` (e.g. double-click on the waveform). `snap`
        rounds to the beat grid like quantize does."""
        if not self.reader or not 1 <= index <= MAX_HOT_CUES:
            return False
        if color is None:
            old = self.hot_cues.get(index)
            color = old.color if old else self.HOTCUE_COLORS[(index - 1) % len(self.HOTCUE_COLORS)]
        self.hot_cues[index] = HotCue(index=index, position_sec=self._cue_time(sec, snap), color=color, name=name)
        return True

    def move_hot_cue(self, index: int, sec: float, snap: bool = False) -> bool:
        """Drag a cue marker: keep its colour and name, change only the position."""
        cue = self.hot_cues.get(index)
        if cue is None:
            return False
        self.hot_cues[index] = HotCue(index=index, position_sec=self._cue_time(sec, snap),
                                      color=cue.color, name=cue.name)
        return True

    def rename_hot_cue(self, index: int, name: str) -> bool:
        cue = self.hot_cues.get(index)
        if cue is None:
            return False
        self.hot_cues[index] = HotCue(index=index, position_sec=cue.position_sec, color=cue.color,
                                      name=(name or "").strip()[:40])
        return True

    def recolor_hot_cue(self, index: int, color: str) -> bool:
        cue = self.hot_cues.get(index)
        if cue is None or not color:
            return False
        self.hot_cues[index] = HotCue(index=index, position_sec=cue.position_sec, color=color, name=cue.name)
        return True

    # ---- loops (F-08) -----------------------------------------------------
    def set_loop_beats(self, n_beats: float):
        if not self.reader or not self.beat_grid or self.beat_grid.beat_period_sec <= 0 or not n_beats > 0:
            return
        start = self._quantize_sec(self.position_sec)
        end = start + n_beats * self.beat_grid.beat_period_sec
        self.loop = self.fit_loop(start, end)
        self.loop_active = True

    def loop_in(self):
        if not self.reader:
            return
        start = self._quantize_sec(self.position_sec)
        # Reuse the previous loop's end point only if it's still ahead of the new start -
        # otherwise (e.g. loop_in() pressed again after playback moved past the old loop's
        # end) this would construct start_sec >= end_sec, which _read_with_loop's
        # boundary-seeking loop can spin on forever (see DEC-18).
        end = self.loop.end_sec if self.loop and self.loop.end_sec > start else start + 1.0
        self.loop = self.fit_loop(start, end)

    def loop_out(self):
        if self.loop and self.reader:
            self.loop = self.fit_loop(self.loop.start_sec, self._quantize_sec(self.position_sec), self.loop.name)
            self.loop_active = True

    def loop_toggle(self):
        if self.loop:
            self.loop_active = not self.loop_active

    def _loop_length_limits(self) -> tuple[float, float]:
        """Shortest (1/32 beat) and longest (to the end of the track) loop length."""
        period = self.beat_grid.beat_period_sec if self.beat_grid and self.beat_grid.beat_period_sec > 0 else 0.5
        shortest = period / 32
        longest = max(shortest, self.duration_sec - (self.loop.start_sec if self.loop else 0.0))
        return shortest, longest

    def loop_halve(self):
        loop = self.loop
        if loop:
            shortest, longest = self._loop_length_limits()
            length = max(shortest, min(longest, (loop.end_sec - loop.start_sec) / 2))
            self.loop = self.fit_loop(loop.start_sec, loop.start_sec + length, loop.name)

    def loop_double(self):
        loop = self.loop
        if loop:
            shortest, longest = self._loop_length_limits()
            length = max(shortest, min(longest, (loop.end_sec - loop.start_sec) * 2))
            self.loop = self.fit_loop(loop.start_sec, loop.start_sec + length, loop.name)

    # ---- manual BPM / grid correction & tap tempo (F-06, F-09) -----------------------
    def record_tap(self, now: float, max_gap_sec: float = 2.0, window: int = 8) -> float:
        """Feed a wall-clock timestamp (seconds) each time the tap control fires;
        returns the current tapped-tempo estimate (F-06's on-screen tap BPM)."""
        if self._tap_times and now - self._tap_times[-1] > max_gap_sec:
            self._tap_times.clear()
        self._tap_times.append(now)
        self._tap_times = self._tap_times[-window:]
        if len(self._tap_times) < 2:
            self.tapped_bpm = 0.0
            return self.tapped_bpm
        intervals = np.diff(self._tap_times)
        avg = float(np.mean(intervals))
        self.tapped_bpm = round(60.0 / avg, 1) if avg > 0 else 0.0
        return self.tapped_bpm

    def set_manual_bpm(self, bpm: float):
        """F-09: manual beat-grid correction when auto-analysis is off."""
        if bpm <= 0 or self.track is None:
            return
        first_beat = self.beat_grid.first_beat_sec if self.beat_grid else 0.0
        self.beat_grid = BeatGrid(bpm=bpm, first_beat_sec=first_beat, beat_period_sec=60.0 / bpm)
        self._grid_bpm_changed()

    def set_manual_first_beat(self, sec: float):
        if self.track is None:
            return
        if not self.beat_grid:
            self.beat_grid = BeatGrid(bpm=120.0, first_beat_sec=sec, beat_period_sec=0.5)
        else:
            self.beat_grid.first_beat_sec = sec

    # ---- grid editor (GRID mode) -----------------------------------------------------
    GRID_UNDO_DEPTH = 32
    GRID_COALESCE_SEC = 0.8     # a burst of the same kind of edit (jog turn, repeated clicks) = one undo step
    GRID_BPM_RANGE = (40.0, 300.0)

    @staticmethod
    def _wrap_first(first: float, period: float) -> float:
        """First beat folded into [0, one bar): whole bars are a no-op for the grid, so
        the bar phase (which beat is the 1) survives, but the value stays small."""
        bar = 4.0 * period
        return first % bar if bar > 0 else first

    def _commit_grid(self, new: BeatGrid, key: str | None):
        """Install an edited grid, remembering the old one for undo (edits of the same
        `key` in quick succession share one undo step)."""
        now = time.monotonic()
        old = self.beat_grid
        if old is not None and not (key is not None and key == self._grid_undo_key
                                    and now - self._grid_undo_t < self.GRID_COALESCE_SEC and self._grid_undo):
            self._grid_undo.append(old)
            del self._grid_undo[:-self.GRID_UNDO_DEPTH]
        self._grid_undo_key = key
        self._grid_undo_t = now
        self.beat_grid = new
        if old is None or abs(old.bpm - new.bpm) > 1e-9:
            self._grid_bpm_changed()

    def _grid_bpm_changed(self):
        """The grid's BPM changed: a synced deck must re-run sync_to_bpm (octave, tempo) on
        the next block - the remembered master tempo / octave belong to the old grid."""
        self._sync_master_bpm = 0.0
        self._apply_rate()

    def _nearest_beat(self, sec: float, g: BeatGrid) -> tuple[int, float]:
        n = round((sec - g.first_beat_sec) / g.beat_period_sec)
        return n, g.first_beat_sec + n * g.beat_period_sec

    def nudge_grid(self, delta_sec: float):
        """Shift the whole beat grid earlier/later without changing bpm (fine alignment)."""
        with self._swap_lock:
            g = self.beat_grid
            if g and g.beat_period_sec > 0 and delta_sec:
                self._commit_grid(BeatGrid(bpm=g.bpm, first_beat_sec=self._wrap_first(g.first_beat_sec + delta_sec, g.beat_period_sec),
                                           beat_period_sec=g.beat_period_sec), "shift")

    def shift_grid_ms(self, ms: float):
        """Grid editor's < / > buttons: slide the grid by `ms` milliseconds."""
        self.nudge_grid(ms / 1000.0)

    def set_downbeat_here(self):
        """Put a bar line (beat 1) exactly at the audible playhead, keeping the BPM: the
        grid slides so the nearest beat lands on the playhead (Traktor's SET)."""
        with self._swap_lock:
            g = self.beat_grid
            if not self.reader or not g or g.beat_period_sec <= 0:
                return
            self._commit_grid(BeatGrid(bpm=g.bpm, first_beat_sec=self._wrap_first(self.position_sec, g.beat_period_sec),
                                       beat_period_sec=g.beat_period_sec), None)

    def adjust_bpm(self, delta_bpm: float):
        """Fine-tune the grid's BPM, keeping the beat nearest the playhead where it is (so
        the grid under the current position stays put while the rest stretches)."""
        with self._swap_lock:
            g = self.beat_grid
            if not g or g.beat_period_sec <= 0:
                return
            self._rescale(max(self.GRID_BPM_RANGE[0], min(self.GRID_BPM_RANGE[1], g.bpm + delta_bpm)), "bpm")

    def scale_bpm(self, factor: float):
        """x2 / /2 (the analyser picked the wrong octave): the BPM is multiplied, the beat
        at the playhead stays where it is."""
        with self._swap_lock:
            g = self.beat_grid
            if not g or g.beat_period_sec <= 0 or factor <= 0:
                return
            new_bpm = g.bpm * factor
            if not self.GRID_BPM_RANGE[0] <= new_bpm <= self.GRID_BPM_RANGE[1]:
                return
            self._rescale(new_bpm, None)

    def _rescale(self, new_bpm: float, key: str | None):
        g = self.beat_grid
        _n, anchor = self._nearest_beat(self.position_sec, g)
        new_bpm = round(new_bpm, 3)
        period = 60.0 / new_bpm
        self._commit_grid(BeatGrid(bpm=new_bpm, first_beat_sec=self._wrap_first(anchor, period),
                                   beat_period_sec=period), key)

    def grid_edited(self) -> bool:
        a, g = self.analysed_grid, self.beat_grid
        if a is None or g is None:
            return False
        return abs(a.bpm - g.bpm) > 1e-6 or abs(a.first_beat_sec - g.first_beat_sec) > 1e-6

    def grid_offset_ms(self) -> float:
        """How far (ms) the grid at the playhead sits from the analysed grid there."""
        a, g = self.analysed_grid, self.beat_grid
        if a is None or g is None or g.beat_period_sec <= 0 or a.beat_period_sec <= 0 or not self.reader:
            return 0.0
        _n, b = self._nearest_beat(self.position_sec, g)
        _m, ab = self._nearest_beat(b, a)
        return (b - ab) * 1000.0

    def can_undo_grid(self) -> bool:
        return bool(self._grid_undo)

    def undo_grid(self):
        """Take back the last grid edit (a burst of jog / click edits counts as one)."""
        with self._swap_lock:
            if self._grid_undo:
                old = self.beat_grid
                self.beat_grid = self._grid_undo.pop()
                self._grid_undo_key = None
                if old is None or abs(old.bpm - self.beat_grid.bpm) > 1e-9:
                    self._grid_bpm_changed()

    def reset_grid(self):
        """Back to the grid as analysed for this track (undoable)."""
        with self._swap_lock:
            a = self.analysed_grid
            if a is not None and self.grid_edited():
                self._commit_grid(BeatGrid(bpm=a.bpm, first_beat_sec=a.first_beat_sec, beat_period_sec=a.beat_period_sec), None)

    def apply_analysed_grid(self, grid: BeatGrid):
        """A fresh analysis result: it becomes both the grid and the reset target."""
        with self._swap_lock:
            if self.track is None:           # a late analysis result for a track that is gone
                return
            if self.beat_grid is not None:
                self._commit_grid(grid, None)
            else:
                self.beat_grid = grid
                self._grid_bpm_changed()
            self.analysed_grid = grid

    def beatjump(self, n_beats: float):
        if not self.beat_grid or self.beat_grid.beat_period_sec <= 0:
            self._seek_sec(self.position_sec + n_beats * 0.5)
            return
        # A jump of whole beats keeps the beat phase as it is - quantizing the target to
        # the beat start would drop a 0.3-beat offset and pull a synced deck off the grid.
        self._seek_sec(self.position_sec + n_beats * self.beat_grid.beat_period_sec)

    # ---- scratch / jog (F-00 jog: scratch and pitch-bend) -----------------------------------------------------
    def seek_by(self, delta_sec: float):
        """Move the playhead by `delta_sec` (jog search / rewind), clamped to the track."""
        if self.reader and self.track is not None:
            target = max(0.0, min(self.duration_sec, self.position_sec + delta_sec))
            if self.scratching:
                self._scratch_target = target * self.samplerate
            self._seek_sec(target)

    # ---- scratch (vinyl model) -----------------------------------------------------
    # Touching the jog top holds the "record": the sound follows the hand. Jog movement
    # moves a target position; each audio block glides the playback speed towards
    # whatever speed reaches that target (backwards included), so a still hand = silence
    # and a moving hand = the scratch sound. Works on a paused deck too. (The previous
    # version kept playing at normal speed and just seeked by each jog delta - no
    # scratch sound at all, only clicks.)
    SCRATCH_MAX_RATE = 8.0
    # Search / rewind sounds like other DJ software's vinyl mode: plain varispeed of the
    # record (pitch follows the speed), no filtering. What made it harsh was speed, not
    # tone: up to 12x chipmunk and a speed that jittered with every jog report. Now the
    # speed is capped lower and follows the jog smoothly (platter inertia).
    SEARCH_MAX_RATE = 6.0

    SEARCH_RELEASE_SEC = 0.15
    SEARCH_SPINDOWN_SEC = 0.25   # after the jog stops, the search slows down like a record
    SEARCH_SPINDOWN_DECEL = 3.0  # plus a constant brake (rate units per second)
    SEARCH_CATCHUP_SEC = 0.05    # the speed aims to reach the jog position in this time
    SEARCH_SMOOTH_SEC = 0.03     # platter inertia: speed changes with this time constant
    SEARCH_GAIN_EXP = 0.25       # slight level trim above 1x (4x: -3 dB, 6x: -3.9 dB)
    SEARCH_MIN_GAIN = 0.6

    def _search_gain(self, rate: float) -> float:
        r = abs(rate)
        return 1.0 if r <= 1.0 else max(self.SEARCH_MIN_GAIN, r ** -self.SEARCH_GAIN_EXP)

    def _search_tone(self, out: np.ndarray, rate0: float, rate1: float) -> np.ndarray:
        """Slight speed-dependent level trim for auto-scratch search (ramped, no zipper)."""
        g0, g1 = self._search_gain(rate0), self._search_gain(rate1)
        if g0 == 1.0 and g1 == 1.0:
            return out
        ramp = np.linspace(g0, g1, len(out), dtype=np.float32)[:, None]
        return (out * ramp).astype(np.float32)

    def search(self, delta_sec: float, factor: float = 1.0):
        """Jog search / rewind: moves through the track *audibly and continuously* (like
        spinning a record) instead of jumping - the old seek-per-report was choppy.
        Implemented as a scratch that releases itself once the jog stops."""
        with self._swap_lock:
            if not self.reader:
                return
            if not self.scratching:
                self.scratch_start()
                self._auto_scratch = True
                if self.playing:
                    # a playing deck keeps moving at its own speed into the search (it
                    # used to stop dead and then follow only the jog)
                    self._scratch_rate = self._base_rate()
            self._scratch_target += delta_sec * factor * self.samplerate
            self._scratch_target = max(0.0, min(float(len(self.track.samples)), self._scratch_target))
            self._auto_scratch_until = time.monotonic() + self.SEARCH_RELEASE_SEC

    def scratch_start(self):
        with self._swap_lock:
            self._auto_scratch = False
            self.scratching = True
            reader = self.reader
            if reader:
                heard = reader.audible_position       # key lock: the playhead runs ahead of it
                if heard != reader.position:
                    reader.seek(heard)
                self._scratch_target = reader.position
            self._scratch_rate = 0.0

    def scratch_move(self, delta_sec: float):
        """Jog rotation while touched, in seconds of audio (one platter turn ~ 1.8 s)."""
        with self._swap_lock:
            if self.reader:
                if not self.scratching:
                    self.scratch_start()
                self._scratch_target += delta_sec * self.samplerate
                self._scratch_target = max(0.0, min(float(len(self.track.samples)), self._scratch_target))

    def scratch_stop(self):
        with self._swap_lock:
            self._auto_scratch = False
            self.scratching = False
            self._scratch_rate = 0.0
            if self.reader:
                self.reader.seek(self.reader.position)   # restart WSOLA cleanly after the scratch
            self._apply_rate()

    def _render_scratch(self, num_frames: int) -> np.ndarray:
        pos = self.reader.position
        if self._auto_scratch and time.monotonic() > self._auto_scratch_until:
            # jog let go: the search slows down like a spinning record instead of ending
            # abruptly. A rewind (or any search on a stopped deck) winds down to a
            # standstill first; a playing deck then starts again at once, like the motor
            # taking over. A fast-forward on a playing deck just slows to normal speed.
            base = self._base_rate() if self.playing else 0.0
            rate = self._scratch_rate
            if self.playing and rate >= 0:
                end = base
            else:
                end = 0.0
            dt = num_frames / self.samplerate
            k = math.exp(-dt / self.SEARCH_SPINDOWN_SEC)
            new_rate = end + (rate - end) * k
            step = self.SEARCH_SPINDOWN_DECEL * dt       # constant brake: no endless slow tail
            if abs(new_rate - end) <= step:
                new_rate = end
            else:
                new_rate -= step if new_rate > end else -step
            if new_rate == end and self.playing and end != base:
                new_rate = base                          # stopped: motor restarts playback
            out = self._search_tone(self.reader.read_ramp(rate, new_rate, num_frames), rate, new_rate)
            self._scratch_rate = new_rate
            self._scratch_target = self.reader.position
            if new_rate == base:
                self.scratch_stop()
            return out
        if self._auto_scratch and self.playing:
            # searching on a playing deck: the target moves on at the deck's own speed
            # while the jog adds to it
            self._scratch_target = min(float(len(self.track.samples)),
                                       self._scratch_target + self._base_rate() * num_frames)
        if self._auto_scratch:
            # search: reach the jog position over a short time with platter inertia, so
            # the speed (and pitch) glides instead of jumping with every jog report
            catch = max(num_frames, self.SEARCH_CATCHUP_SEC * self.samplerate)
            own = self._base_rate() if self.playing else 0.0      # a playing deck keeps its speed
            desired = own + (self._scratch_target - pos - own * num_frames) / catch
            glide = 1.0 - math.exp(-num_frames / (self.SEARCH_SMOOTH_SEC * self.samplerate))
        else:
            desired = (self._scratch_target - pos) / max(1, num_frames)
            glide = 0.5                          # smooth the hand: half way each block
        limit = self.SEARCH_MAX_RATE if self._auto_scratch else self.SCRATCH_MAX_RATE
        desired = max(-limit, min(limit, desired))
        new_rate = self._scratch_rate + (desired - self._scratch_rate) * glide
        out = self.reader.read_ramp(self._scratch_rate, new_rate, num_frames)
        if self._auto_scratch:
            out = self._search_tone(out, self._scratch_rate, new_rate)
        self._scratch_rate = new_rate
        return out

    # ---- rendering (called from the audio callback; must stay allocation-light) --------
    def render(self, num_frames: int) -> np.ndarray:
        # load()/unload() swap the reader/track under this lock, so a block never sees a
        # half-loaded deck; nothing slow (decoding) ever happens while it is held
        with self._swap_lock:
            return self._render(num_frames)

    def _render(self, num_frames: int) -> np.ndarray:
        reader = self.reader
        if not reader or (not self.playing and not self.scratching):
            self.meter.decay(num_frames, self.samplerate)      # a stopped deck's meter falls
            self.last_silent = True
            self.dry_block = None
            return np.zeros((num_frames, 2), dtype=np.float32)
        self.last_silent = False
        if self._nudge_until and time.monotonic() > self._nudge_until:
            self.end_nudge()

        raw = self._render_scratch(num_frames) if self.scratching else self._read_with_loop(num_frames)
        self.dry_block = raw                      # a reference only: read in the same tick by the deck-file recorder

        if reader.audible_position >= len(self.track.samples) and not self.loop_active:
            self.playing = False
            self._ended = True

        chain = self._chain
        if chain.eq is not self.eq or chain.filter is not self.filter:
            chain = self._chain = DeckChain(self.eq, self.filter)
        block = chain.process(raw)                # float64, fresh array
        out = np.empty(block.shape, dtype=np.float32)
        np.multiply(block, self.trim_gain * self.auto_gain, out=out, casting="same_kind")
        self.meter.update(out, self.samplerate)
        return out

    def _read_with_loop(self, num_frames: int) -> np.ndarray:
        reader = self.reader
        loop = self.loop          # read once: the UI thread may replace / clear it meanwhile
        if not self.loop_active or not loop or loop.end_sec <= loop.start_sec:
            # The second condition is a last-resort safety net, not expected in normal
            # operation (loop_in/loop_out/set_loop_beats all keep end_sec > start_sec) -
            # but the non-keylock branch below has its own while loop that can spin
            # forever on an invalid (start >= end) region, which would hang the
            # real-time audio callback thread. Never let that happen (DEC-18).
            return reader.read(num_frames)
        start_sec, end_sec = loop.start_sec, loop.end_sec
        if end_sec > self.duration_sec:
            # a loop reaching past the track end (loaded from the library / older versions)
            # could never wrap: play on as if it ended with the track
            end_sec = self.duration_sec
            if end_sec <= start_sec:
                return reader.read(num_frames)

        if self.keylock:
            # Approximate: WSOLA's internal FIFO makes a sample-accurate mid-block split
            # impractical, so we read the full block and snap back afterwards if the loop
            # end was crossed. Worst case this repeats up to one block of audio at the
            # loop boundary (a few ms at typical buffer sizes) - see README known limits.
            out = reader.read(num_frames)
            if reader.audible_position / self.samplerate >= end_sec:
                self._seek_sec(start_sec)
            return out

        out = np.zeros((num_frames, 2), dtype=np.float32)
        filled = 0
        rate = reader.rate if reader.rate else 1.0
        loop_end_sample = end_sec * self.samplerate
        for _ in range(256):      # hard cap: never spin in the realtime callback
            if filled >= num_frames:
                break
            remaining_frames = num_frames - filled
            frames_to_boundary = (loop_end_sample - reader.position) / rate
            if frames_to_boundary <= 0:
                self._seek_sec(start_sec)
                continue
            take = min(remaining_frames, max(1, int(math.floor(frames_to_boundary))))
            out[filled:filled + take] = reader.read_direct(take)
            filled += take
            if take >= frames_to_boundary - 1 and filled < num_frames:
                self._seek_sec(start_sec)
        return out

    # ---- UI snapshot -----------------------------------------------------
    def snapshot(self) -> DeckState:
        remaining = max(0.0, self.duration_sec - self.position_sec) if self.track else 0.0
        return DeckState(
            loaded=self.track is not None,
            playing=self.playing,
            position_sec=self.position_sec,
            duration_sec=self.duration_sec,
            bpm=self.beat_grid.bpm if self.beat_grid else 0.0,
            effective_bpm=self.effective_bpm,
            tempo_percent=self.tempo_percent,
            pitch_range=self.pitch_range,
            keylock=self.keylock,
            quantize=self.quantize,
            loop_active=self.loop_active,
            synced=getattr(self, "synced", False),
            sync_master=self.sync_master if getattr(self, "synced", False) else None,
            grid_edit=getattr(self, "grid_edit", False),
            grid_offset_ms=self.grid_offset_ms(),
            grid_edited=self.grid_edited(),
            grid_can_undo=self.can_undo_grid(),
            hot_cues={i: c for i, c in self.hot_cues.items()},
            remaining_sec=remaining,
            track_title=self.track_title,
        )
