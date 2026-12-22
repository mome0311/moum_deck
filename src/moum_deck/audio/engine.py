"""Mixer + realtime audio engine: crossfader, master bus, per-controller headphone
cue bus, output device streaming (F-02, F-03, F-04, F-12, F-13, F-17, F-19).

Threading model (see docs/PJ_moum_deck_04_ARCHITECTURE.md and README known limitations):
- All 4 decks are rendered exactly once per engine "tick", driven by the callback of
  whichever physical audio device is currently carrying the master signal (F-04). That
  keeps deck state mutation single-threaded and gives the master bus zero extra latency.
- A second, independently-clocked audio interface (present only in 2-controller mode)
  gets its own headphone cue mix via a small thread-safe ring buffer fed by the primary
  callback. Two independent consumer-grade USB audio interfaces do not share a hardware
  clock, so a slow (sub-audible, <<1 sample/sec at typical crystal tolerances) drift
  between the two is an inherent limitation of this hardware combination, not a bug;
  ★VERIFY on real hardware over a full 1-hour set (F-21).
"""
from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import dataclass, field
from enum import Enum

import numpy as np
import sounddevice as sd

from .deck import Deck, next_stamp
from .decode import ENGINE_SAMPLERATE
from .dsp import LIMITER_CEILING, DeckChain, LevelMeter, SweepFilter, ThreeBandEQ
from .drift_ring import DriftRing
from .recorder import Recorder
from .stems import StemRecorder

DEFAULT_BLOCK_SIZE = 512
CLOSE_RECORDING_WAIT_SEC = 60.0  # closing the app: how long to let a slow disk finish a recording

logger = logging.getLogger(__name__)


class CrossfaderCurve(Enum):
    SMOOTH = "smooth"
    LINEAR = "linear"
    SHARP = "sharp"


class XfaderAssign(Enum):
    A = "A"
    B = "B"
    THRU = "thru"  # unaffected by crossfader position


@dataclass
class ChannelStrip:
    deck: Deck
    volume: float = 0.8            # channel fader, 0..1
    xfader_assign: XfaderAssign = XfaderAssign.THRU
    cue_controllers: set[str] = field(default_factory=set)  # which controllers PFL this
    # Each physical controller has its own crossfader affecting only its own 2 decks
    # (F-03: "each controller's mixer operations affect only its own 2 decks"), so the
    # crossfader position is looked up per pair_id (set to the owning controller_id by
    # ControllerSession), not shared globally across all channels.
    pair_id: str = "default"


@dataclass
class CueBusSettings:
    controller_id: str
    volume: float = 0.8            # headphone volume
    mix: float = 0.5               # 0 = cue only, 1 = master only (F-13)


def crossfader_gain(position: float, side: XfaderAssign, curve: CrossfaderCurve) -> float:
    """position in [-1, 1] (full A .. full B). Returns linear gain for this channel."""
    if side is XfaderAssign.THRU:
        return 1.0
    p = max(-1.0, min(1.0, position))
    t = (p + 1.0) / 2.0  # 0 at full-A, 1 at full-B
    # u: 1.0 when this channel's side is fully selected, 0.0 when fully faded out
    u = (1.0 - t) if side is XfaderAssign.A else t
    if curve is CrossfaderCurve.LINEAR:
        return u
    if curve is CrossfaderCurve.SHARP:
        return 0.0 if u < 0.5 else 1.0
    # SMOOTH: equal-power-ish curve, gentle center blend
    return math.sin(u * math.pi / 2) ** 2


class RingBuffer:
    """Thread-safe stereo float32 FIFO used to hand a secondary output device its cue
    mix, produced on the primary engine-tick thread. Read underrun returns silence
    (padding), write overflow drops the oldest samples (bounded latency growth).

    A preallocated circular buffer (no per-block concatenate). With `target_frames` the
    consumer also keeps the fill near that target: whatever piled up between the ring's
    creation and the consumer stream's start - or through clock drift between two
    independently clocked devices - is dropped in read() instead of being heard as up to
    a second of permanent monitor delay."""

    def __init__(self, capacity_frames: int, target_frames: int | None = None):
        self._capacity = capacity_frames
        self._target = target_frames
        self._data = np.zeros((capacity_frames, 2), dtype=np.float32)
        self._head = 0       # index of the oldest frame
        self._count = 0
        self._primed = target_frames is None   # pre-roll done: with a target, silence until it is reached
        self._lock = threading.Lock()

    def write(self, block: np.ndarray):
        with self._lock:
            cap = self._capacity
            if block.shape[0] >= cap:
                block = block[-cap:]
            n = block.shape[0]
            overflow = self._count + n - cap
            if overflow > 0:                 # drop the oldest
                self._head = (self._head + overflow) % cap
                self._count -= overflow
            tail = (self._head + self._count) % cap
            first = min(n, cap - tail)
            self._data[tail:tail + first] = block[:first]
            if first < n:
                self._data[:n - first] = block[first:]
            self._count += n

    def read(self, n: int) -> np.ndarray:
        with self._lock:
            cap = self._capacity
            if not self._primed:
                if self._count < self._target:
                    return np.zeros((n, 2), dtype=np.float32)    # pre-roll: fill up first
                self._primed = True
            if self._target is not None and self._count > 2 * self._target + n:
                drop = self._count - self._target - n    # keep ~target frames after this read
                self._head = (self._head + drop) % cap
                self._count -= drop
            take = min(n, self._count)
            if take < n and self._target is not None:
                self._primed = False         # underrun: rebuild the cushion before playing on
            out = np.zeros((n, 2), dtype=np.float32)
            if take:
                first = min(take, cap - self._head)
                out[:first] = self._data[self._head:self._head + first]
                if first < take:
                    out[first:take] = self._data[:take - first]
                self._head = (self._head + take) % cap
                self._count -= take
            return out

    def clear(self):
        with self._lock:
            self._head = 0
            self._count = 0
            self._primed = self._target is None

    def level_frames(self) -> int:
        with self._lock:
            return self._count


