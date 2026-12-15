"""Synthetic test tracks with known beats and bar lines, for measuring the beat-grid analysis
(tests/test_grid_structure.py, tools/grid_benchmark.py).

Each track returns (stereo float32, samplerate, truth) where truth has
  beats:  true beat times (s), including drift / human timing
  downbeats: true bar starts (s)
  bpm: the tempo a DJ would call it (mean tempo)
  name / kind
The material imitates what the analysis meets in practice: four-on-the-floor dance music
with drumless intros and breakdowns, half-time and breakbeat patterns (dubstep, DnB),
boom-bap hip-hop, and live-played drums with human timing and slow tempo drift (no sub
kick, room reverb). Chords change on bar lines and crashes mark phrase starts, as in real
arrangements; a few tracks start on a pickup (not on beat 1) or after silence.
"""
from __future__ import annotations

import numpy as np

SR = 44100


def _env(n, tau):
    return np.exp(-np.arange(n) / (tau * SR))


def kick_electronic(rng, gain=1.0):
    n = int(SR * 0.3)
    t = np.arange(n) / SR
    ph = 2 * np.pi * (48 * t + (170 - 48) * 0.03 * (1 - np.exp(-t / 0.03)))
    y = np.sin(ph) * _env(n, 0.10)
    m = int(0.004 * SR)
    y[:m] += rng.standard_normal(m) * _env(m, 0.001) * 0.25
    return (y * gain).astype(np.float32)


def kick_acoustic(rng, gain=1.0):
    n = int(SR * 0.2)
    t = np.arange(n) / SR
    ph = 2 * np.pi * (70 * t + (110 - 70) * 0.02 * (1 - np.exp(-t / 0.02)))
    y = np.sin(ph) * _env(n, 0.06) * 0.8
    m = int(0.006 * SR)
    beater = np.diff(rng.standard_normal(m + 1)) * _env(m, 0.0015) * 0.35
    y[:m] += beater
    return (y * gain).astype(np.float32)


def snare(rng, gain=1.0, clap=False):
    n = int(SR * 0.25)
    t = np.arange(n) / SR
    noise = np.diff(rng.standard_normal(n + 1))
    if clap:
        e = np.zeros(n)
        for d in (0.0, 0.009, 0.018):
            i = int(d * SR)
            e[i:] += _env(n - i, 0.012 if d < 0.018 else 0.06)
        y = noise * e * 0.25
    else:
        y = noise * _env(n, 0.07) * 0.3 + np.sin(2 * np.pi * 185 * t) * _env(n, 0.04) * 0.35
    return (y * gain).astype(np.float32)


def hat(rng, gain=1.0, open_=False):
    n = int(SR * (0.25 if open_ else 0.06))
    y = np.diff(np.diff(rng.standard_normal(n + 2)))
    return (y * _env(n, 0.08 if open_ else 0.012) * 0.10 * gain).astype(np.float32)


def crash(rng, gain=1.0):
    n = int(SR * 1.8)
    y = np.diff(rng.standard_normal(n + 1)) * _env(n, 0.6) * 0.18
    return (y * gain).astype(np.float32)


_CHORDS = [  # root, minor? (semitones from A2 = 110 Hz)
    (0, True), (8, False), (3, False), (10, False),
    (5, True), (0, True), (7, False), (3, False),
]


