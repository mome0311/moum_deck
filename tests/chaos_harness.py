"""Chaos / soak harness: drives the REAL engine objects headlessly with seeded random
interleavings and checks invariants after every block / action batch.

No audio device is opened: the primary / secondary audio callbacks that `AudioEngine`
normally hands to sounddevice are called by hand with a fake `outdata` buffer.  Two
`ControllerSession`s (an S2 MK3-style pair on decks 1/2 and a DDJ-400-style pair on decks
3/4) are fed both abstract `ControllerEvent`s and raw MIDI / HID messages that go through the
real drivers' dispatch code.

`tests/test_chaos.py` runs a short fixed-seed version. The long soak is the same harness with a
bigger budget: `EngineChaos(seed, tracks, dir).run(3600.0, mem_probe=True)` renders an hour of
simulated audio (about 25 minutes of wall time); `UiChaos` (chaos_ui_harness.py) does the same
through a real MainWindow; `run_threaded()` puts the audio callback on its own thread."""
from __future__ import annotations

import gc
import math
import random
import re
import sys
import threading
import tracemalloc
import traceback
from pathlib import Path

import mido
import numpy as np
import soundfile as sf

from moum_deck.audio.analysis import BeatGrid
from moum_deck.audio.deck import MAX_HOT_CUES, PITCH_RANGES, HotCue, LoopRegion
from moum_deck.audio.decode import ENGINE_SAMPLERATE, load_audio
from moum_deck.audio.engine import (AudioEngine, CrossfaderCurve, OutputDeviceConfig, RingBuffer,
                                    XfaderAssign, ring_target_frames)
from moum_deck.controllers.actions import Action, ControllerEvent
from moum_deck.controllers.led_state import compute_deck_led_state
from moum_deck.controllers.midi_driver import GenericMidiDriver
from moum_deck.controllers.midi_mapping import default_mapping_for_port
from moum_deck.controllers.s2mk3 import S2Mk3Driver, default_s2mk3_mapping
from moum_deck.controllers.session import ControllerSession

DECK_IDS = ["1", "2", "3", "4"]
S2_ID = "hid:s2mk3"
DDJ_ID = "midi:DDJ-400"
GRID_BPM_RANGE = (40.0, 300.0)
EPS = 1e-6


# ------------------------------------------------------------------------------------------
# test material
# ------------------------------------------------------------------------------------------
def write_test_wavs(folder: Path, rng: random.Random | None = None) -> list[Path]:
    """Varied short files: mono/stereo, 44.1/48/22.05 kHz, very short, silent, clipping, long-ish."""
    folder.mkdir(parents=True, exist_ok=True)
    nrng = np.random.default_rng(1234)
    specs = [  # name, seconds, samplerate, channels, kind
        ("stereo_441", 6.0, 44100, 2, "beat"),
        ("mono_441", 5.0, 44100, 1, "beat"),
        ("stereo_48k", 5.5, 48000, 2, "beat"),
        ("mono_48k", 4.0, 48000, 1, "tone"),
        ("short_half", 0.5, 44100, 2, "beat"),
        ("short_tiny", 0.05, 48000, 1, "tone"),
        ("silent", 4.0, 44100, 2, "silent"),
        ("clipping", 4.0, 44100, 2, "clip"),
        ("low_rate", 4.0, 22050, 2, "beat"),
        ("noise", 3.0, 44100, 2, "noise"),
    ]
    paths = []
    for name, dur, sr, ch, kind in specs:
        n = max(1, int(dur * sr))
        t = np.arange(n) / sr
        if kind == "silent":
            sig = np.zeros(n)
        elif kind == "clip":
            sig = np.clip(3.0 * np.sin(2 * np.pi * 110 * t), -1.0, 1.0)
        elif kind == "noise":
            sig = nrng.uniform(-1, 1, n)
        elif kind == "tone":
            sig = 0.5 * np.sin(2 * np.pi * 330 * t)
        else:   # kick-like pulses at 124 bpm so the analyser has something to find
            period = 60.0 / 124.0
            ph = (t % period)
            sig = 0.8 * np.sin(2 * np.pi * (60 + 120 * np.exp(-ph * 30)) * ph) * np.exp(-ph * 12) \
                + 0.1 * np.sin(2 * np.pi * 440 * t)
        data = np.column_stack([sig] * ch).astype(np.float32) if ch > 1 else sig.astype(np.float32)
        p = folder / f"{name}.wav"
        sf.write(str(p), data, sr)
        paths.append(p)
    return paths


def load_tracks(paths: list[Path], samplerate: int = ENGINE_SAMPLERATE):
    """Decode through the real decode path (resampling to the engine rate)."""
    return [load_audio(p, target_samplerate=samplerate) for p in paths]