class RemoteDeck:
    """The partner PC's deck (or its master, from an older partner) as one more mixer channel: it has the
    same GAIN / 3-band EQ / FILTER as one of our decks (and the Mixer gives it the same fader, crossfader
    assignment, CUE and FX), but no transport - what it plays is whatever arrives from the network."""

    def __init__(self, channel: int, samplerate: int):
        self.channel = channel                  # partner/audio.py: 0 = the partner's master, 1..4 = its decks
        self.samplerate = samplerate
        self.eq = ThreeBandEQ(samplerate=samplerate)
        self.filter = SweepFilter(samplerate=samplerate)
        self.eq.update()
        self.filter.update()
        self._chain = DeckChain(self.eq, self.filter)
        self.trim_gain = 1.0                    # the GAIN knob
        self.meter = LevelMeter()
        self.last_silent = True

    def render(self, source, num_frames: int) -> np.ndarray:
        """`source`: the channel's JitterBuffer (None / not live: silence)."""
        if source is None or not source.is_live():
            self.meter.decay(num_frames, self.samplerate)
            self.last_silent = True
            return np.zeros((num_frames, 2), dtype=np.float32)
        self.last_silent = False
        chain = self._chain
        if chain.eq is not self.eq or chain.filter is not self.filter:
            chain = self._chain = DeckChain(self.eq, self.filter)
        block = chain.process(source.read(num_frames))
        out = np.empty(block.shape, dtype=np.float32)
        np.multiply(block, self.trim_gain, out=out, casting="same_kind")
        self.meter.update(out, self.samplerate)
        return out


def remote_id(channel: int) -> str:
    """The mixer's id of a partner channel: "P1".."P4" (its decks), "P0" (an older partner's master)."""
    return "P%d" % channel


