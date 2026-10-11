"""Mixer FX (Traktor Kontrol S2 MK3 style): the FX select buttons (FX 1-4) choose ONE
effect - Echo, Reverb, Flanger or Crush - and arm it; nothing is heard yet. Each
channel's FILTER knob then sets how much of it that channel gets: centre = none,
turning away from the centre (either way) fades the effect in, together with the
filter. The knob changes the character too, not only the level: Echo gets more
repeats, Reverb a bigger room, Flanger a deeper sweep, Crush fewer bits / lower rate. Press the lit FX button again to disarm (the knob is a plain filter again).

Every channel has its own effect instances (their own delay lines / state), processed
right after the deck, before the channel fader - so the effect follows the fader and
the headphone cue like the rest of the channel. Echo and Flanger follow the tempo.

Block-based numpy with persistent state, safe for the audio callback; feedback delays
shorter than the block are processed in delay-sized, still vectorised sub-blocks.
"""
from __future__ import annotations

import numpy as np

EFFECT_NAMES = ["Echo", "Reverb", "Flanger", "Crush"]
AMOUNT_THRESHOLD = 0.005    # shaped amount below this = dry
KNOB_DEADZONE = 0.08        # |knob| from the centre that does nothing
AMOUNT_CURVE = 1.8          # >1: gentle at first, deep only near the end of the travel


def knob_to_amount(knob: float) -> float:
    """FILTER knob position (-1..1, centre 0) -> effect amount 0..1. Linear was far too
    strong straight away ("the knob suddenly adds way too much effect"): now a small
    centre dead zone, then a power curve."""
    x = (abs(knob) - KNOB_DEADZONE) / (1.0 - KNOB_DEADZONE)
    return 0.0 if x <= 0 else min(1.0, x) ** AMOUNT_CURVE


class _DelayLine:
    """Stereo circular buffer with a fixed max length. Reads and writes are plain slice
    copies (at most two pieces around the wrap point): the earlier version built a
    modulo index array for every read and every write, which dominated the Reverb's
    cost (6 delay lines x 4 channels)."""

    def __init__(self, max_samples: int):
        self.buf = np.zeros((max_samples, 2), dtype=np.float64)
        self.pos = 0

    def read(self, delay: int, n: int, out: np.ndarray | None = None) -> np.ndarray:
        """The `n` samples starting `delay` behind the write position (a copy)."""
        buf = self.buf
        size = len(buf)
        if out is None:
            out = np.empty((n, 2), dtype=np.float64)
        if n > size:                                  # longer than the line: wrap repeatedly
            out[:] = buf[(self.pos - delay + np.arange(n)) % size]
            return out
        start = (self.pos - delay) % size
        first = size - start
        if first >= n:
            out[:] = buf[start:start + n]
        else:
            out[:first] = buf[start:]
            out[first:] = buf[:n - first]
        return out

    def write(self, block: np.ndarray):
        buf = self.buf
        size = len(buf)
        n = len(block)
        if n >= size:                                 # only the newest `size` samples survive
            buf[:] = np.roll(block[n - size:], (self.pos + n) % size, axis=0)
            self.pos = (self.pos + n) % size
            return
        pos = self.pos
        first = size - pos
        if first >= n:
            buf[pos:pos + n] = block
            self.pos = pos + n if pos + n < size else 0
        else:
            buf[pos:] = block[:first]
            buf[:n - first] = block[first:]
            self.pos = n - first

    def clear(self):
        self.buf.fill(0.0)


def _feedback_delay(line: _DelayLine, x: np.ndarray, delay: int, feedback: float) -> np.ndarray:
    """y[n] = x[n] + feedback * y[n - delay] (comb); returns the delayed signal mixed in."""
    n = len(x)
    out = np.empty_like(x)
    if delay >= n:        # the usual case: one vectorised step per block
        line.read(delay, n, out)
        tmp = out * feedback
        tmp += x
        line.write(tmp)
        return out
    i = 0
    while i < n:          # a delay shorter than the block: delay-sized, still vectorised steps
        k = min(delay, n - i)
        delayed = line.read(delay, k)
        line.write(x[i:i + k] + feedback * delayed)
        out[i:i + k] = delayed
        i += k
    return out


class Echo:
    """Tempo-synced 3/4-beat echo. A little knob = one faint repeat; more knob = louder
    and many more repeats (feedback 0.1 -> 0.72)."""

    def __init__(self, samplerate: int):
        self.sr = samplerate
        self.line = _DelayLine(samplerate * 3)
        self.wet = 0.6

    def reset(self):
        self.line.clear()

    def process(self, x: np.ndarray, bpm: float, amount: float = 1.0) -> np.ndarray:
        beat = 60.0 / bpm if bpm > 0 else 0.5
        delay = int(min(len(self.line.buf) - 1, max(64, 0.75 * beat * self.sr)))
        feedback = 0.1 + 0.62 * amount
        delayed = _feedback_delay(self.line, x * amount, delay, feedback)   # send grows with the knob
        return x + self.wet * delayed


