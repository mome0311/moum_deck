"""A multi-channel FIFO for an output stream that runs on its own clock (the deck outputs).

The engine writes a block per tick on one clock; the device reads on another, and two clocks never agree
exactly (tens of ppm apart): a plain ring slowly fills or empties and, after minutes, drops or repeats a
few milliseconds. Here the reader bends its speed a hair (cubic interpolation, a PI loop on the cushion, as
the partner audio does) so the cushion stays where it is. All channels live in ONE buffer and are read
with the same ratio, so they keep their alignment - the decks of a DAW recording stay in time."""
from __future__ import annotations

import threading

import numpy as np

from ..partner.audio import FILL_SMOOTH_SEC, KI, KP, MAX_ADJUST, _cubic

MAX_BUFFER_SEC = 1.0


class DriftRing:
    HISTORY = 2                      # frames kept behind the read position (the interpolation needs them)

    def __init__(self, channels: int, samplerate: int, target_frames: int):
        self.channels = int(channels)
        self.samplerate = int(samplerate)
        self.target = max(1, int(target_frames))
        self._lock = threading.Lock()
        self._buf = np.zeros((self.HISTORY, self.channels), dtype=np.float32)
        self._pos = float(self.HISTORY)
        self._primed = False
        self._adjust = 0.0
        self._integral = 0.0
        self._fill_ema: float | None = None
        self.underruns = 0
        self.overruns = 0

    @property
    def adjust_ppm(self) -> float:
        return self._adjust * 1e6

    def clear(self):
        with self._lock:
            self._buf = np.zeros((self.HISTORY, self.channels), dtype=np.float32)
            self._pos = float(self.HISTORY)
            self._primed = False
            self._fill_ema = None
            self._integral = 0.0
            self._adjust = 0.0

    def write(self, block: np.ndarray):
        with self._lock:
            self._buf = np.concatenate([self._buf, block.astype(np.float32, copy=False)], axis=0)
            limit = int(MAX_BUFFER_SEC * self.samplerate)
            if len(self._buf) > limit:                       # nobody is reading: keep the newest second
                drop = len(self._buf) - limit
                self._buf = self._buf[drop:]
                self._pos = max(float(self.HISTORY), self._pos - drop)

    def fill_frames(self) -> float:
        with self._lock:
            return len(self._buf) - self._pos

    def read(self, n: int) -> np.ndarray:
        out = np.zeros((n, self.channels), dtype=np.float32)
        with self._lock:
            fill = len(self._buf) - self._pos
            if not self._primed:
                if fill < self.target:
                    return out                               # pre-roll: build the cushion first
                self._primed = True
            ratio = 1.0 + self._adjust
            if fill > 2.0 * self.target + n * ratio:         # far too much piled up (a stall): skip ahead
                self._pos = len(self._buf) - self.target - n * ratio
                self.overruns += 1
                fill = len(self._buf) - self._pos
            usable = n
            if int(self._pos + (n - 1) * ratio) + 2 >= len(self._buf):      # not enough: play what there is
                usable = max(0, int((len(self._buf) - 3 - self._pos) / ratio) + 1)
                self._primed = False
                self.underruns += 1
            if usable:
                idx = self._pos + np.arange(usable, dtype=np.float64) * ratio
                out[:usable] = _cubic(self._buf, idx)
                if usable < n:                               # the cut-off must not click
                    fade = min(64, usable)
                    out[usable - fade:usable] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)[:, None]
                self._pos += usable * ratio
            drop = int(self._pos) - self.HISTORY
            if drop > 0:
                self._buf = self._buf[drop:]
                self._pos -= drop
            if self._primed:
                dt = n / self.samplerate
                alpha = min(1.0, dt / FILL_SMOOTH_SEC)
                self._fill_ema = fill if self._fill_ema is None else self._fill_ema + alpha * (fill - self._fill_ema)
                err = (self._fill_ema - self.target) / self.target
                self._integral = max(-1.0, min(1.0, self._integral + err * dt))
                self._adjust = max(-MAX_ADJUST, min(MAX_ADJUST, KP * err + KI * self._integral))
        return out