class Mixer:
    """Pure signal-processing core: no device/IO knowledge, fully testable headless."""

    def __init__(self, deck_ids: list[str], samplerate: int = ENGINE_SAMPLERATE):
        self.samplerate = samplerate
        self.decks: dict[str, Deck] = {d: Deck(d, samplerate=samplerate) for d in deck_ids}
        self.channels: dict[str, ChannelStrip] = {d: ChannelStrip(deck=self.decks[d]) for d in deck_ids}
        self.crossfader_positions: dict[str, float] = {}  # pair_id -> position, default 0.0 (center)
        self.crossfader_curve = CrossfaderCurve.SMOOTH
        # The partner PC's audio (partner/audio.py: PartnerAudio): each of the partner's decks is a channel of
        # its own ("P1".."P4"; "P0" for an older partner's master), added by add_remote_channel() when its
        # first packet arrives. `remote` is anything with jitter_for(channel) -> a buffer with is_live()/read(n).
        self.remote = None
        self.suspended: frozenset[str] = frozenset()          # our decks the partner's decks stand in for (3, 4): silent
        self.remote_channels: dict[str, ChannelStrip] = {}    # replaced as a whole, never changed (the audio thread reads it)
        self.deck_blocks: dict[int, np.ndarray] = {}          # the latest block of each of our decks (pre-fader), by number
        self.deck_live: dict[int, bool] = {}
        self.deck_out_sink = None              # Engine._write_deck_outputs, set while the deck outputs are open
        self.deck_out_dry = False
        self.stem_dry = False                  # the deck files hold the sound before GAIN / EQ / FILTER / fader
        self.stem_sink = None                  # audio/stems.py StemRecorder.push, set while stems are recorded
        self.master_gain = 0.85
        self.limiter_enabled = True
        self.master_meter = LevelMeter()
        self.cue_buses: dict[str, CueBusSettings] = {}
        from .effects import ChannelFx, FxSelector

        self.fx = FxSelector()                                   # armed effect (FX 1-4)
        self.channel_fx = {d: ChannelFx(samplerate) for d in deck_ids}
        self._fx_engaged: dict[str, int | None] = {d: None for d in deck_ids}   # effect fed last block
        self._scratch_frames = 0                                  # block size the buffers below fit
        self._acc = self._tmp = self._tmp2 = np.zeros((0, 2), dtype=np.float32)

    # ---- the partner's decks as channels ------------------------------------------------
    def add_remote_channel(self, channel: int) -> ChannelStrip:
        """The channel strip of partner channel `channel` (made on first use; the settings stay while it exists)."""
        rid = remote_id(channel)
        strip = self.remote_channels.get(rid)
        if strip is None:
            from .effects import ChannelFx

            self.channel_fx = {**self.channel_fx, rid: ChannelFx(self.samplerate)}
            self._fx_engaged = {**self._fx_engaged, rid: None}
            strip = ChannelStrip(deck=RemoteDeck(channel, self.samplerate), volume=0.8)
            self.remote_channels = {**self.remote_channels, rid: strip}
        return strip

    def clear_remote_channels(self):
        self.remote_channels = {}

    def _main_pair(self) -> str:
        first = next(iter(self.channels.values()), None)
        return first.pair_id if first is not None else "default"

    # ---- sync master (Traktor-style "auto master") -----------------------------------
    def sync_master_id(self) -> str | None:
        """The tempo leader synced decks follow: the playing deck that has been playing the
        longest; with nothing playing, the loaded deck that was loaded first. Decks without
        a beat grid cannot lead. When the leader stops, gets a new track or is ejected the
        next deck in this order takes over automatically."""
        best = None
        for deck_id, d in self.decks.items():
            if deck_id in self.suspended:        # hidden behind the partner's deck: it cannot lead
                continue
            if d.track is None or not d.beat_grid or d.beat_grid.bpm <= 0:
                continue
            key = (0, d.play_stamp) if d.playing else (1, d.load_stamp)
            if best is None or key < best[0]:
                best = (key, deck_id)
        return best[1] if best else None

    def snapshot(self, deck_id: str):
        """Deck.snapshot() plus the sync relationship (who this deck follows / whether it
        is the master others follow). Pure: safe to call from the UI thread."""
        deck = self.decks[deck_id]
        state = deck.snapshot()
        master = self.sync_master_id()
        state.sync_master = master if deck.synced and master not in (None, deck_id) else None
        state.is_sync_master = master == deck_id and any(
            d.synced and d is not deck and d.sync_master == deck_id for d in self.decks.values())
        return state

    def toggle_sync(self, deck_id: str) -> bool:
        """The SYNC button (screen and controllers): on when off, off when on - like
        Traktor. Returns the new state. (Pressing it again used to re-sync only, so the
        SYNC LED never went out until the tempo fader was moved.)"""
        deck = self.decks[deck_id]
        if deck.synced:
            deck.unsync()
            return False
        return self.sync_deck(deck_id)

    def sync_deck(self, deck_id: str) -> bool:
        """SYNC: follow the sync master (see sync_master_id) - its tempo, and its beat phase
        too when both decks are playing. Pressed on the master itself it hands mastership to
        the next deck (or, if no other deck is playing, just keeps its own tempo)."""
        deck = self.decks[deck_id]
        if deck.track is None or not deck.beat_grid:
            return False
        others = [d for d in self.decks.values() if d is not deck and d.track is not None and d.beat_grid]
        if not others:
            return False
        if self.sync_master_id() == deck_id:
            if deck.playing:
                if not any(d.playing for d in others):
                    deck.synced = True               # alone on air: it leads, nothing to follow
                    deck.sync_master = None
                    return True
                deck.play_stamp = next_stamp()       # step back: the other playing deck leads
            else:
                deck.load_stamp = next_stamp()
        master_id = self.sync_master_id()
        if master_id is None:                    # no deck with a usable tempo
            return False
        master = self.decks[master_id]
        phase = master._beat_phase_sec() if (master.playing and deck.playing) else None
        deck.sync_master = master_id
        deck.sync_to_bpm(master.effective_bpm, phase, master.beat_grid.beat_period_sec)
        return True

    SYNC_LOCK_GAIN = 0.15       # rate correction per beat of phase error
    SYNC_LOCK_MAX = 0.02        # never correct by more than 2%
    SYNC_LOCK_DEADBAND = 0.004  # beats

    def _sync_lock(self):
        """Keep synced decks locked to the sync master (called every audio block): follow
        its tempo, and pull the beat phase back with a small rate correction. When the
        master changes (it stopped, got a new track...) the deck re-targets the new one at
        its tempo only - no seek - and the phase lock pulls the beats together gently."""
        decks = self.decks
        if not any(d.synced for d in decks.values()):
            for deck in decks.values():
                if deck._sync_bend != 1.0:         # unsynced from the UI thread mid-block
                    deck.set_sync_bend(1.0)
            return
        master_id = self.sync_master_id()
        for deck_id, deck in decks.items():
            if not deck.synced:
                if deck._sync_bend != 1.0:         # unsync() races this loop: drop a stale bend
                    deck.set_sync_bend(1.0)
                continue
            master = decks.get(master_id) if master_id and master_id != deck_id else None
            if master is None or not deck.beat_grid or not master.beat_grid or not master.track:
                deck.sync_master = None                # it leads itself: keeps its tempo
                if deck._sync_bend != 1.0:
                    deck.set_sync_bend(1.0)
                continue
            if deck.sync_master != master_id:
                deck.sync_master = master_id
                deck.sync_to_bpm(master.effective_bpm, None)       # new master: match its tempo
            elif abs(master.effective_bpm - deck._sync_master_bpm) > 0.005:
                deck.sync_to_bpm(master.effective_bpm, None)       # master's tempo moved
            if not (deck.playing and master.playing) or deck.scratching:
                deck.set_sync_bend(1.0)
                continue
            err = deck.sync_phase_error(master.beat_fraction())   # honours half / double time
            corr = 0.0 if abs(err) < self.SYNC_LOCK_DEADBAND else                 max(-self.SYNC_LOCK_MAX, min(self.SYNC_LOCK_MAX, err * self.SYNC_LOCK_GAIN))
            deck.set_sync_bend(1.0 + corr)

    def master_bpm(self) -> float:
        """Tempo the beat-synced effects follow: the sync master's (the longest-playing
        deck's) while something plays."""
        master = self.decks.get(self.sync_master_id() or "")
        if master is not None and master.playing and master.effective_bpm:
            return master.effective_bpm
        for deck in self.decks.values():
            if deck.playing and deck.effective_bpm:
                return deck.effective_bpm
        return 120.0

    def add_cue_bus(self, controller_id: str) -> CueBusSettings:
        bus = CueBusSettings(controller_id=controller_id)
        self.cue_buses[controller_id] = bus
        return bus

    def control_snapshot(self, letter) -> dict:
        """The positions of the mixer controls, {(target, parameter): value}: what automation.csv records.
        Plain attribute reads, called from the deck-file writer thread."""
        out: dict = {}
        for deck_id, deck in tuple(self.decks.items()):
            ch = self.channels.get(deck_id)
            if ch is None:
                continue
            name = letter(deck_id)
            out[(name, "volume")] = ch.volume
            out[(name, "gain")] = deck.trim_gain
            out[(name, "eq_high")] = deck.eq.high_gain
            out[(name, "eq_mid")] = deck.eq.mid_gain
            out[(name, "eq_low")] = deck.eq.low_gain
            out[(name, "filter")] = deck.filter.position
            out[(name, "tempo")] = deck.tempo_percent
            out[(name, "playing")] = int(bool(deck.playing))
            out[(name, "xfader_side")] = ch.xfader_assign.name
            out[(name, "xfader_pair")] = ch.pair_id
        for pair, position in tuple(self.crossfader_positions.items()):
            out[("crossfader:" + str(pair), "position")] = position
        out[("master", "gain")] = self.master_gain
        out[("master", "crossfader_curve")] = self.crossfader_curve.name
        return out

    def tick(self, num_frames: int) -> tuple[np.ndarray, dict[str, np.ndarray]]:
        """Render every deck exactly once and compute the master bus plus every
        registered cue bus for this block. Must be called from a single thread.

        The mix runs in float32 on buffers kept between blocks (the returned master /
        cue arrays are fresh, callers may keep them); silent decks are skipped."""
        self._sync_lock()
        channels = self.channels
        deck_blocks: dict[str, np.ndarray] = {}
        live: dict[str, bool] = {}
        suspended = self.suspended
        for deck_id, ch in channels.items():
            if deck_id in suspended:                 # hidden behind the partner's deck: not heard, not advancing
                deck_blocks[deck_id] = np.zeros((num_frames, 2), dtype=np.float32)
                live[deck_id] = False
                continue
            deck_blocks[deck_id] = ch.deck.render(num_frames)
            live[deck_id] = not ch.deck.last_silent
        remote_channels = self.remote_channels           # the partner's decks: channels like ours
        if remote_channels:
            channels = {**channels, **remote_channels}
            remote = self.remote
            for rid, ch in remote_channels.items():
                source = remote.jitter_for(ch.deck.channel) if remote is not None else None
                deck_blocks[rid] = ch.deck.render(source, num_frames)
                live[rid] = not ch.deck.last_silent
        fx_index = self.fx.selected
        engaged = self._fx_engaged
        if fx_index is not None:
            # Mixer FX: the armed effect, as much as each channel's FILTER knob is turned
            # away from the centre (either way)
            from .effects import AMOUNT_THRESHOLD, knob_to_amount

            bpm = None
            for deck_id, block in deck_blocks.items():
                amount = knob_to_amount(channels[deck_id].deck.filter.position)
                if amount > AMOUNT_THRESHOLD:
                    if engaged[deck_id] != fx_index:
                        # coming in from dry (or from another effect): the unit was not
                        # fed meanwhile, its delay lines hold stale audio
                        self.channel_fx[deck_id].reset(fx_index)
                        engaged[deck_id] = fx_index
                    bpm = bpm or self.master_bpm()
                    deck_blocks[deck_id] = self.channel_fx[deck_id].process(
                        block.astype(np.float64), fx_index, bpm, amount).astype(np.float32)
                    live[deck_id] = True      # an effect tail rings on after the deck stops
                else:
                    engaged[deck_id] = None
        else:
            for deck_id in engaged:
                engaged[deck_id] = None

        # what the partner PC may take of our decks: pre-fader (after GAIN / EQ / FILTER / FX), one stream each
        self.deck_blocks = {int(d): b for d, b in deck_blocks.items() if d in self.decks}
        self.deck_live = {int(d): v for d, v in live.items() if d in self.decks}

        if self._scratch_frames != num_frames:
            self._acc = np.empty((num_frames, 2), dtype=np.float32)
            self._tmp = np.empty((num_frames, 2), dtype=np.float32)
            self._tmp2 = np.empty((num_frames, 2), dtype=np.float32)
            self._scratch_frames = num_frames
        acc, tmp, tmp2 = self._acc, self._tmp, self._tmp2

        acc.fill(0.0)
        main_pair = self._main_pair() if remote_channels else None
        stem_sink = self.stem_sink
        out_sink = self.deck_out_sink
        stamps: dict = {}             # per local deck, only while a deck-file recorder / deck output is on
        heard: dict = {}              # what the deck puts into the master (after fader, crossfader, master level)
        dry: dict = {}                # the sound before GAIN / EQ / FILTER / FX / fader
        on_air: set = set()
        want_heard = (stem_sink is not None and not self.stem_dry) or (out_sink is not None and not self.deck_out_dry)
        want_dry = (stem_sink is not None and self.stem_dry) or (out_sink is not None and self.deck_out_dry)
        for deck_id, ch in channels.items():
            local = deck_id in self.decks
            if local and (stem_sink is not None or out_sink is not None):
                stamps[deck_id] = ch.deck.load_stamp if ch.deck.track is not None else None
                if want_dry and live[deck_id] and ch.deck.dry_block is not None:
                    dry[deck_id] = ch.deck.dry_block * np.float32(ch.deck.auto_gain)
            if not live[deck_id]:
                continue
            position = self.crossfader_positions.get(ch.pair_id if local else main_pair, 0.0)
            gain = ch.volume * crossfader_gain(position, ch.xfader_assign, self.crossfader_curve)
            if gain == 0.0:
                continue
            if local and stamps:
                on_air.add(deck_id)
                if want_heard:
                    heard[deck_id] = deck_blocks[deck_id] * np.float32(gain * self.master_gain)
            if gain == 1.0:
                acc += deck_blocks[deck_id]
            else:
                np.multiply(deck_blocks[deck_id], gain, out=tmp)
                acc += tmp
        master = np.empty((num_frames, 2), dtype=np.float32)
        if self.limiter_enabled:
            np.multiply(acc, self.master_gain / LIMITER_CEILING, out=master)
            np.tanh(master, out=master)
            master *= LIMITER_CEILING
        else:
            np.multiply(acc, self.master_gain, out=master)
        self.master_meter.update(master, self.samplerate)
        if stem_sink is not None:
            source = dry if self.stem_dry else heard
            stem_sink(num_frames, {d: (st, source.get(d), d in on_air) for d, st in stamps.items()})
        if out_sink is not None:
            source = dry if self.deck_out_dry else heard
            out_sink(num_frames, {d: source.get(d) for d in stamps})

        cue_outputs: dict[str, np.ndarray] = {}
        # snapshot: controllers register buses from other threads while this runs
        for controller_id, bus in tuple(self.cue_buses.items()):
            cue = np.empty((num_frames, 2), dtype=np.float32)
            cued = [deck_blocks[d] for d, ch in channels.items()
                    if live[d] and controller_id in ch.cue_controllers]
            master_part = bus.mix * bus.volume
            if cued:
                tmp2[:] = cued[0]
                for block in cued[1:]:
                    tmp2 += block
                np.multiply(tmp2, (1.0 - bus.mix) * bus.volume, out=cue)
                np.multiply(master, master_part, out=tmp2)
                cue += tmp2
            else:
                np.multiply(master, master_part, out=cue)
            cue_outputs[controller_id] = cue

        return master, cue_outputs