class Reverb:
    """Small Schroeder/Freeverb-style room: 4 parallel combs + 2 series allpasses."""

    COMBS = [1116, 1188, 1277, 1356]
    ALLPASSES = [556, 441]

    def __init__(self, samplerate: int):
        scale = samplerate / 44100
        self.comb_delays = [int(d * scale) for d in self.COMBS]
        self.ap_delays = [int(d * scale) for d in self.ALLPASSES]
        self.combs = [_DelayLine(d + 8192) for d in self.comb_delays]
        self.aps = [_DelayLine(d + 8192) for d in self.ap_delays]
        self.feedback = 0.82
        self.wet = 0.6

    def reset(self):
        for line in self.combs + self.aps:
            line.clear()

    def process(self, x: np.ndarray, bpm: float, amount: float = 1.0) -> np.ndarray:
        acc = np.zeros_like(x)
        room = 0.68 + 0.22 * amount          # small room -> big hall as the knob turns
        for line, d in zip(self.combs, self.comb_delays):
            acc += _feedback_delay(line, x, d, room)
        y = acc * 0.25
        g = 0.5
        for line, d in zip(self.aps, self.ap_delays):
            n = len(y)
            if d >= n:
                delayed = line.read(d, n)
                v = delayed * g
                v += y
                line.write(v)
                v *= g
                delayed -= v                 # delayed - g * v
                y = delayed
                continue
            out = np.empty_like(y)
            i = 0
            while i < n:
                k = min(d, n - i)
                delayed = line.read(d, k)
                v = y[i:i + k] + g * delayed
                line.write(v)
                out[i:i + k] = delayed - g * v
                i += k
            y = out
        wet = self.wet * amount
        return x * (1 - 0.3 * wet) + wet * y


class Flanger:
    """Swept short delay (0.5-4 ms), one sweep per bar."""

    def __init__(self, samplerate: int):
        self.sr = samplerate
        self.line = _DelayLine(int(samplerate * 0.02))
        self.phase = 0.0

    def reset(self):
        self.line.clear()

    def process(self, x: np.ndarray, bpm: float, amount: float = 1.0) -> np.ndarray:
        n = len(x)
        bar = 4 * (60.0 / bpm if bpm > 0 else 0.5)
        t = self.phase + np.arange(n) / self.sr
        self.phase = (self.phase + n / self.sr) % bar
        lfo = 0.5 - 0.5 * np.cos(2 * np.pi * t / bar)
        delay = (0.0005 + (0.0008 + 0.0032 * amount) * lfo) * self.sr   # deeper sweep with the knob
        hist = np.concatenate([self.line.read(len(self.line.buf) - 1, len(self.line.buf) - 1), x])
        pos = (len(hist) - n) + np.arange(n) - delay
        i0 = np.floor(pos).astype(np.int64)
        f = (pos - i0)[:, None]
        delayed = hist[i0] * (1 - f) + hist[i0 + 1] * f
        self.line.write(x)
        wet = 0.75 * amount
        return (x + wet * delayed) / (1 + 0.5 * wet)


class Crush:
    """Bit crusher + sample-rate reducer; more knob = fewer bits, lower rate."""

    def __init__(self, samplerate: int):
        self._last = np.zeros(2)
        self._count = 0

    def reset(self):
        self._last[:] = 0.0
        self._count = 0

    def process(self, x: np.ndarray, bpm: float, amount: float = 1.0) -> np.ndarray:
        n = len(x)
        hold = 1 + int(round(amount ** 1.5 * 10))     # sample-rate reduction comes in late
        bits = 16 - amount * 10                       # 16 bits (clean) -> 6 bits
        idx = (self._count + np.arange(n)) // hold * hold - self._count
        held = np.where((idx >= 0)[:, None], x[np.clip(idx, 0, n - 1)], self._last)
        self._count = (self._count + n) % hold
        self._last = held[-1]
        q = 2 ** (bits - 1)
        crushed = np.round(held * q) / q
        mix = min(1.0, amount * 1.5)
        return x * (1 - mix) + crushed * mix


class ChannelFx:
    """One channel's four effect instances."""

    def __init__(self, samplerate: int):
        self.units = [Echo(samplerate), Reverb(samplerate), Flanger(samplerate), Crush(samplerate)]

    def process(self, x: np.ndarray, index: int, bpm: float, amount: float) -> np.ndarray:
        return self.units[index].process(x, bpm, amount)

    def reset(self, index: int):
        """Forget what the effect heard. An effect is only fed while its amount is above
        the threshold, so its delay lines still hold old audio from the last time -
        which came back as a stale echo / reverb tail when the knob was turned again."""
        self.units[index].reset()


class FxSelector:
    """Which mixer effect is armed (FX 1-4 are mutually exclusive, like the hardware)."""

    def __init__(self):
        self.selected: int | None = None

    @property
    def enabled(self) -> list[bool]:
        return [self.selected == i for i in range(len(EFFECT_NAMES))]

    def toggle(self, index: int):
        if 0 <= index < len(EFFECT_NAMES):
            self.selected = None if self.selected == index else index

    def set_enabled(self, index: int, on: bool):
        if on:
            self.selected = index
        elif self.selected == index:
            self.selected = None