# ------------------------------------------------------------------------------------------
# error capture
# ------------------------------------------------------------------------------------------
class Capture:
    """Everything that would normally vanish into stderr: uncaught exceptions on any
    thread, unraisable errors, Qt warnings. Installed for the duration of a run."""

    def __init__(self):
        self.errors: list[str] = []
        self._old = None

    def __enter__(self):
        self._old = (sys.excepthook, threading.excepthook, sys.unraisablehook)

        def hook(exc_type, exc, tb):
            self.errors.append("excepthook: " + "".join(traceback.format_exception(exc_type, exc, tb)))

        def thook(args):
            self.errors.append("thread excepthook: " + "".join(
                traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)))

        def uhook(args):
            self.errors.append(f"unraisable: {args.exc_type}: {args.exc_value}")

        sys.excepthook, threading.excepthook, sys.unraisablehook = hook, thook, uhook
        try:
            from PySide6.QtCore import QtMsgType, qInstallMessageHandler

            def qt_handler(mode, context, message):
                if mode in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
                    # font / GL noise of the offscreen platform is not ours
                    if "propagateSizeHints" in message or "setGeometry" in message or "QFont" in message:
                        return
                    self.errors.append(f"qt[{mode.name}]: {message}")

            self._qt_old = qInstallMessageHandler(qt_handler)
        except Exception:  # noqa: BLE001
            self._qt_old = None
        return self

    def __exit__(self, *exc):
        sys.excepthook, threading.excepthook, sys.unraisablehook = self._old
        try:
            from PySide6.QtCore import qInstallMessageHandler
            qInstallMessageHandler(self._qt_old)
        except Exception:  # noqa: BLE001
            pass


# ------------------------------------------------------------------------------------------
# the rig
# ------------------------------------------------------------------------------------------
class Violation(AssertionError):
    pass