@dataclass
class OutputDeviceConfig:
    controller_id: str
    device_name_or_index: object
    is_master_output: bool
    channel_count: int = 4          # main L/R + headphone L/R, typical for these interfaces
    main_channels: tuple[int, int] = (0, 1)
    cue_channels: tuple[int, int] = (2, 3)
    # ★VERIFY: actual channel index layout must be confirmed per-driver on real hardware
    # for both the S2 MK3 and DDJ-400 (see docs known constraints, F-19 buffer setting).
    buffer_frames: int = DEFAULT_BLOCK_SIZE
    # Windows exposes the same physical interface once per host API (MME/DirectSound/
    # WASAPI/WDM-KS), all under the identical device name - a bare name alone is
    # ambiguous there and sd.OutputStream(device=name) raises ValueError("Multiple
    # output devices found...") (confirmed on a real Minifuse 2 interface). Empty
    # string means "unknown/old config" - resolve_device() falls back to bare-name
    # matching in that case, same as before this field existed.
    hostapi_name: str = ""
    # Optional separate device for this controller's monitor/cue signal - empty means
    # "carry cue on this same device via cue_channels" (the original behavior). When
    # set, an extra stream is opened on this device carrying only the cue mix, in
    # addition to (not instead of) whatever the main device already carries.
    monitor_device_name_or_index: object = None
    monitor_hostapi_name: str = ""
    # Which output pair of the monitor device carries the cue mix. None = automatic:
    # channels 3/4 on a device with 4+ outputs (DJ controllers put the headphone jack
    # there - confirmed for the Traktor Kontrol S2 MK3, whose 4-channel device has the
    # rear master on 1/2 and the phones on 3/4), else 1/2.
    monitor_channels: tuple[int, int] | None = None


@dataclass
class DeckOutputConfig:
    """Every deck on its own stereo pair of one output device, for recording each deck on its own DAW track
    (Ableton Live etc.). A multi-channel interface, or a multi-channel virtual device such as VoiceMeeter
    Potato / BlackHole. Deck k (in order) goes to channels first_channel + 2k, +1 (0-based `first_channel`)."""
    device_name_or_index: object = None
    hostapi_name: str = ""
    dry: bool = False                    # the sound before GAIN / EQ / FILTER / FX / fader instead of what was heard
    first_channel: int = 0
    buffer_frames: int = DEFAULT_BLOCK_SIZE
    engine_frames: int = 0               # the block the engine writes per tick (the master stream's); 0 = the engine's own
    decks: tuple = ()                    # the deck ids to send (the ones on show); empty = every deck of the engine


