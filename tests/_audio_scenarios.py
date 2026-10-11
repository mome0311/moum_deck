"""Deterministic 4-deck scenarios used by the audio golden-output regression tests
(tests/test_audio_golden.py) and by the performance benchmark. Self-contained: synthetic
tracks only, no files, no wall-clock dependence."""
from __future__ import annotations

import numpy as np

from moum_deck.audio.analysis import BeatGrid
from moum_deck.audio.decode import LoadedTrack
from moum_deck.audio.engine import Mixer, XfaderAssign

SR = 44100
BLOCKS = 16


def make_track(seed: int, dur: float = 60.0, sr: int = SR):
    rng = np.random.default_rng(seed)
    n = int(sr * dur)
    t = np.arange(n) / sr
    bpm = 120 + 3 * seed
    beat = (t * bpm / 60) % 1.0
    kick = np.sin(2 * np.pi * 60 * beat * 0.4) * np.exp(-beat * 12)
    sig = (0.5 * kick + 0.15 * np.sin(2 * np.pi * (220 + 55 * seed) * t)
           + 0.1 * rng.standard_normal(n) * np.exp(-((beat * 2) % 1) * 6))
    sig += 0.1 * np.sin(2 * np.pi * 1500 * t + 3 * np.sin(2 * np.pi * 0.5 * t))
    left = sig.astype(np.float32)
    right = np.roll(sig, 37).astype(np.float32)
    return LoadedTrack(samples=np.column_stack([left, right]), samplerate=sr, duration_sec=dur, path="x"), bpm


TEMPOS = [0.4, -0.5, 0.25, 0.7]
EQS = [(0.3, -0.5, 0.2), (-1, 0, 0.5), (0, 0.4, -0.3), (0.5, 0.5, 0.5)]
FILTERS = [0.3, -0.3, 0.6, -0.7]


def build(name: str) -> Mixer:
    """name: plain | keylock | mixed | fx0..fx3 | scratch | loop | loop_keylock | sync"""
    m = Mixer(["1", "2", "3", "4"])
    for c in ("A", "B"):
        m.add_cue_bus(c)
    m.cue_buses["A"].mix = 0.5
    m.cue_buses["B"].mix = 0.0
    for i, d in enumerate("1234"):
        track, bpm = make_track(i)
        deck = m.decks[d]
        deck.load(track, beat_grid=BeatGrid(bpm=bpm, first_beat_sec=0.0, beat_period_sec=60.0 / bpm))
        ch = m.channels[d]
        ch.volume = 0.8
        ch.pair_id = "A" if i < 2 else "B"
        ch.xfader_assign = [XfaderAssign.A, XfaderAssign.B, XfaderAssign.A, XfaderAssign.B][i]
        ch.cue_controllers.add("A" if i % 2 == 0 else "B")
        deck.reader.seek(SR * 10.0 * (i + 1))
        deck.play()
        if name != "plain":
            deck.set_tempo_percent(TEMPOS[i])
        if name in ("keylock", "mixed", "scratch", "sync", "loop_keylock") or name.startswith("fx"):
            deck.set_keylock(name == "keylock" or i != 1)
        if name not in ("plain", "sync"):
            deck.eq.low_gain, deck.eq.mid_gain, deck.eq.high_gain = EQS[i]
            deck.eq.update()
            deck.filter.position = FILTERS[i]
            deck.filter.update()
    if name.startswith("fx"):
        m.fx.selected = int(name[2:])
    if name == "sync":
        m.decks["2"].sync_master = "1"
        m.decks["2"].sync_to_bpm(m.decks["1"].effective_bpm, None)
    if name in ("loop", "loop_keylock"):
        for d in "13":
            deck = m.decks[d]
            deck.set_loop_beats(1.0)
    return m


def render(name: str, block: int = 512, blocks: int = BLOCKS):
    """-> (master (blocks*block, 2), cueA, cueB), float32"""
    m = build(name)
    ms, ca, cb = [], [], []
    for k in range(blocks):
        if name == "scratch":
            m.decks["3"].scratch_move(0.01 if (k // 4) % 2 == 0 else -0.01)
            m.decks["4"].scratch_move(0.02)
        if k == blocks // 2:        # knobs move mid-run (coefficient changes, FX engage)
            m.decks["1"].eq.high_gain = -0.8
            m.decks["1"].eq.update()
            m.decks["2"].filter.position = 0.0
            m.decks["2"].filter.update()
            m.decks["3"].filter.position = -0.5
            m.decks["3"].filter.update()
        master, cues = m.tick(block)
        ms.append(master.copy()); ca.append(cues["A"].copy()); cb.append(cues["B"].copy())
    return np.concatenate(ms), np.concatenate(ca), np.concatenate(cb)


NAMES = ["plain", "keylock", "mixed", "fx0", "fx1", "fx2", "fx3", "scratch", "loop", "loop_keylock", "sync"]