class EngineChaos:
    def __init__(self, seed: int, tracks, workdir: Path, block: int = 512, hostile: bool = False,
                 engine: AudioEngine | None = None, ui_sink=None, samplerate: int = ENGINE_SAMPLERATE,
                 block_sizes: tuple[int, ...] = (256, 512)):
        self.seed = seed
        self.rng = random.Random(seed)
        self.tracks = tracks
        self.workdir = Path(workdir)
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.block = block
        self.hostile = hostile
        self.threaded = False
        self.stop_on_violation = False
        self.count_rec_frames = True
        self.nasty = hostile == "nasty"
        self.block_sizes = block_sizes
        self.engine = engine or AudioEngine(DECK_IDS, samplerate=samplerate)
        self.mixer = self.engine.mixer
        self.violations: list[str] = []
        self._seen_failures: set[str] = set()
        self.action_log: list[str] = []          # last actions, for reproduction
        self.actions_done = 0
        self.stats: dict[str, int] = {k: 0 for k in
                                      ("playing", "playing_synced", "playing_keylock", "playing_looping", "scratching")}
        self.blocks = 0
        self.sim_frames = 0
        self.rec_frames_pushed = 0
        self.rec_count = 0
        self.ui_actions: list[tuple] = []
        self.ui_sink = ui_sink                   # where the sessions send library actions (default: just record)
        self._lock = threading.RLock()           # threaded mode: serialises check_state vs actions only

        # controllers
        self.s2 = ControllerSession(S2_ID, self.mixer, ("1", "2"), on_ui_action=self._ui_action)
        self.ddj = ControllerSession(DDJ_ID, self.mixer, ("3", "4"), on_ui_action=self._ui_action)
        self.sessions = [self.s2, self.ddj]
        self.s2_driver = S2Mk3Driver(S2_ID, b"fake", self._dispatch_event(self.s2), default_s2mk3_mapping())
        self.ddj_mapping = default_mapping_for_port("DDJ-400")
        self.ddj_driver = GenericMidiDriver(DDJ_ID, "DDJ-400", self.ddj_mapping, self._dispatch_event(self.ddj))
        self.midi_keys = list(self.ddj_mapping.note_map) + list(self.ddj_mapping.cc_map)

        # outputs: S2 carries the master (+ its phones on 3/4), the DDJ's phones go through a ring buffer
        self.cfg_a = OutputDeviceConfig(S2_ID, "fake-a", True, channel_count=4, buffer_frames=block)
        self.cfg_b = OutputDeviceConfig(DDJ_ID, "fake-b", False, channel_count=4, buffer_frames=block)
        self._tracking_guard()
        self.mixer.add_cue_bus(S2_ID) if S2_ID not in self.mixer.cue_buses else None
        self.mixer.add_cue_bus(DDJ_ID) if DDJ_ID not in self.mixer.cue_buses else None
        self.ring_b = RingBuffer(self.engine.samplerate, ring_target_frames(block))
        self.engine._ring_buffers[DDJ_ID] = self.ring_b
        self.cb_primary = self.engine._make_primary_callback(self.cfg_a, 4)
        self.cb_secondary = self.engine._make_secondary_callback(self.cfg_b, self.ring_b, 4)
        self.callback_exceptions: list[str] = []

        self._build_actions()

    # ---- plumbing ---------------------------------------------------------------------
    def _tracking_guard(self):
        """Keep the engine's real `_guarded` (counts errors, outputs silence) but ALSO record
        the traceback, which the real one only logs every 5 s."""
        real = self.engine._guarded
        outer = self

        def guard(callback):
            def spy(outdata, frames, time_info, status):
                try:
                    callback(outdata, frames, time_info, status)
                except Exception:
                    outer.callback_exceptions.append(traceback.format_exc())
                    raise
            return real(spy)

        self.engine._guarded = guard

    def _ui_action(self, name, deck_id, value):
        self.ui_actions.append((name, deck_id, value))
        del self.ui_actions[:-50]
        if self.ui_sink is not None:
            self.ui_sink(name, deck_id, value)

    BIPOLAR = {Action.TEMPO_FADER, Action.EQ_LOW, Action.EQ_MID, Action.EQ_HIGH, Action.FILTER, Action.CROSSFADER}
    UNIPOLAR = {Action.TRIM_GAIN, Action.CHANNEL_VOLUME, Action.MASTER_VOLUME, Action.HEADPHONE_VOLUME,
                Action.HEADPHONE_MIX}

    def _dispatch_event(self, session):
        """What a driver emits goes through here: the event itself must be sane (finite,
        in the documented range) before the session sees it."""
        def on_event(event):
            v = event.value
            if not math.isfinite(v):
                self.fail(f"driver emitted a non-finite value: {event}")
                return
            if event.action in self.BIPOLAR and not -1.0 - EPS <= v <= 1.0 + EPS:
                self.fail(f"driver emitted {event.action.name} = {v}, outside -1..1")
            if event.action in self.UNIPOLAR and not -EPS <= v <= 1.0 + EPS:
                self.fail(f"driver emitted {event.action.name} = {v}, outside 0..1")
            if event.action is Action.JOG_MOVE and abs(v) > 30:
                self.fail(f"driver emitted a jog move of {v}")
            session.handle(event)
        return on_event

    def fail(self, msg: str):
        key = re.sub(r"[-+]?\d+(\.\d+)?(e[-+]?\d+)?", "#", msg.split("\n")[0])
        if key in self._seen_failures:      # one report per kind of failure (the state stays broken for a while)
            return
        self._seen_failures.add(key)
        self.violations.append(f"seed={self.seed} block={self.blocks} actions={self.actions_done}: {msg}\n"
                               f"  recent: {self.action_log[-12:]}")

    # ---- audio ------------------------------------------------------------------------
    def tick(self, frames: int | None = None):
        frames = frames or self.block
        out = np.zeros((frames, 4), dtype=np.float32)
        errs = self.engine.callback_errors
        was_recording = self.engine.recorder.is_recording
        self.cb_primary(out, frames, None, None)
        out2 = np.zeros((frames, 4), dtype=np.float32)
        self.cb_secondary(out2, frames, None, None)
        self.blocks += 1
        self.sim_frames += frames
        if was_recording:
            self.rec_frames_pushed += frames
        if self.engine.callback_errors != errs:
            self.fail("audio callback raised:\n" + (self.callback_exceptions[-1] if self.callback_exceptions else "?"))
        self.check_block(out, out2)
        return out

    def check_block(self, out, out2):
        for name, arr in (("primary", out), ("secondary", out2)):
            if not np.all(np.isfinite(arr)):
                self.fail(f"non-finite samples in {name} output")
                self.recover_nonfinite()
        if self.mixer.limiter_enabled and not self.threaded:   # (threaded: the flag may flip between callback and check)
            peak = float(np.max(np.abs(out[:, :2])))
            if peak > 1.0 + EPS:
                self.fail(f"master output {peak} exceeds 1.0 with the limiter on")

    def recover_nonfinite(self):
        """After a failure report, scrub the DSP state so one NaN does not flood the log."""
        for d in self.mixer.decks.values():
            try:
                d.eq.update()
                d.filter.update()
                d._chain = type(d._chain)(d.eq, d.filter)
            except Exception:  # noqa: BLE001
                pass

    # ---- invariants on state ----------------------------------------------------------
    def check_state(self, post_tick: bool = True):
        m = self.mixer
        for deck_id, d in m.decks.items():
            where = f"deck {deck_id}"
            st_ = self.stats
            if d.playing:
                st_["playing"] += 1
                if d.synced:
                    st_["playing_synced"] += 1
                if d.keylock:
                    st_["playing_keylock"] += 1
                if d.loop_active:
                    st_["playing_looping"] += 1
                if d.scratching:
                    st_["scratching"] += 1
            dur = d.duration_sec
            pos = d.position_sec
            if not math.isfinite(pos) or pos < -EPS or pos > dur + 0.1:
                self.fail(f"{where}: position {pos} outside [0, {dur}]")
            if not (-1.0 <= d.tempo_percent <= 1.0) or not math.isfinite(d.tempo_percent):
                self.fail(f"{where}: tempo_percent {d.tempo_percent}")
            if not (0 < d.pitch_range <= 1.0) or not math.isfinite(d.pitch_range):
                self.fail(f"{where}: pitch_range {d.pitch_range}")
            r = d.reader
            if r is not None:
                if not math.isfinite(r.rate) or abs(r.rate) > 8.5:
                    self.fail(f"{where}: reader rate {r.rate}")
                if not math.isfinite(r.position):
                    self.fail(f"{where}: reader position {r.position}")
            eff = d.effective_bpm
            if not math.isfinite(eff) or eff < 0:
                self.fail(f"{where}: effective bpm {eff}")
            g = d.beat_grid
            if g is not None:
                if not (math.isfinite(g.bpm) and g.bpm > 0 and math.isfinite(g.first_beat_sec)
                        and math.isfinite(g.beat_period_sec) and g.beat_period_sec > 0):
                    self.fail(f"{where}: bad grid {g}")
                elif abs(g.bpm * g.beat_period_sec - 60.0) > 1e-3:
                    self.fail(f"{where}: grid bpm/period mismatch {g}")
                elif d.track is not None and not (GRID_BPM_RANGE[0] <= g.bpm <= GRID_BPM_RANGE[1]):
                    self.fail(f"{where}: grid bpm {g.bpm} out of range")
            loop = d.loop
            if loop is not None:
                if not (math.isfinite(loop.start_sec) and math.isfinite(loop.end_sec)
                        and loop.start_sec < loop.end_sec and loop.start_sec >= -EPS):
                    self.fail(f"{where}: invalid loop {loop}")
                elif d.track is not None and loop.end_sec > dur + EPS and d.loop_active:
                    self.fail(f"{where}: active loop {loop} reaches past the track end {dur}")
            if post_tick and d.playing and not d.loop_active and not d.scratching and dur > 0 and pos >= dur - 1e-6:
                self.fail(f"{where}: still 'playing' at the very end of the track")
            if d.track is None and (d.playing or d.loop_active):
                self.fail(f"{where}: playing={d.playing} loop_active={d.loop_active} loop={d.loop} with no track")
            for idx, cue in d.hot_cues.items():
                if not (1 <= idx <= MAX_HOT_CUES) or cue.index != idx:
                    self.fail(f"{where}: hot cue index {idx}/{cue.index}")
                if not math.isfinite(cue.position_sec) or cue.position_sec < -EPS or cue.position_sec > dur + 0.1:
                    self.fail(f"{where}: hot cue {idx} at {cue.position_sec} outside track {dur}")
            for label, v in (("trim", d.trim_gain), ("meter", getattr(d.meter, "level", 0.0))):
                if not math.isfinite(v):
                    self.fail(f"{where}: {label} {v}")
            # sync consistency
            if d.synced:
                if d.track is None:
                    self.fail(f"{where}: synced with no track")
                if d.sync_master is not None and post_tick:
                    mst = m.decks.get(d.sync_master)
                    if mst is None or mst is d or mst.track is None or not mst.beat_grid:
                        self.fail(f"{where}: synced to unusable master {d.sync_master}")
                    elif d.beat_grid and abs(d.tempo_percent) < 0.999:
                        want = mst.effective_bpm * d.sync_octave
                        if abs(d.effective_bpm - want) > 0.05:
                            self.fail(f"{where}: synced at {d.effective_bpm:.3f} bpm but master {d.sync_master} "
                                      f"x{d.sync_octave} is {want:.3f} [deck grid {d.beat_grid.bpm} tempo {d.tempo_percent} "
                                      f"range {d.pitch_range} synced_to {d._sync_master_bpm}; master grid {mst.beat_grid.bpm} "
                                      f"tempo {mst.tempo_percent} range {mst.pitch_range}; master_id now {m.sync_master_id()}; "
                                      f"playing {[x.deck_id for x in m.decks.values() if x.playing]}; "
                                      f"all synced {[(x.deck_id, x.sync_master, x.synced) for x in m.decks.values()]}]")
            elif d.sync_master is not None:
                self.fail(f"{where}: sync_master {d.sync_master} while not synced")
            st = m.snapshot(deck_id)
            if st.is_sync_master and not any(o.synced and o.sync_master == deck_id for o in m.decks.values()):
                self.fail(f"{where}: MASTER badge with no followers")
            if st.sync_master == deck_id:
                self.fail(f"{where}: follows itself")
            for mode in (Action.PAD_MODE_HOTCUE, Action.PAD_MODE_LOOP, Action.PAD_MODE_BEATJUMP):
                try:
                    led = compute_deck_led_state(d, mode)
                    _ = (led.playing, led.cue_lit, led.keylock)
                except Exception:  # noqa: BLE001
                    self.fail(f"{where}: LED state raised\n{traceback.format_exc()}")
        for cid, bus in m.cue_buses.items():
            for label, v in (("volume", bus.volume), ("mix", bus.mix)):
                if not math.isfinite(v):
                    self.fail(f"cue bus {cid}: {label} {v}")
        if not math.isfinite(m.master_gain):
            self.fail("master gain not finite")
        for cid, pos in m.crossfader_positions.items():
            if not math.isfinite(pos):
                self.fail(f"crossfader {cid} = {pos}")

    # ---- random value helpers ---------------------------------------------------------
    def val(self, lo: float, hi: float, nan_ok: bool = False) -> float:
        r = self.rng.random()
        if r < 0.3:
            return self.rng.choice([lo, hi, (lo + hi) / 2, 0.0 if lo <= 0 <= hi else lo])
        if self.hostile and r < 0.4:
            return self.rng.choice([lo - 1.0, hi + 1.0, 1e6, -1e6, 1e-300, -0.0] + ([math.nan, math.inf, -math.inf] if self.nasty and nan_ok else []))
        return self.rng.uniform(lo, hi)

    def deck_id(self) -> str:
        return self.rng.choice(DECK_IDS)

    def deck(self):
        return self.mixer.decks[self.deck_id()]

    def make_grid(self):
        r = self.rng.random()
        if r < 0.15:
            return None
        bpm = self.rng.choice([60.0, 70.0, 90.0, 120.0, 124.0, 128.0, 140.0, 174.0, 200.0, self.rng.uniform(55, 205)])
        return BeatGrid(bpm=bpm, first_beat_sec=self.rng.uniform(0, 60.0 / bpm * 4), beat_period_sec=60.0 / bpm)

    # ---- actions ----------------------------------------------------------------------
    def _build_actions(self):
        A: list[tuple[float, str, callable]] = []

        def add(weight, name):
            def deco(fn):
                A.append((weight, name, fn))
                return fn
            return deco

        rng = self.rng

        @add(3, "load")
        def _():
            d = self.deck()
            tr = rng.choice(self.tracks)
            grid = self.make_grid()
            cues = {}
            for _i in range(rng.randint(0, 3)):
                idx = rng.randint(1, 8)
                cues[idx] = HotCue(idx, rng.uniform(0, tr.duration_sec), "#fff")
            loop = None
            if rng.random() < 0.2:
                s = rng.uniform(0, max(0.01, tr.duration_sec - 0.2))
                loop = LoopRegion(s, s + rng.uniform(0.05, 2.0))
            d.load(tr, beat_grid=grid, hot_cues=cues, loop=loop, auto_gain=rng.choice([1.0, 0.5, 1.5]))
            if rng.random() < 0.6:
                d.play()
            self.mixer.channels[d.deck_id].volume = rng.choice([1.0, 1.0, 0.0, rng.random()])

        @add(0.5, "unload")
        def _():
            self.deck().unload()
            # (the UI clears sync together with the track; mimic what MainWindow does for an eject)

        @add(2, "play_pause")
        def _():
            self.deck().play_pause_toggle()

        @add(2, "cue_press_release")
        def _():
            d = self.deck()
            d.cue_button_press()
            if rng.random() < 0.7:
                d.cue_button_release()

        @add(3, "tempo")
        def _():
            self.deck().set_tempo_percent(self.val(-1.0, 1.0))

        @add(1, "pitch_range")
        def _():
            d = self.deck()
            if rng.random() < 0.5:
                d.cycle_pitch_range()
            else:
                d.set_pitch_range(rng.choice(PITCH_RANGES))

        @add(1, "keylock_quantize")
        def _():
            d = self.deck()
            d.set_keylock(rng.random() < 0.5)
            d.set_quantize(rng.random() < 0.5)

        @add(3, "hotcue")
        def _():
            d = self.deck()
            idx = rng.randint(1, 8)
            op = rng.choice(["set", "trigger", "release", "delete", "set"])
            if op == "set":
                d.set_hot_cue(idx)
            elif op == "trigger":
                d.trigger_hot_cue(idx)
            elif op == "release":
                d.hot_cue_release(idx)
            else:
                d.delete_hot_cue(idx)

        @add(4, "loop")
        def _():
            d = self.deck()
            op = rng.choice(["in", "out", "toggle", "halve", "double", "beats", "beats", "in_out"])
            if op == "in":
                d.loop_in()
            elif op == "out":
                d.loop_out()
            elif op == "toggle":
                d.loop_toggle()
            elif op == "halve":
                d.loop_halve()
            elif op == "double":
                d.loop_double()
            elif op == "beats":
                d.set_loop_beats(rng.choice([1 / 32, 0.25, 0.5, 1, 2, 4, 8, 16, 32, 64, 128]))
            else:
                d.loop_in()
                d.loop_out()

        @add(3, "beatjump")
        def _():
            self.deck().beatjump(rng.choice([-64, -16, -4, -1, -0.5, 0.5, 1, 4, 16, 64, 1000, -1000]))

        @add(2, "seek_by")
        def _():
            self.deck().seek_by(self.val(-30.0, 30.0))

        @add(2, "scratch")
        def _():
            d = self.deck()
            op = rng.choice(["start", "move", "move", "stop", "search", "bend", "nudge"])
            if op == "start":
                d.scratch_start()
            elif op == "move":
                d.scratch_move(self.val(-5.0, 5.0))
            elif op == "stop":
                d.scratch_stop()
            elif op == "search":
                d.search(self.val(-3.0, 3.0), rng.choice([1.0, 4.0]))
            elif op == "bend":
                d.jog_bend(self.val(-3.0, 3.0))
            else:
                d.nudge(self.val(-0.2, 0.2))

        @add(4, "grid")
        def _():
            d = self.deck()
            op = rng.choice(["nudge", "shift", "downbeat", "bpm", "scale", "undo", "reset", "analysed", "manual", "tap",
                             "bpm", "scale"])
            if op == "nudge":
                d.nudge_grid(self.val(-0.5, 0.5))
            elif op == "shift":
                d.shift_grid_ms(rng.choice([-10, -1, 1, 10, 100, -100]))
            elif op == "downbeat":
                d.set_downbeat_here()
            elif op == "bpm":
                d.adjust_bpm(rng.choice([-10, -0.1, -0.01, 0.01, 0.1, 10, 500, -500]))
            elif op == "scale":
                d.scale_bpm(rng.choice([2.0, 0.5, 2.0, 0.5]))
            elif op == "undo":
                d.undo_grid()
            elif op == "reset":
                d.reset_grid()
            elif op == "analysed":
                g = self.make_grid()
                if g:
                    d.apply_analysed_grid(g)
            elif op == "manual":
                d.set_manual_bpm(rng.uniform(60, 200))
            else:
                d.record_tap(rng.uniform(0, 100))

        @add(3, "sync")
        def _():
            did = self.deck_id()
            if rng.random() < 0.8:
                self.mixer.toggle_sync(did)
            else:
                self.mixer.sync_deck(did)

        @add(3, "mixer_knobs")
        def _():
            d = self.deck()
            ch = self.mixer.channels[d.deck_id]
            k = rng.choice(["low", "mid", "high", "filter", "trim", "vol"])
            v = self.val(-1.0, 1.0)
            if k in ("low", "mid", "high"):
                setattr(d.eq, f"{k}_gain", v)
                d.eq.update()
            elif k == "filter":
                d.filter.position = v
                d.filter.update()
            elif k == "trim":
                d.trim_gain = abs(v) * 2.0
            else:
                ch.volume = abs(v)

        @add(2, "crossfader_master")
        def _():
            k = rng.choice(["xf", "xf", "curve", "master", "limiter", "assign"])
            if k == "xf":
                for pid in list(self.mixer.crossfader_positions):
                    self.mixer.crossfader_positions[pid] = self.val(-1.0, 1.0)
            elif k == "curve":
                self.mixer.crossfader_curve = rng.choice(list(CrossfaderCurve))
            elif k == "master":
                self.mixer.master_gain = max(0.0, min(1.0, self.val(0.0, 1.0)))
            elif k == "limiter":
                self.mixer.limiter_enabled = rng.random() < 0.85
            else:
                self.mixer.channels[self.deck_id()].xfader_assign = rng.choice(list(XfaderAssign))

        @add(2, "fx")
        def _():
            self.mixer.fx.toggle(rng.randint(0, 3))
            if rng.random() < 0.6:
                d = self.deck()
                d.filter.position = self.val(-1.0, 1.0)
                d.filter.update()

        @add(2, "pfl_cue_bus")
        def _():
            ch = self.mixer.channels[self.deck_id()]
            cid = rng.choice([S2_ID, DDJ_ID])
            k = rng.choice(["pfl", "vol", "mix", "into_main"])
            bus = self.mixer.cue_buses[cid]
            if k == "pfl":
                ch.cue_controllers.symmetric_difference_update({cid})
            elif k == "vol":
                bus.volume = rng.random()
            elif k == "mix":
                bus.mix = rng.random()
            else:
                self.engine._cue_into_main[S2_ID] = rng.random() < 0.5

        @add(0.4, "recording")
        def _():
            rec = self.engine.recorder
            if rec.is_recording and rng.random() < 0.7:
                path = self.engine.stop_recording()
                self.check_recording(path)
            else:
                self.rec_count += 1
                self.engine.start_recording(self.workdir / f"rec{self.rec_count}.wav")
                self.rec_frames_pushed = 0

        @add(8, "controller_event")
        def _():
            self.random_event()

        @add(6, "midi_raw")
        def _():
            self.random_midi()

        @add(6, "hid_raw")
        def _():
            self.random_hid()

        @add(0.5, "unplug")
        def _():             # the controller disappears mid-gesture (jog touched, CUE / pad held, SHIFT down)
            rng.choice(self.sessions).release_all()

        @add(1, "calibrate")
        def _():
            self.random_calibration()

        @add(1, "led_loop")
        def _():
            self.led_cycle()

        self.actions = A
        self._weights = [w for w, _n, _f in A]

    # ---- controller fuzz ----------------------------------------------------------------
    def event_value(self, action: Action) -> float:
        rng = self.rng
        A = Action
        if action is A.CUE:
            return rng.choice([0.0, -1.0, 1.0])
        if action in (A.TEMPO_FADER, A.EQ_LOW, A.EQ_MID, A.EQ_HIGH, A.FILTER, A.CROSSFADER):
            return self.val(-1.0, 1.0, nan_ok=True)
        if action in (A.TRIM_GAIN, A.CHANNEL_VOLUME, A.MASTER_VOLUME, A.HEADPHONE_VOLUME, A.HEADPHONE_MIX):
            return self.val(0.0, 1.0, nan_ok=True)
        if action is A.JOG_TOUCH or action is A.SHIFT:
            return rng.choice([0.0, 1.0])
        if action is A.JOG_MOVE:
            return self.val(-3.0, 3.0, nan_ok=True)
        if action in (A.HOTCUE, A.HOTCUE_DELETE):
            return float(rng.randint(1, 8))
        if action is A.LOOP_BEATS:
            return rng.choice([1 / 32, 0.25, 0.5, 1, 2, 4, 8, 16, 32])
        if action is A.BEATJUMP:
            return float(rng.choice([-32, -16, -8, -4, -1, 1, 4, 8, 16, 32]))
        if action is A.PAD_PRESS:
            return float(rng.choice([rng.randint(0, 7), -rng.randint(1, 8)]))
        if action is A.FX_SELECT:
            return float(rng.randint(0, 3))
        if action in (A.LOOP_SIZE, A.MOVE, A.BROWSE):
            return float(rng.choice([-3, -2, -1, 1, 2, 3]))
        if action in (A.BROWSE_PRESS, A.LOAD, A.ADD_TO_PLAYLIST):
            return rng.choice([0.0, 1.0, -1.0])
        return 0.0

    def random_event(self):
        action = self.rng.choice(list(Action))
        session = self.rng.choice(self.sessions)
        ev = ControllerEvent(self.rng.randint(0, 1), action, self.event_value(action))
        self.action_log.append(f"event {session.controller_id} {ev}")
        session.handle(ev)

    def random_midi(self):
        rng = self.rng
        if rng.random() < 0.7 and self.midi_keys:
            key = rng.choice(self.midi_keys)
            ch, num = key[0], key[1] & 0x7F
        else:
            ch, num = rng.randint(0, 15), rng.randint(0, 127)
        kind = rng.choice(["note_on", "note_off", "control_change", "control_change"])
        vel = rng.choice([0, 1, 63, 64, 65, 126, 127, rng.randint(0, 127)])
        if kind == "control_change":
            msg = mido.Message(kind, channel=ch, control=num, value=vel)
        else:
            msg = mido.Message(kind, channel=ch, note=num, velocity=vel)
        self.action_log.append(f"midi {msg}")
        self.ddj_driver._dispatch(msg)

    def random_hid(self):
        rng = self.rng
        n = rng.choice([16, 31, 32, 64, 80, 91, 128])
        rid = rng.choice([0x01, 0x02, 0x03, 0x01, 0x01, rng.randint(0, 255)])
        base = getattr(self, "_hid_last", None)
        if base is None or rng.random() < 0.2:
            report = bytearray(rng.getrandbits(8) for _ in range(n))
        else:
            report = bytearray(base)
            for _ in range(rng.randint(1, 6)):
                report[rng.randrange(len(report))] = rng.choice([0, 255, 128, rng.getrandbits(8)])
        report[0] = rid
        self._hid_last = bytes(report)
        self.action_log.append(f"hid {rid:#x} len={len(report)}")
        self.s2_driver.handle_report(bytes(report))

    def random_calibration(self):
        from moum_deck.controllers.calibration import CalibrationError, build_calibration, default_options, part_kind

        rng = self.rng
        if rng.random() < 0.5:
            driver, mapping = self.ddj_driver, self.ddj_mapping
            targets = list(mapping.cc_map.values())
            lo_hi = (0, 127)
        else:
            driver, mapping = self.s2_driver, self.s2_driver.mapping
            targets = list(mapping.bindings)
            lo_hi = (0, 255)
        if not targets:
            return
        target = rng.choice(targets)
        if rng.random() < 0.1:
            driver.set_calibration(target, None)
            return
        kind = part_kind(target)
        a, b = rng.randint(*lo_hi), rng.randint(*lo_hi)
        captures = {"min": a, "max": b, "ctr": rng.randint(min(a, b), max(a, b)) if rng.random() < 0.6 else None,
                    "turn": rng.choice([-3, 3]), "rev": rng.choice([-100, 4, 40, 200])}
        options = default_options(kind)
        if rng.random() < 0.3:
            options["reversed"] = rng.random() < 0.5
        try:
            cal = build_calibration(kind, captures, options)
        except CalibrationError:
            return
        driver.set_calibration(target, cal)

    def led_cycle(self):
        manager_like = [(0, self.mixer.decks["1"]), (1, self.mixer.decks["2"])]
        for slot, deck in manager_like:
            state = compute_deck_led_state(deck, self.s2.pad_mode[slot])
            try:
                self.s2_driver.update_leds(slot, state)
            except Exception:  # noqa: BLE001
                self.fail("S2 update_leds raised\n" + traceback.format_exc())

    # ---- recording check ------------------------------------------------------------------
    def check_recording(self, path):
        if path is None:
            self.fail("stop_recording returned no path while recording")
            return
        info = sf.info(str(path))
        if self.threaded or not self.count_rec_frames:   # the pushed-frames counter is not synchronised there
            return
        if info.frames > self.rec_frames_pushed + 1:
            self.fail(f"recording has {info.frames} frames but only {self.rec_frames_pushed} were pushed")
        lost = self.engine.recorder.dropped_blocks * max(self.block_sizes)
        if info.frames < self.rec_frames_pushed - lost - 1:
            self.fail(f"recording lost frames: {info.frames} of {self.rec_frames_pushed}")
        data, _ = sf.read(str(path))
        if len(data) and (not np.all(np.isfinite(data)) or np.max(np.abs(data)) > 1.0):
            self.fail("recording has non-finite / out-of-range samples")

    # ---- driver loop ------------------------------------------------------------------------
    def step(self):
        _w, name, fn = self.rng.choices(self.actions, weights=self._weights)[0]
        self.action_log.append(name)
        try:
            fn()
        except Exception:  # noqa: BLE001
            self.fail(f"action {name} raised\n{traceback.format_exc()}")
        self.actions_done += 1
        del self.action_log[:-200]

    def run(self, sim_seconds: float, check_every: int = 1, tick_every: tuple[int, int] = (1, 6), strict: bool = False,
            mem_probe: bool = False, progress=None):
        """Interleave actions and audio blocks until `sim_seconds` of audio were rendered."""
        target = int(sim_seconds * self.engine.samplerate)
        next_check = 0
        # warm-up so that lazily built tables do not count as growth
        if mem_probe:
            tracemalloc.start()
        mem_marks: list[tuple[float, int]] = []
        while self.sim_frames < target:
            for _ in range(self.rng.randint(*tick_every)):
                self.step()
                if strict:
                    self.check_state(post_tick=False)
            if self.rng.random() < 0.02:        # a few block-size changes (not while recording)
                if not self.engine.recorder.is_recording:
                    self.block = self.rng.choice(self.block_sizes)
            for _ in range(self.rng.randint(1, 4)):
                self.tick(self.block)
            next_check += 1
            if next_check % check_every == 0:
                self.check_state()
            if mem_probe and self.blocks % 20000 == 0:
                gc.collect()
                mem_marks.append((self.sim_frames / self.engine.samplerate, tracemalloc.get_traced_memory()[0]))
            if progress and self.blocks % 5000 == 0:
                progress(self)
            if len(self.violations) > (0 if self.stop_on_violation else 25):
                break
        if mem_probe:
            gc.collect()
            mem_marks.append((self.sim_frames / self.engine.samplerate, tracemalloc.get_traced_memory()[0]))
            tracemalloc.stop()
        self.mem_marks = mem_marks
        return self.violations

    def run_threaded(self, wall_seconds: float, pace: float = 0.0):
        """Like the real thing: the audio callback runs on its own thread while this (the
        'UI / controller') thread keeps changing deck state. Only what must hold at every
        instant is checked (callback exceptions, finite audio); state invariants after the end."""
        import time as _time

        self.threaded = True
        stop = threading.Event()

        def audio():
            while not stop.is_set():
                try:
                    self.tick(self.block)
                except Exception:  # noqa: BLE001
                    self.fail("tick raised: " + traceback.format_exc())
                    return
                if pace:
                    _time.sleep(pace)

        def reader():
            """The GUI / LED threads: they only READ deck state while the others change it."""
            decks = list(self.mixer.decks.values())
            while not stop.is_set():
                try:
                    for d in decks:
                        for mode in (Action.PAD_MODE_HOTCUE, Action.PAD_MODE_LOOP, Action.PAD_MODE_BEATJUMP):
                            compute_deck_led_state(d, mode)
                        self.mixer.snapshot(d.deck_id)
                        _ = (d.position_sec, d.effective_bpm, d.grid_offset_ms(), d.grid_edited(), dict(d.hot_cues))
                        loop = d.loop
                        if loop is not None:
                            _ = loop.end_sec - loop.start_sec
                    self.led_cycle()
                except Exception:  # noqa: BLE001
                    self.fail("reader thread raised: " + traceback.format_exc())
                    return
                _time.sleep(0.0005)

        t = threading.Thread(target=audio, name="chaos-audio", daemon=True)
        t.start()
        t2 = threading.Thread(target=reader, name="chaos-reader", daemon=True)
        t2.start()
        end = _time.time() + wall_seconds
        try:
            while _time.time() < end and len(self.violations) < 25:
                self.step()
                if self.rng.random() < 0.2:
                    _time.sleep(0.0005)
        finally:
            stop.set()
            t.join(10)
            t2.join(10)
        self.tick(self.block)
        self.check_state()
        return self.violations

    def finish(self):
        if self.engine.recorder.is_recording:
            self.check_recording(self.engine.stop_recording())
        self.engine.close()
        stray = [t.name for t in threading.enumerate() if t.name == "recorder-writer" and t.is_alive()]
        if stray:
            self.fail(f"recorder writer thread(s) still running: {stray}")
        return self.violations