def status_has_dropout(status) -> bool:  # noqa: ANN001
    """True when a PortAudio callback status reports an output underflow."""
    if not status:
        return False
    return bool(getattr(status, "output_underflow", False)
                or getattr(status, "primary_output_underflow", False))


def monitor_pair(requested: tuple[int, int] | None, device_channels: int) -> tuple[int, int]:
    """Output channel pair for the cue mix on a monitor device (0-based)."""
    if requested is not None and requested[1] < device_channels:
        return requested
    return (2, 3) if device_channels >= 4 else (0, 1)


def resolve_device(name: str, hostapi_name: str = "") -> int | str:
    """Resolve a saved (name, hostapi_name) pair to the specific device index
    sd.OutputStream needs. Falls back to the bare name (pre-existing behavior, which
    raises ValueError itself if the name is ambiguous) when hostapi_name is blank."""
    if name is None:
        # no device chosen: the system default output, as an index so its channel count
        # can be queried (a bare None made the 4-channel default request fail on a
        # stereo default device)
        default_out = sd.default.device[1]
        return default_out if isinstance(default_out, int) and default_out >= 0 else None
    if not hostapi_name:
        return name
    hostapis = sd.query_hostapis()
    for idx, d in enumerate(sd.query_devices()):
        if d["name"] == name and hostapis[d["hostapi"]]["name"] == hostapi_name:
            return idx
    return name


# Host APIs to fall back to, best first, when a monitor device can't be opened through
# the one saved in the settings (WDM-KS in particular rejects this kind of callback
# stream: -9999 / -9996).
_FALLBACK_HOSTAPIS = ("Windows WASAPI", "Windows DirectSound", "MME")


def _device_key(name: str) -> str:
    """What identifies the physical device across host APIs: Windows localises the
    endpoint word per host API ("Speakers (X)" under WDM-KS, "スピーカー (X)" elsewhere)
    and MME truncates names to 31 characters, so compare the part in parentheses."""
    if "(" in name:
        return name[name.index("(") + 1:].rstrip(")").strip()
    return name.strip()


def mix_cue_into_main(master: np.ndarray, cue: np.ndarray, bus, mute_master: bool = False) -> np.ndarray:
    """Master + the cued decks for a shared output (monitor = master device). The cue bus is
    cued * (1 - mix) * vol + master * mix * vol; only the cued part is added (the master is
    already there), so CUE/MST fully to MST = plain master, towards CUE = more pre-listen,
    VOL = its level. Soft-limited; the recording stays master only."""
    if bus is None:
        extra = cue
    else:
        extra = cue - master * np.float32(bus.mix * bus.volume)
    # mute_master: this PC sends its master to a partner and keeps its own speakers quiet - only
    # the pre-listen (the cued part) is heard here, never the master itself
    if mute_master:
        out = extra.copy()
        soft_clip(out)
    else:
        out = master + extra
        # the knee follows the master: a master sample the limiter already brought under its
        # ceiling passes unchanged when no cue lifts it, so it is never softened a second time
        soft_clip(out, np.clip(np.abs(master), SOFT_CLIP_KNEE, LIMITER_CEILING))
    return out


SOFT_CLIP_KNEE = 0.9   # below this a sample passes unchanged; above it bends smoothly towards 1.0


def soft_clip(block: np.ndarray, knee=SOFT_CLIP_KNEE) -> np.ndarray:
    """Keep `block` inside [-1, 1] in place, sample by sample: unchanged up to `knee`, then a
    tanh curve that meets the straight line with the same slope and never goes past 1.0. The same
    curve every block - switching a whole-block tanh on and off at a peak of 1.0 made a level
    step of about 2 dB between neighbouring blocks (heard as clicks or pumping). `knee` is a
    number or an array shaped like `block` (a knee per sample, each below 1.0)."""
    mag = np.abs(block)
    knees = np.broadcast_to(np.asarray(knee, dtype=block.dtype), block.shape)
    over = mag > knees
    if over.any():
        k = knees[over]
        room = 1.0 - k
        bent = k + room * np.tanh((mag[over] - k) / room)
        block[over] = np.copysign(bent, block[over]).astype(block.dtype, copy=False)
    return block


def same_output(main, monitor) -> bool:
    """Do two saved device names point at the same physical output? Windows lists one
    endpoint once per host API (MME truncates names to 31 characters), so compare the part
    before the parentheses and the device in them."""
    if not isinstance(main, str) or not isinstance(monitor, str) or not main or not monitor:
        return main == monitor and main is not None
    def parts(name: str) -> tuple[str, str]:
        head = name.split("(", 1)[0].strip().lower()
        return head, _device_key(name).lower()
    (h1, k1), (h2, k2) = parts(main), parts(monitor)
    if h1 != h2:
        return False
    return k1 == k2 or k1.startswith(k2) or k2.startswith(k1)


def ring_target_frames(block: int) -> int:
    """How much cue audio a monitor / secondary stream keeps queued: one block plus a
    quarter as jitter margin (was two whole blocks - at a 2048 buffer that alone put the
    headphones ~85 ms behind the master)."""
    return int(block) + int(block) // 4


def fallback_devices(name: str, hostapi_name: str) -> list[int]:
    """Indices of the same physical output device under the other host APIs, best first."""
    key = _device_key(name)
    if not key:
        return []
    hostapis = sd.query_hostapis()
    found: dict[str, int] = {}
    for idx, d in enumerate(sd.query_devices()):
        api = hostapis[d["hostapi"]]["name"]
        if api == hostapi_name or d["max_output_channels"] < 2 or api in found:
            continue
        other = _device_key(d["name"])
        if other and (other == key or key.startswith(other) or other.startswith(key)):
            found[api] = idx
    return [found[api] for api in _FALLBACK_HOSTAPIS if api in found]