class Song:
    """Collects events on a tempo map; renders drums, bass and chords."""

    def __init__(self, dur, bpm, seed, drift=0.0, jitter_ms=0.0, start=0.2, pickup=0,
                 swing=0.0):
        self.rng = np.random.default_rng(seed)
        self.dur, self.n = dur, int(dur * SR)
        self.x = np.zeros(self.n, np.float32)
        # tempo map: bpm(t) linear from bpm*(1-drift/2) to bpm*(1+drift/2) over the beats
        beats = []
        t = start
        k = 0
        while t < dur + 1:
            beats.append(t)
            frac = min(1.0, t / dur)
            b = bpm * (1 - drift / 2 + drift * frac)
            t += 60.0 / b
            k += 1
        self.grid = np.array(beats)                  # ideal (un-jittered) beat times
        self.jitter = jitter_ms / 1000.0
        self.pickup = pickup                         # grid beat 0 is beat (pickup+1) of a bar
        self.swing = swing
        self.bpm = bpm

    def beat_no(self, i):        # 0 = downbeat
        return (i + self.pickup) % 4

    def t_of(self, i, frac=0.0):
        if i + 1 >= len(self.grid):
            return None
        g = self.grid
        return g[i] + frac * (g[i + 1] - g[i])

    def put(self, sig, t, gain=1.0, human=True):
        if t is None:
            return
        if human and self.jitter:
            t = t + self.rng.normal(0, self.jitter)
        i = int(round(t * SR))
        if 0 <= i < self.n:
            e = min(self.n, i + len(sig))
            self.x[i:e] += gain * sig[:e - i]

    def chords(self, a, b, gain=0.06, bass=True):
        """Pad chord per bar from beat a to b (bar lines from beat_no)."""
        for i in range(a, b):
            if self.beat_no(i) != 0:
                continue
            t0 = self.t_of(i)
            t1 = self.t_of(min(i + 4, len(self.grid) - 2))
            if t0 is None or t1 is None or t0 >= self.dur:
                continue
            bar = (i + self.pickup) // 4
            root, minor = _CHORDS[bar % len(_CHORDS)]
            f0 = 110 * 2 ** (root / 12)
            n = int((t1 - t0) * SR)
            tt = np.arange(n) / SR
            att = np.minimum(1, tt / 0.02) * np.minimum(1, (t1 - t0 - tt) / 0.05).clip(0, 1)
            y = np.zeros(n)
            for semi in (12, 12 + (3 if minor else 4), 19, 24):
                f = f0 * 2 ** (semi / 12)
                y += np.sign(np.sin(2 * np.pi * f * tt)) * 0.25 + np.sin(2 * np.pi * f * 1.003 * tt) * 0.25
            y *= att * gain
            if bass:
                y += np.sin(2 * np.pi * f0 / 2 * tt) * att * gain * 2.0
            j = int(t0 * SR)
            e = min(self.n, j + n)
            self.x[j:e] += y[:e - j].astype(np.float32)

    def render(self, reverb=0.0):
        x = self.x
        if reverb:
            ir = self.rng.standard_normal(int(SR * 0.6)) * _env(int(SR * 0.6), 0.15) * reverb
            ir[0] = 1.0
            from scipy.signal import fftconvolve
            x = fftconvolve(x, ir)[:self.n].astype(np.float32)
        peak = float(np.max(np.abs(x))) or 1.0
        x = (x / peak * 0.9).astype(np.float32)
        return np.column_stack([x, x])

    def truth(self, name, kind, music_from=0.0):
        g = self.grid[self.grid < self.dur]
        beats = g[g >= music_from - 1e-6]
        idx = np.nonzero(self.grid < self.dur)[0]
        down = np.array([self.grid[i] for i in idx if self.beat_no(i) == 0 and self.grid[i] >= music_from - 1e-6])
        return dict(name=name, kind=kind, beats=beats, downbeats=down, bpm=self.bpm,
                    drift=bool(self.jitter or abs(self.grid[1] - self.grid[0] - (self.grid[-1] - self.grid[-2])) > 1e-4))

    def nbeats(self):
        return int(np.count_nonzero(self.grid < self.dur))