class AudioEngine:
    """Owns the Mixer and the physical output stream(s). UI/controller threads call the
    thread-safe methods on `mixer`/`decks` directly; only stream lifecycle lives here."""

    def __init__(self, deck_ids: list[str], samplerate: int = ENGINE_SAMPLERATE):
        self.samplerate = samplerate
        self.mixer = Mixer(deck_ids, samplerate=samplerate)
        self._streams: dict[str, sd.OutputStream] = {}
        self._ring_buffers: dict[str, RingBuffer] = {}
        self._primary_controller_id: str | None = None
        self._lock = threading.Lock()
        self.recorder = Recorder()
        self._deck_out_stream = None          # the deck-output stream (see open_deck_outputs)
        self._deck_out: tuple | None = None   # (ring, deck ids, engine block): ONE value, replaced as a whole
        self.master_block_frames = DEFAULT_BLOCK_SIZE     # the block the engine writes per tick (the master stream's)
        self.deck_out_channels = 0            # channels the deck-output stream was opened with
        self.stems = None                     # audio/stems.py: StemRecorder while "deck files" are being recorded
        self._stems_done: list = []
        self.partner_audio = None             # partner/audio.py: PartnerAudio (sends this PC's master to the partner)
        self.monitor_errors: dict[str, str] = {}
        self._stream_channels: dict[str, int] = {}   # controller_id -> channels its main stream opened with
        self._cue_routes: dict[str, tuple[int, int]] = {}   # controller_id -> cue pair on the main stream
        self._cue_into_main: dict[str, bool] = {}   # controller_id -> cue mixed into the master output
        self.callback_errors = 0              # blocks that raised and were replaced by silence
        self.last_callback_error = ""         # "ValueError: ..." of the latest one (shown by the window)
        self.dropout_count = 0                # output underflows + callback overruns (Auto buffer input)
        self._last_error_log = 0.0

    def start_recording(self, path):
        self.recorder.start(path, self.samplerate)

    def stop_recording(self):
        self.stop_stems()
        return self.recorder.stop()

    def start_stems(self, folder, describe, dry: bool = False):
        """Also record every deck's track as its own file into `folder` (audio/stems.py), with the movements
        of the mixer controls beside them. dry=True: the sound before GAIN / EQ / FILTER / FX / fader instead
        of what reached the master. Started together with start_recording(), so the positions in the files
        are positions in that recording."""
        self.stop_stems()
        self.stems = StemRecorder(folder, self.samplerate, describe, dry=dry,
                                  controls=lambda: self.mixer.control_snapshot(lambda d: describe(d)[0]))
        self.mixer.stem_dry = dry
        self.mixer.stem_sink = self.stems.push

    def deck_output_pairs(self, first_channel: int = 0, decks=()) -> dict[str, tuple[int, int]]:
        """Deck id -> its output channel pair (0-based), the decks in order, two channels each. `decks`: the
        ones to send (the decks on show: two or four); empty = all of the engine's."""
        ids = [d for d in (decks or self.mixer.decks) if d in self.mixer.decks]
        return {deck_id: (first_channel + 2 * i, first_channel + 2 * i + 1)
                for i, deck_id in enumerate(sorted(ids, key=lambda d: (len(str(d)), str(d))))}

    def open_deck_outputs(self, cfg: DeckOutputConfig):
        """Open the deck-output stream (raises when the device cannot take that many channels). Each deck's
        sound is written to a ring in the engine tick and read by this stream's own callback, so the
        device may run on its own clock - like the headphone stream. Closed with close_deck_outputs()."""
        self.close_deck_outputs()
        pairs = self.deck_output_pairs(cfg.first_channel, cfg.decks)
        need = max((r for _l, r in pairs.values()), default=1) + 1
        device = resolve_device(cfg.device_name_or_index, cfg.hostapi_name)
        try:
            device_max = int(sd.query_devices(device)["max_output_channels"])
        except Exception:  # noqa: BLE001 - let sd.OutputStream itself raise below
            device_max = need
        if device_max < need:
            raise ValueError(f"this device has {device_max} output channels; {need} are needed for "
                             f"{len(pairs)} decks (channels {cfg.first_channel + 1}-{need})")
        order = list(pairs)                                  # ring column 2k, 2k+1 = the k-th deck
        # The cushion must hold the engine's block (written whole, every tick) and the device's block (read
        # whole): the bigger of the two twice over, plus the device's block. A master buffer of 2048 with a
        # device block of 512 needs ~4600 frames; a cushion sized by the device alone ran dry every block.
        engine_frames = int(cfg.engine_frames or self.master_block_frames)
        ring = DriftRing(2 * len(order), self.samplerate,
                         2 * max(engine_frames, int(cfg.buffer_frames)) + int(cfg.buffer_frames))

        def callback(outdata: np.ndarray, frames: int, time_info, status):  # noqa: ANN001
            outdata.fill(0)
            block = ring.read(frames)
            for k, deck_id in enumerate(order):
                left, right = pairs[deck_id]
                outdata[:, left] = block[:, 2 * k]
                outdata[:, right] = block[:, 2 * k + 1]

        def open_stream(channels):
            return sd.OutputStream(samplerate=self.samplerate, blocksize=cfg.buffer_frames, channels=channels,
                                   device=device, callback=self._guarded(callback))
        try:
            stream = open_stream(need)
        except sd.PortAudioError:
            if device_max == need:
                raise
            stream = open_stream(device_max)         # some host APIs only take the device's full channel count
            need = device_max
        ring.clear()
        try:
            stream.start()
        except Exception:
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                pass
            raise
        self._deck_out = (ring, tuple(order), engine_frames)
        self._deck_out_stream = stream
        self.deck_out_channels = need
        self.mixer.deck_out_dry = cfg.dry
        self.mixer.deck_out_sink = self._write_deck_outputs

    @property
    def deck_out_decks(self) -> tuple:
        """The deck ids the open deck outputs carry (empty when closed)."""
        return self._deck_out[1] if self._deck_out else ()

    @property
    def deck_out_key(self):
        """What the open deck outputs were built for: (deck ids, the engine's block). None when closed."""
        return self._deck_out[1:] if self._deck_out else None

    @property
    def deck_out_ring(self):
        return self._deck_out[0] if self._deck_out else None

    def _write_deck_outputs(self, num_frames: int, blocks: dict):
        """Called by the mixer every tick (the audio thread): one block with every deck's pair side by side
        (a deck with nothing to send is silence), so the decks always stay aligned."""
        state = self._deck_out                    # read once: the ring and its decks always belong together
        if state is None:
            return
        ring, decks, _ = state
        out = np.zeros((num_frames, ring.channels), dtype=np.float32)
        for k, deck_id in enumerate(decks):
            block = blocks.get(deck_id)
            if block is not None:
                out[:, 2 * k:2 * k + 2] = block
        ring.write(out)

    def close_deck_outputs(self):
        self.mixer.deck_out_sink = None
        stream, self._deck_out_stream = self._deck_out_stream, None
        self._deck_out = None
        self.deck_out_channels = 0
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:  # noqa: BLE001 - best-effort teardown
                pass

    def stop_stems(self):
        stems, self.stems = self.stems, None
        self.mixer.stem_sink = None
        if stems is not None:
            stems.stop()
            self._stems_done.append(stems)
        return stems

    def on_master_block(self, master: np.ndarray):
        """Called once per engine tick with the just-computed master bus block (never
        the cue/headphone busses - recording is master-only by spec). Split out from
        the callback itself so it is directly unit-testable without a real audio
        device: see tests/test_recorder.py."""
        self.recorder.push(master)
        partner = self.partner_audio
        if partner is not None:
            if getattr(partner, "deck_mode", False):             # the receiver mixes our decks itself: one stream per deck, no master
                partner.push_decks(self.mixer.deck_blocks, self.mixer.deck_live)
            else:
                partner.push(master)

    def configure_outputs(self, configs: list[OutputDeviceConfig]):
        """(Re)open output streams. Exactly one config should have is_master_output=True.
        A running recording carries on across the change (only the streams are reopened)."""
        self._close_streams()
        primary = next((c for c in configs if c.is_master_output), None)
        if primary is None and configs:
            primary = configs[0]
        self._primary_controller_id = primary.controller_id if primary else None
        if primary is not None:
            self.master_block_frames = int(primary.buffer_frames)

        for cfg in configs:
            if cfg.controller_id not in self.mixer.cue_buses:
                self.mixer.add_cue_bus(cfg.controller_id)
            device = resolve_device(cfg.device_name_or_index, cfg.hostapi_name)
            # Some interfaces (e.g. a Minifuse 2's "Main 1/2" output) expose each
            # stereo pair as its own separate device rather than one combined 4-channel
            # device for main+headphone - requesting more channels than the device has
            # makes sd.OutputStream raise PortAudioError('Invalid number of channels')
            # immediately, which previously surfaced as a silent-looking failure (the
            # warning dialog was easy to miss / dismiss) and left the deck simply not
            # producing sound. Clamp to what the device actually offers and drop the
            # channels that don't fit (see _make_primary_callback/_make_secondary_callback).
            try:
                device_max_channels = sd.query_devices(device)["max_output_channels"]
            except Exception:  # noqa: BLE001 - let sd.OutputStream itself raise below
                device_max_channels = cfg.channel_count
            channels = min(cfg.channel_count, device_max_channels)
            if cfg is primary:
                stream = sd.OutputStream(
                    samplerate=self.samplerate,
                    blocksize=cfg.buffer_frames,
                    channels=channels,
                    device=device,
                    callback=self._make_primary_callback(cfg, channels),
                )
            else:
                ring = RingBuffer(capacity_frames=self.samplerate,        # ~1s safety cap
                                  target_frames=ring_target_frames(cfg.buffer_frames))
                self._ring_buffers[cfg.controller_id] = ring
                stream = sd.OutputStream(
                    samplerate=self.samplerate,
                    blocksize=cfg.buffer_frames,
                    channels=channels,
                    device=device,
                    callback=self._make_secondary_callback(cfg, ring, channels),
                )
            ring = self._ring_buffers.get(cfg.controller_id)
            if ring is not None and cfg is not primary:
                ring.clear()      # drop what piled up while the stream was being opened
            try:
                stream.start()
            except Exception:
                try:
                    stream.close()               # don't leak the PortAudio handle
                except Exception:  # noqa: BLE001
                    pass
                raise
            self._streams[cfg.controller_id] = stream
            self._stream_channels[cfg.controller_id] = channels

        # Second pass: any controller with a separate monitor/cue device gets an extra
        # stream carrying just its cue mix. Done after every main stream is already
        # open so the primary controller already has an entry in self._ring_buffers
        # before its own callback starts running (see docstring on
        # OutputDeviceConfig.monitor_device_name_or_index).
        #
        # Restricted to the primary/master controller for now: a non-primary
        # controller's own main-device stream already reads its cue mix out of
        # self._ring_buffers[cfg.controller_id] via _make_secondary_callback - a
        # monitor stream reading from that same ring buffer would be a second
        # concurrent consumer racing the first one for the same queued frames
        # (RingBuffer.read() advances the read position, it doesn't broadcast), so
        # each would get an unpredictable, non-overlapping slice instead of both
        # getting the full mix. The primary has no such competing consumer.
        self.monitor_errors: dict[str, str] = {}
        self.monitor_notes: dict[str, str] = {}               # controller_id -> fallback used
        self._cue_into_main.clear()
        self.monitor_routes: dict[str, tuple[int, int]] = {}   # controller_id -> channel pair used
        for cfg in configs:
            if not cfg.monitor_device_name_or_index or cfg is not primary:
                continue
            if same_output(cfg.device_name_or_index, cfg.monitor_device_name_or_index):
                # Monitor = the master's own output (one pair of speakers / headphones, e.g.
                # DJing while on a call): mix the cue into the master inside the same callback,
                # sample-aligned. A second stream on the same device was late by the hand-over
                # buffer - the same track heard twice, out of time.
                channels = self._stream_channels.get(cfg.controller_id, 2)
                pair = monitor_pair(cfg.monitor_channels, channels)
                if pair == tuple(cfg.main_channels):
                    self._cue_into_main[cfg.controller_id] = True
                    self.monitor_notes[cfg.controller_id] = (
                        "headphone cue is mixed into the master output (same device)")
                else:
                    # a multi-channel device (e.g. a controller's 4-ch interface) with the cue
                    # on its own pair: route the cue there on the master's stream - mixing it
                    # into the main pair as well would play the pre-listen to the audience
                    self._cue_routes[cfg.controller_id] = pair
                    self.monitor_routes[cfg.controller_id] = pair
                continue
            candidates = [resolve_device(cfg.monitor_device_name_or_index, cfg.monitor_hostapi_name)]
            if isinstance(cfg.monitor_device_name_or_index, str):
                try:
                    candidates += fallback_devices(cfg.monitor_device_name_or_index, cfg.monitor_hostapi_name or "")
                except Exception:  # noqa: BLE001 - no device list: just the saved device
                    pass
            first_error = None
            for monitor_device in candidates:
                try:
                    self._open_monitor(cfg, monitor_device)
                except Exception as exc:  # noqa: BLE001 - try the same device via another host API
                    first_error = first_error or exc
                    continue
                if monitor_device is not candidates[0]:
                    api = sd.query_hostapis()[sd.query_devices(monitor_device)["hostapi"]]["name"]
                    self.monitor_notes[cfg.controller_id] = (
                        f"{cfg.monitor_hostapi_name or 'saved host API'} failed ({first_error}); using {api}")
                first_error = None
                break
            if first_error is not None:
                # a broken monitor device must not take down the main/master output, which
                # by this point already opened fine
                self.monitor_errors[cfg.controller_id] = str(first_error)

    def _open_monitor(self, cfg: OutputDeviceConfig, monitor_device):
        """Open and start the cue-only stream of `cfg` on `monitor_device` (raises on failure)."""
        try:
            monitor_max_channels = sd.query_devices(monitor_device)["max_output_channels"]
        except Exception:  # noqa: BLE001 - let sd.OutputStream itself raise below
            monitor_max_channels = 2
        if monitor_max_channels < 2:
            raise ValueError("monitor device has fewer than 2 output channels")
        pair = monitor_pair(cfg.monitor_channels, monitor_max_channels)
        ring = self._ring_buffers.get(cfg.controller_id)
        if ring is None:
            ring = RingBuffer(capacity_frames=self.samplerate, target_frames=ring_target_frames(cfg.buffer_frames))
            self._ring_buffers[cfg.controller_id] = ring
        # Some host APIs (confirmed on real hardware: DirectSound and WASAPI,
        # for a Traktor Kontrol S2 MK3's own 4-channel "Speakers" device) only
        # accept a stream opened with the device's full native channel count,
        # rejecting a plain 2-channel request with PortAudioError -9998 "Invalid
        # number of channels" even though max_output_channels is 4 - MME on the
        # same device accepts 2 directly. Try the simple stereo request first
        # since it's normal on most devices/host APIs, then fall back to the
        # device's full channel count (writing the cue mix into channels 0/1,
        # silence elsewhere) rather than surfacing an error for something this
        # recoverable.
        # A cue pair beyond 1/2 needs the stream opened with enough channels.
        first_try = 2 if pair == (0, 1) else monitor_max_channels
        try:
            monitor_stream = sd.OutputStream(
                samplerate=self.samplerate,
                blocksize=cfg.buffer_frames,
                channels=first_try,
                device=monitor_device,
                callback=self._make_monitor_callback(ring, pair),
            )
        except sd.PortAudioError:
            if first_try == monitor_max_channels:
                raise
            monitor_stream = sd.OutputStream(
                samplerate=self.samplerate,
                blocksize=cfg.buffer_frames,
                channels=monitor_max_channels,
                device=monitor_device,
                callback=self._make_monitor_callback(ring, pair),
            )
        ring.clear()
        try:
            monitor_stream.start()
        except Exception:
            monitor_stream.close()
            raise
        self.monitor_routes[cfg.controller_id] = pair
        self._streams[f"{cfg.controller_id}:monitor"] = monitor_stream

    def _guarded(self, callback):
        """An exception escaping a sounddevice callback aborts the stream for good (the
        output goes dead until the app is restarted). UI / HID / MIDI threads change deck
        state while the callback renders, so a bad moment must cost one silent block, not
        the stream: output silence, count it, log it at most every 5 seconds."""
        def guarded(outdata: np.ndarray, frames: int, time_info, status):  # noqa: ANN001
            t0 = time.perf_counter()
            if status_has_dropout(status):
                self.dropout_count += 1        # read by the GUI thread's auto-buffer timer
            try:
                callback(outdata, frames, time_info, status)
                if time.perf_counter() - t0 > frames / self.samplerate:
                    self.dropout_count += 1    # callback overran its own block period
            except Exception as exc:  # noqa: BLE001
                outdata.fill(0)
                self.callback_errors += 1
                self.last_callback_error = f"{type(exc).__name__}: {exc}"
                now = time.monotonic()
                if now - self._last_error_log > 5.0:
                    self._last_error_log = now
                    logger.exception("audio callback failed (%d so far); output silence", self.callback_errors)
        return guarded

    def _make_monitor_callback(self, ring: RingBuffer, pair: tuple[int, int] = (0, 1)):
        def callback(outdata: np.ndarray, frames: int, time_info, status):  # noqa: ANN001
            block = ring.read(frames)
            outdata.fill(0)
            if pair[1] < outdata.shape[1]:
                outdata[:, pair[0]] = block[:, 0]
                outdata[:, pair[1]] = block[:, 1]
        return self._guarded(callback)

    def _make_primary_callback(self, cfg: OutputDeviceConfig, channels: int):
        def callback(outdata: np.ndarray, frames: int, time_info, status):  # noqa: ANN001
            with self._lock:
                master, cue_outputs = self.mixer.tick(frames)
            self.on_master_block(master)
            outdata.fill(0)
            own_cue = cue_outputs.get(cfg.controller_id)
            main = master
            partner = self.partner_audio
            mute = partner is not None and partner.mute_main
            if mute:
                main = np.zeros_like(master)                  # sending: this PC's speakers stay quiet
            if own_cue is not None and self._cue_into_main.get(cfg.controller_id):
                main = mix_cue_into_main(master, own_cue, self.mixer.cue_buses.get(cfg.controller_id),
                                         mute_master=mute)
            if cfg.main_channels[1] < channels:
                outdata[:, cfg.main_channels[0]] = main[:, 0]
                outdata[:, cfg.main_channels[1]] = main[:, 1]
            cue_pair = self._cue_routes.get(cfg.controller_id, cfg.cue_channels)
            if own_cue is not None and cue_pair[1] < channels:
                outdata[:, cue_pair[0]] = own_cue[:, 0]
                outdata[:, cue_pair[1]] = own_cue[:, 1]
            for controller_id, ring in tuple(self._ring_buffers.items()):   # snapshot: see configure_outputs
                block = cue_outputs.get(controller_id)
                if block is not None:
                    ring.write(block)
        return self._guarded(callback)

    def _make_secondary_callback(self, cfg: OutputDeviceConfig, ring: RingBuffer, channels: int):
        def callback(outdata: np.ndarray, frames: int, time_info, status):  # noqa: ANN001
            block = ring.read(frames)
            outdata.fill(0)
            if cfg.cue_channels[1] < channels:
                outdata[:, cfg.cue_channels[0]] = block[:, 0]
                outdata[:, cfg.cue_channels[1]] = block[:, 1]
        return self._guarded(callback)

    def close(self):
        self.close_deck_outputs()
        self.stop_stems()
        for done in self._stems_done:
            done.wait_closed(CLOSE_RECORDING_WAIT_SEC)
        if self.recorder.is_recording:
            self.recorder.stop()
        # the app is about to end, and the writer is a daemon thread: let a slow disk finish the
        # file first, or the WAV is left without its length in the header
        if not self.recorder.wait_closed(timeout=CLOSE_RECORDING_WAIT_SEC):
            logger.warning("a recording was still being written after %.0f s; closing anyway",
                           CLOSE_RECORDING_WAIT_SEC)
        self._close_streams()

    def _close_streams(self):
        for stream in tuple(self._streams.values()):
            try:
                stream.stop()
                stream.close()
            except Exception:  # noqa: BLE001 - best-effort teardown
                pass
        self._streams.clear()
        self._ring_buffers.clear()
        self._stream_channels.clear()
        self._cue_routes.clear()