def _crash_on_phrases(s, a, b, every=32, gain=1.0):
    for i in range(a, b):
        if s.beat_no(i) == 0 and ((i + s.pickup) // 4) % (every // 4) == 0:
            s.put(crash(s.rng), s.t_of(i), gain)


def house(bpm=124.0, seed=1, intro_bars=8, pickup=0, dur=90.0, start=0.2):
    s = Song(dur, bpm, seed, start=start, pickup=pickup)
    N = s.nbeats()
    k, cl, h = kick_electronic(s.rng), snare(s.rng, clap=True), hat(s.rng)
    def bar_at(i):            # sections start on a bar line, as in real arrangements
        return i + (-(i + s.pickup)) % 4
    intro = bar_at(intro_bars * 4)
    brk0 = bar_at(N // 2)
    brk1 = brk0 + 32
    for i in range(N):
        drums = not (brk0 <= i < brk1)
        if drums:
            s.put(k, s.t_of(i), human=False)
            if i >= intro:
                s.put(h, s.t_of(i, 0.5), 0.9, human=False)
                if s.beat_no(i) in (1, 3):
                    s.put(cl, s.t_of(i), 0.8, human=False)
    s.chords(intro, N, gain=0.05)
    _crash_on_phrases(s, intro, N)
    return s.render(), SR, s.truth(f"house {bpm:g}", "4つ打ち（ドラムのないブレイクあり）")


def techno_ambient_intro(bpm=132.0, seed=2, dur=100.0):
    """20 s of beatless pad, then kicks + offbeat hats + rumble; bar lines from chords."""
    s = Song(dur, bpm, seed, start=0.0)
    N = s.nbeats()
    k, h, oh = kick_electronic(s.rng), hat(s.rng), hat(s.rng, open_=True)
    first = int(np.searchsorted(s.grid, 20.0))
    first += (-(first + s.pickup)) % 4
    for i in range(first, N):
        s.put(k, s.t_of(i), human=False)
        s.put(oh, s.t_of(i, 0.5), 0.8, human=False)
        s.put(h, s.t_of(i, 0.25), 0.4, human=False)
        s.put(h, s.t_of(i, 0.75), 0.4, human=False)
    # pad before the beat starts: long notes, no attacks on beats
    tt = np.arange(int(20 * SR)) / SR
    s.x[:len(tt)] += (0.05 * np.sin(2 * np.pi * 220 * tt) * np.sin(np.pi * tt / 20) ** 2).astype(np.float32)
    s.chords(first, N, gain=0.04)
    _crash_on_phrases(s, first, N)
    return s.render(), SR, s.truth(f"techno {bpm:g}（20秒の拍のないイントロ）", "イントロに拍なし", music_from=s.grid[first])


def boom_bap(bpm=88.0, seed=3, dur=80.0, jitter_ms=7.0, swing=0.55):
    """Hip-hop: kick on 1 and 3-and, snare on 2 and 4, swung 8th hats, human timing."""
    s = Song(dur, bpm, seed, jitter_ms=jitter_ms, start=0.35)
    N = s.nbeats()
    k, sn = kick_acoustic(s.rng, 1.2), snare(s.rng)
    for i in range(N):
        b = s.beat_no(i)
        if b == 0:
            s.put(k, s.t_of(i))
        if b == 2:
            s.put(k, s.t_of(i, swing), 0.8)
            s.put(k, s.t_of(i), 0.6)
        if b in (1, 3):
            s.put(sn, s.t_of(i), 1.0)
        s.put(hat(s.rng, 0.9), s.t_of(i))
        s.put(hat(s.rng, 0.6), s.t_of(i, swing))
    s.chords(0, N, gain=0.035)
    return s.render(reverb=0.15), SR, s.truth(f"hip-hop {bpm:g}（スイング・人の揺れ）", "ブーンバップ")


def dnb(bpm=174.0, seed=4, dur=70.0):
    """Two-step breakbeat: kick on 1 and 3-and, snare on 2 and 4, fast hats; sub bass."""
    s = Song(dur, bpm, seed, start=0.1)
    N = s.nbeats()
    k, sn = kick_electronic(s.rng, 0.9), snare(s.rng, 1.1)
    for i in range(N):
        b = s.beat_no(i)
        if b == 0:
            s.put(k, s.t_of(i), human=False)
        if b == 2:
            s.put(k, s.t_of(i, 0.5), human=False)
        if b in (1, 3):
            s.put(sn, s.t_of(i), human=False)
        for f in (0.0, 0.5):
            s.put(hat(s.rng, 0.8), s.t_of(i, f), human=False)
    s.chords(16, N, gain=0.04)
    _crash_on_phrases(s, 16, N)
    return s.render(), SR, s.truth(f"drum & bass {bpm:g}", "ブレイクビーツ")


def dubstep(bpm=140.0, seed=5, dur=70.0):
    """Half-time: kick on 1, snare on 3 (sounds like 70), 8th hats at 140."""
    s = Song(dur, bpm, seed, start=0.25)
    N = s.nbeats()
    k, sn = kick_electronic(s.rng), snare(s.rng, 1.2)
    for i in range(N):
        b = s.beat_no(i)
        if b == 0:
            s.put(k, s.t_of(i), human=False)
        if b == 2:
            s.put(sn, s.t_of(i), human=False)
        s.put(hat(s.rng, 0.7), s.t_of(i), human=False)
        s.put(hat(s.rng, 0.4), s.t_of(i, 0.5), human=False)
    s.chords(8, N, gain=0.05)
    _crash_on_phrases(s, 8, N)
    return s.render(), SR, s.truth(f"dubstep {bpm:g}（ハーフタイム）", "ハーフタイム")


def live_band(bpm=118.0, seed=6, dur=90.0, drift=0.025, jitter_ms=10.0, start=1.3, pickup=0):
    """Live rock/funk: acoustic kit, rough timing, tempo creeps up over the song."""
    s = Song(dur, bpm, seed, drift=drift, jitter_ms=jitter_ms, start=start, pickup=pickup)
    N = s.nbeats()
    for i in range(N):
        b = s.beat_no(i)
        if b in (0, 2):
            s.put(kick_acoustic(s.rng, s.rng.uniform(0.8, 1.1)), s.t_of(i))
        if b == 2 and s.rng.random() < 0.4:
            s.put(kick_acoustic(s.rng, 0.7), s.t_of(i, 0.5))
        if b in (1, 3):
            s.put(snare(s.rng, s.rng.uniform(0.85, 1.1)), s.t_of(i))
        s.put(hat(s.rng, s.rng.uniform(0.6, 1.0)), s.t_of(i))
        s.put(hat(s.rng, s.rng.uniform(0.3, 0.6)), s.t_of(i, 0.5))
    s.chords(0, N, gain=0.05)
    _crash_on_phrases(s, 0, N, every=16, gain=0.8)
    return s.render(reverb=0.25), SR, s.truth(
        f"live band {bpm:g}（テンポが{drift * 100:.1f}%上がる・±{jitter_ms:g}ms）", "生ドラム・揺れ")


def disco_live(bpm=112.0, seed=7, dur=90.0):
    """Live disco/funk: four-on-the-floor acoustic kick, snare 2&4, small drift both ways."""
    s = Song(dur, bpm, seed, drift=-0.012, jitter_ms=6.0, start=0.6, pickup=2)
    N = s.nbeats()
    for i in range(N):
        b = s.beat_no(i)
        s.put(kick_acoustic(s.rng, 1.0), s.t_of(i))
        if b in (1, 3):
            s.put(snare(s.rng), s.t_of(i))
        s.put(hat(s.rng, 0.8, open_=True), s.t_of(i, 0.5))
        s.put(hat(s.rng, 0.4), s.t_of(i, 0.25))
        s.put(hat(s.rng, 0.4), s.t_of(i, 0.75))
    s.chords(0, N, gain=0.05)
    _crash_on_phrases(s, 2, N, every=16)
    return s.render(reverb=0.2), SR, s.truth(f"disco {bpm:g}（生演奏・2拍目から始まる）", "生ドラム・揺れ")


def trance_silence(bpm=138.0, seed=8, dur=90.0):
    """3.2 s of silence, then a track that starts on beat 3 (pickup)."""
    s = Song(dur, bpm, seed, start=3.2, pickup=2)
    N = s.nbeats()
    k, h, cl = kick_electronic(s.rng), hat(s.rng, open_=True), snare(s.rng, 0.7, clap=True)
    for i in range(N):
        s.put(k, s.t_of(i), human=False)
        s.put(h, s.t_of(i, 0.5), 0.7, human=False)
        if s.beat_no(i) in (1, 3):
            s.put(cl, s.t_of(i), human=False)
    s.chords(2, N, gain=0.06)
    _crash_on_phrases(s, 2, N)
    return s.render(), SR, s.truth(f"trance {bpm:g}（3.2秒の無音・3拍目から）", "無音・途中の拍から")


def hiphop_slow(bpm=82.0, seed=9, dur=80.0):
    return boom_bap(bpm=bpm, seed=seed, dur=dur, jitter_ms=9.0, swing=0.6)


def house_pickup(bpm=126.0, seed=10):
    return house(bpm=bpm, seed=seed, intro_bars=4, pickup=3, start=0.05)


TRACKS = [house, techno_ambient_intro, boom_bap, hiphop_slow, dnb, dubstep, live_band,
          disco_live, trance_silence, house_pickup,
          lambda: house(bpm=128.0, seed=11, intro_bars=16),
          lambda: live_band(bpm=96.0, seed=12, drift=-0.03, jitter_ms=12.0, start=0.4, pickup=1),
          lambda: boom_bap(bpm=93.0, seed=13, jitter_ms=5.0, swing=0.5),
          lambda: dnb(bpm=172.0, seed=14),
          lambda: live_band(bpm=134.0, seed=15, drift=0.015, jitter_ms=8.0, start=0.8)]


def live_steady(bpm=104.0, seed=21, jitter_ms=12.0, start=0.9, pickup=0, dur=90.0):
    """A tight live drummer: human timing on every hit but no tempo drift."""
    return live_band(bpm=bpm, seed=seed, dur=dur, drift=0.0, jitter_ms=jitter_ms, start=start, pickup=pickup)


# Held-out set: other seeds, tempos and pickups - not used while choosing the thresholds.
CHECK = [
    lambda: house(bpm=122.0, seed=31, intro_bars=8, pickup=1, start=0.4),
    lambda: house(bpm=130.0, seed=32, intro_bars=4),
    lambda: techno_ambient_intro(bpm=127.0, seed=33),
    lambda: boom_bap(bpm=85.0, seed=34, jitter_ms=8.0, swing=0.58),
    lambda: boom_bap(bpm=96.0, seed=35, jitter_ms=6.0, swing=0.5),
    lambda: dnb(bpm=170.0, seed=36),
    lambda: dnb(bpm=176.0, seed=37),
    lambda: dubstep(bpm=150.0, seed=38),
    lambda: trance_silence(bpm=140.0, seed=39),
    lambda: live_steady(bpm=104.0, seed=40),
    lambda: live_steady(bpm=126.0, seed=41, jitter_ms=8.0, pickup=2),
    lambda: live_steady(bpm=88.0, seed=42, jitter_ms=10.0, pickup=3),
    lambda: disco_live(bpm=118.0, seed=43),
    lambda: live_band(bpm=100.0, seed=44, drift=0.01, jitter_ms=8.0),
    lambda: house(bpm=120.0, seed=45, intro_bars=16, pickup=2),
]


def kick_bar_only(bpm=120.0, seed=51, dur=80.0):
    """Only a kick on beat 1 of every bar (plus quiet 8th hats); starts on beat 1."""
    s = Song(dur, bpm, seed, start=0.3)
    N = s.nbeats()
    k = kick_electronic(s.rng)
    for i in range(N):
        if s.beat_no(i) == 0:
            s.put(k, s.t_of(i), human=False)
        s.put(hat(s.rng, 0.5), s.t_of(i, 0.5), human=False)
    s.chords(0, N, gain=0.05)
    return s.render(), SR, s.truth(f"キックだけ {bpm:g}（1拍目始まり）", "キックのみ")


def dnb_halftime(bpm=172.0, seed=52, dur=70.0):
    """Half-time drum & bass: kick on 1, snare on 3, 16th hats (it sounds like 86)."""
    s = Song(dur, bpm, seed, start=0.1)
    N = s.nbeats()
    k, sn = kick_electronic(s.rng, 0.9), snare(s.rng, 1.1)
    for i in range(N):
        b = s.beat_no(i)
        if b == 0:
            s.put(k, s.t_of(i), human=False)
        if b == 2:
            s.put(sn, s.t_of(i), human=False)
        for f in (0.0, 0.25, 0.5, 0.75):
            s.put(hat(s.rng, 0.7 if f in (0.0, 0.5) else 0.45), s.t_of(i, f), human=False)
    s.chords(16, N, gain=0.04)
    _crash_on_phrases(s, 16, N)
    return s.render(), SR, s.truth(f"drum & bass {bpm:g}（ハーフタイム）", "ハーフタイム")


def kick13_snare3(bpm=164.0, seed=53, dur=70.0):
    """Kick on 1 and 3, snare on 3, plain 8th hats (a hard / happy hardcore break)."""
    s = Song(dur, bpm, seed, start=0.2)
    N = s.nbeats()
    k, sn = kick_electronic(s.rng), snare(s.rng, 1.1)
    for i in range(N):
        b = s.beat_no(i)
        if b in (0, 2):
            s.put(k, s.t_of(i), human=False)
        if b == 2:
            s.put(sn, s.t_of(i), human=False)
        s.put(hat(s.rng, 0.6), s.t_of(i, 0.5), human=False)
    s.chords(8, N, gain=0.05)
    _crash_on_phrases(s, 8, N)
    return s.render(), SR, s.truth(f"{bpm:g}（キック1・3、スネア3）", "ハーフタイム")


def hardcore(bpm=164.0, seed=54, dur=70.0):
    """Four-on-the-floor kick at 164, claps on 2 and 4, 16th hats."""
    s = Song(dur, bpm, seed, start=0.15)
    N = s.nbeats()
    k, cl = kick_electronic(s.rng), snare(s.rng, 0.9, clap=True)
    for i in range(N):
        s.put(k, s.t_of(i), human=False)
        if s.beat_no(i) in (1, 3):
            s.put(cl, s.t_of(i), human=False)
        for f in (0.25, 0.5, 0.75):
            s.put(hat(s.rng, 0.5), s.t_of(i, f), human=False)
    s.chords(8, N, gain=0.05)
    _crash_on_phrases(s, 8, N)
    return s.render(), SR, s.truth(f"hardcore {bpm:g}", "4つ打ち")


def jersey(bpm=140.0, seed=55, dur=70.0):
    """Jersey club: bouncing kicks (beat 1, the 'a' of 1, 2-and, 3 and the 'a' of 3), claps on 2 and 4."""
    s = Song(dur, bpm, seed, start=0.25)
    N = s.nbeats()
    k, cl = kick_electronic(s.rng, 1.0), snare(s.rng, 0.9, clap=True)
    for i in range(N):
        b = s.beat_no(i)
        if b == 0:
            s.put(k, s.t_of(i), human=False)
            s.put(k, s.t_of(i, 0.75), 0.8, human=False)
        if b == 1:
            s.put(k, s.t_of(i, 0.5), 0.8, human=False)
            s.put(cl, s.t_of(i), human=False)
        if b == 2:
            s.put(k, s.t_of(i), 0.9, human=False)
            s.put(k, s.t_of(i, 0.75), 0.8, human=False)
        if b == 3:
            s.put(cl, s.t_of(i), human=False)
            s.put(cl, s.t_of(i, 0.5), 0.6, human=False)
        s.put(hat(s.rng, 0.6), s.t_of(i, 0.5), human=False)
    s.chords(8, N, gain=0.05)
    _crash_on_phrases(s, 8, N)
    return s.render(), SR, s.truth(f"jersey club {bpm:g}", "ジャージークラブ")


def kick_808(rng, gain=1.0):
    """A long sub kick (about 50 Hz) with a short click."""
    n = int(SR * 0.45)
    t = np.arange(n) / SR
    ph = 2 * np.pi * (46 * t + 30 * 0.05 * (1 - np.exp(-t / 0.05)))
    y = np.sin(ph) * _env(n, 0.16) * 1.1
    m = int(0.003 * SR)
    y[:m] += rng.standard_normal(m) * _env(m, 0.001) * 0.2      # a little click, as sampled 808s have
    return (y * gain).astype(np.float32)


def snare_deep(rng, gain=1.0):
    """A fat snare / rim with a loud body at 110-170 Hz (it leaks into a kick-band onset)."""
    n = int(SR * 0.3)
    t = np.arange(n) / SR
    body = np.sin(2 * np.pi * (110 * t + 60 * 0.03 * (1 - np.exp(-t / 0.03)))) * _env(n, 0.07) * 0.8
    noise = np.diff(rng.standard_normal(n + 1)) * _env(n, 0.06) * 0.25
    return ((body + noise) * gain).astype(np.float32)


def boom_bap_808(bpm=88.0, seed=71, dur=80.0):
    """Hip-hop with a sub kick on 1 and 3 and a deep snare on 2 and 4 (8th hats)."""
    s = Song(dur, bpm, seed, jitter_ms=5.0, start=0.3)
    N = s.nbeats()
    k, sn = kick_808(s.rng), snare_deep(s.rng, 1.0)
    for i in range(N):
        b = s.beat_no(i)
        if b in (0, 2):
            s.put(k, s.t_of(i))
        if b in (1, 3):
            s.put(sn, s.t_of(i))
        s.put(hat(s.rng, 0.8), s.t_of(i))
        s.put(hat(s.rng, 0.5), s.t_of(i, 0.5))
    s.chords(0, N, gain=0.03)
    return s.render(reverb=0.1), SR, s.truth(f"hip-hop {bpm:g}（808 のキック 1・3、低いスネア）", "ブーンバップ")


def snare_noise(rng, gain=1.0):
    """A snare that is mostly broadband noise (white, with all of its low end): about 25 dB under
    a sub kick in the 30-90 Hz band, but a large jump from a quiet floor."""
    n = int(SR * 0.25)
    return (rng.standard_normal(n) * _env(n, 0.07) * 0.35 * gain).astype(np.float32)


def boom_bap_noisy_snare(bpm=88.0, seed=81, dur=80.0, bass=False):
    """Hip-hop: sub kick on 1 and 3, white-noise snare on 2 and 4, no bass line (a quiet floor)."""
    s = Song(dur, bpm, seed, jitter_ms=4.0, start=0.3)
    N = s.nbeats()
    k, sn = kick_808(s.rng, 1.0), snare_noise(s.rng, 1.0)
    for i in range(N):
        b = s.beat_no(i)
        if b in (0, 2):
            s.put(k, s.t_of(i))
        if b in (1, 3):
            s.put(sn, s.t_of(i))
        s.put(hat(s.rng, 0.6), s.t_of(i, 0.5))
    s.chords(0, N, gain=0.03, bass=bass)
    return s.render(), SR, s.truth(f"hip-hop {bpm:g}（ノイズのスネア・ベースなし）", "ブーンバップ")


def trap(bpm=80.0, seed=91, dur=80.0):
    """Trap felt at half time: the snare lands every 2 beats (1.5 s at 80 BPM), a sub kick on 1 and
    off the beat, 16th hats with rolls. A producer counts it at 80 (not 160): 80 is the answer."""
    s = Song(dur, bpm, seed, jitter_ms=3.0, start=0.3)
    N = s.nbeats()
    k, sn = kick_808(s.rng, 1.0), snare_deep(s.rng, 1.0)
    for i in range(N):
        b = s.beat_no(i)
        if b == 0:
            s.put(k, s.t_of(i))
        if b == 2:
            s.put(k, s.t_of(i, 0.5))
        if b in (1, 3):
            s.put(sn, s.t_of(i))
        for q in range(4):                       # 16th hats (8ths of the 160 count)
            s.put(hat(s.rng, 0.45 + 0.15 * (q == 0)), s.t_of(i, q / 4))
        if b == 3:                               # a roll into the next bar
            for q in (0.75, 0.875):
                s.put(hat(s.rng, 0.4), s.t_of(i, q))
    s.chords(0, N, gain=0.03)
    return s.render(reverb=0.1), SR, s.truth(f"trap {bpm:g}（スネアが2拍ごと・16分ハット）", "トラップ")


# Genre cases added for the bar-phase / octave rules (kept apart from TRACKS and CHECK).
GENRES = [
    lambda: kick_bar_only(),
    lambda: kick_bar_only(bpm=100.0, seed=56),
    lambda: dnb_halftime(),
    lambda: dnb_halftime(bpm=170.0, seed=57),
    lambda: kick13_snare3(),
    lambda: kick13_snare3(bpm=168.0, seed=58),
    lambda: hardcore(),
    lambda: hardcore(bpm=170.0, seed=59),
    lambda: jersey(),
    lambda: jersey(bpm=138.0, seed=60),
    lambda: boom_bap(bpm=86.0, seed=61, jitter_ms=7.0, swing=0.56),
    lambda: dnb(bpm=172.0, seed=62),
    lambda: boom_bap_808(),
    lambda: boom_bap_808(bpm=84.0, seed=72),
    lambda: boom_bap_808(bpm=88.0, seed=73),
    lambda: dnb_halftime(bpm=156.0, seed=74),
    lambda: dnb_halftime(bpm=158.0, seed=75),
    lambda: kick13_snare3(bpm=157.0, seed=76),
    lambda: boom_bap_noisy_snare(),
    lambda: boom_bap_noisy_snare(bpm=84.0, seed=82),
    lambda: boom_bap_noisy_snare(bpm=90.0, seed=83),
    lambda: boom_bap_noisy_snare(bpm=86.0, seed=84, bass=True),
    lambda: trap(),
    lambda: trap(bpm=82.0, seed=92),
    lambda: trap(bpm=80.0, seed=94),
]
