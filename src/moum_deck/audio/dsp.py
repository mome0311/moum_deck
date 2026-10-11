"""Realtime-safe DSP building blocks: 3-band EQ, sweep filter, gain/limiter, level metering.

All functions here operate on small numpy blocks and must stay allocation-light so they
are safe to call from the audio output callback (see engine.py).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from scipy.signal import lfilter, sosfilt

try:    # scipy's compiled in-place cascade (what sosfilt wraps): skips ~40 us of Python
    from scipy.signal._sosfilt import _sosfilt as _sosfilt_raw   # per call in validation / moveaxis
except Exception:  # noqa: BLE001 - private module moved: the public sosfilt is used instead
    _sosfilt_raw = None


def _biquad_coeffs_peaking(freq: float, samplerate: int, gain_db: float, q: float = 1.0):
    a = 10 ** (gain_db / 40.0)
    w0 = 2 * math.pi * freq / samplerate
    alpha = math.sin(w0) / (2 * q)
    cos_w0 = math.cos(w0)

    b0 = 1 + alpha * a
    b1 = -2 * cos_w0
    b2 = 1 - alpha * a
    a0 = 1 + alpha / a
    a1 = -2 * cos_w0
    a2 = 1 - alpha / a
    return (b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0)


def _biquad_coeffs_lowshelf(freq: float, samplerate: int, gain_db: float, slope: float = 1.0):
    a = 10 ** (gain_db / 40.0)
    w0 = 2 * math.pi * freq / samplerate
    cos_w0 = math.cos(w0)
    sin_w0 = math.sin(w0)
    alpha = sin_w0 / 2 * math.sqrt((a + 1 / a) * (1 / slope - 1) + 2)
    two_sqrt_a_alpha = 2 * math.sqrt(a) * alpha

    b0 = a * ((a + 1) - (a - 1) * cos_w0 + two_sqrt_a_alpha)
    b1 = 2 * a * ((a - 1) - (a + 1) * cos_w0)
    b2 = a * ((a + 1) - (a - 1) * cos_w0 - two_sqrt_a_alpha)
    a0 = (a + 1) + (a - 1) * cos_w0 + two_sqrt_a_alpha
    a1 = -2 * ((a - 1) + (a + 1) * cos_w0)
    a2 = (a + 1) + (a - 1) * cos_w0 - two_sqrt_a_alpha
    return (b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0)


def _biquad_coeffs_highshelf(freq: float, samplerate: int, gain_db: float, slope: float = 1.0):
    a = 10 ** (gain_db / 40.0)
    w0 = 2 * math.pi * freq / samplerate
    cos_w0 = math.cos(w0)
    sin_w0 = math.sin(w0)
    alpha = sin_w0 / 2 * math.sqrt((a + 1 / a) * (1 / slope - 1) + 2)
    two_sqrt_a_alpha = 2 * math.sqrt(a) * alpha

    b0 = a * ((a + 1) + (a - 1) * cos_w0 + two_sqrt_a_alpha)
    b1 = -2 * a * ((a - 1) + (a + 1) * cos_w0)
    b2 = a * ((a + 1) + (a - 1) * cos_w0 - two_sqrt_a_alpha)
    a0 = (a + 1) - (a - 1) * cos_w0 + two_sqrt_a_alpha
    a1 = 2 * ((a - 1) - (a + 1) * cos_w0)
    a2 = (a + 1) - (a - 1) * cos_w0 - two_sqrt_a_alpha
    return (b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0)


def _biquad_coeffs_lowpass(freq: float, samplerate: int, q: float = 0.707):
    w0 = 2 * math.pi * min(freq, samplerate * 0.49) / samplerate
    alpha = math.sin(w0) / (2 * q)
    cos_w0 = math.cos(w0)
    b0 = (1 - cos_w0) / 2
    b1 = 1 - cos_w0
    b2 = (1 - cos_w0) / 2
    a0 = 1 + alpha
    a1 = -2 * cos_w0
    a2 = 1 - alpha
    return (b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0)


def _biquad_coeffs_highpass(freq: float, samplerate: int, q: float = 0.707):
    w0 = 2 * math.pi * min(freq, samplerate * 0.49) / samplerate
    alpha = math.sin(w0) / (2 * q)
    cos_w0 = math.cos(w0)
    b0 = (1 + cos_w0) / 2
    b1 = -(1 + cos_w0)
    b2 = (1 + cos_w0) / 2
    a0 = 1 + alpha
    a1 = -2 * cos_w0
    a2 = 1 - alpha
    return (b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0)


class BiquadStereo:
    """Direct Form II transposed biquad (via scipy.signal.lfilter) run on L/R channels.

    Filter state (`_zi`) persists across process() calls so streaming audio blocks
    stay continuous at block boundaries. Uses scipy's compiled filtering rather than a
    per-sample Python loop: at engine block sizes (a few hundred to ~1000 frames) with
    up to 4 decks x multiple biquads per callback, a Python-level per-sample loop is not
    fast enough to stay inside the callback's real-time budget (see ★VERIFY in engine.py).

    Coefficients are one tuple (b, a) swapped in a single assignment, so the audio thread
    never sees a new `b` with an old `a` while the UI thread retunes it; `reset()` is
    applied by the audio thread at the start of the next block (state is only ever
    written there).
    """

    __slots__ = ("_ba", "_zi", "_reset")

    def __init__(self):
        self._ba = (np.array([1.0, 0.0, 0.0]), np.array([1.0, 0.0, 0.0]))
        self._zi = np.zeros((2, 2), dtype=np.float64)  # (filter-order, channel) state
        self._reset = False

    @property
    def b(self) -> np.ndarray:
        return self._ba[0]

    @property
    def a(self) -> np.ndarray:
        return self._ba[1]

    def set_coeffs(self, coeffs):
        b0, b1, b2, a1, a2 = coeffs
        self._ba = (np.array([b0, b1, b2]), np.array([1.0, a1, a2]))

    def reset(self):
        """Clear the filter memory (before the filter is switched in from bypass)."""
        self._reset = True

    def process(self, block: np.ndarray) -> np.ndarray:
        """block: (n, 2) float32/float64. Returns filtered (n, 2) float64."""
        if self._reset:
            self._reset = False
            self._zi = np.zeros((2, block.shape[1]), dtype=np.float64)
        b, a = self._ba
        out, self._zi = lfilter(b, a, block, axis=0, zi=self._zi)
        return out


@dataclass
class ThreeBandEQ:
    """low/mid/high in [-1.0, +1.0] where 0 = flat, -1 = -26dB (near-kill), +1 = +6dB."""

    samplerate: int
    low_gain: float = 0.0
    mid_gain: float = 0.0
    high_gain: float = 0.0
    _low: BiquadStereo = field(default_factory=BiquadStereo)
    _mid: BiquadStereo = field(default_factory=BiquadStereo)
    _high: BiquadStereo = field(default_factory=BiquadStereo)
    _flat_blocks: int = 0          # consecutive blocks processed with every band at 0 dB
    _flat: bool = True

    LOW_FREQ = 200.0
    HIGH_FREQ = 3000.0
    MID_FREQ = 1000.0

    @staticmethod
    def _knob_to_db(knob: float) -> float:
        knob = max(-1.0, min(1.0, knob))
        return knob * 6.0 if knob >= 0 else knob * 26.0

    FLAT_SETTLE_BLOCKS = 4   # flat filters still ring out their old state for a few ms

    def update(self):
        self._flat = not (self.low_gain or self.mid_gain or self.high_gain)
        self._low.set_coeffs(_biquad_coeffs_lowshelf(self.LOW_FREQ, self.samplerate, self._knob_to_db(self.low_gain)))
        self._mid.set_coeffs(_biquad_coeffs_peaking(self.MID_FREQ, self.samplerate, self._knob_to_db(self.mid_gain), q=0.9))
        self._high.set_coeffs(_biquad_coeffs_highshelf(self.HIGH_FREQ, self.samplerate, self._knob_to_db(self.high_gain)))

    def needs_processing(self) -> bool:
        """False once every band has been at 0 dB long enough to be an identity filter
        (see FLAT_SETTLE_BLOCKS); counts the blocks, so call it once per block."""
        if self._flat:
            # All bands at 0 dB are identity filters: once the state left by the previous
            # setting has rung out (a few blocks), skip them - the state is then ~0, the
            # same as it is when they are switched in again, so no click either way.
            if self._flat_blocks >= self.FLAT_SETTLE_BLOCKS:
                return False
            self._flat_blocks += 1
        else:
            self._flat_blocks = 0
        return True

    def process(self, block: np.ndarray) -> np.ndarray:
        if not self.needs_processing():
            return block.astype(np.float64)
        out = self._low.process(block)
        out = self._mid.process(out)
        out = self._high.process(out)
        return out


@dataclass
class SweepFilter:
    """Single-knob filter: position in [-1, 1]. 0 = bypass, <0 = lowpass sweep down,
    >0 = highpass sweep up. Mirrors the single filter knob found on both target controllers."""

    samplerate: int
    position: float = 0.0
    _biquad: BiquadStereo = field(default_factory=BiquadStereo)
    _bypass: bool = True
    _mode: int = 0          # 0 = bypass, -1 = low-pass, +1 = high-pass

    # Like a DJ mixer filter: just off the centre the low-pass starts up at the top of
    # the spectrum (and the high-pass down at the bottom), so a small turn is a small,
    # gradual change. It used to jump straight to 1 kHz past a 3 % dead zone - the bass
    # or the highs vanished at the slightest touch.
    MIN_CUTOFF = 60.0          # low-pass fully left
    LP_OPEN_CUTOFF = 20000.0   # low-pass just off the centre
    HP_OPEN_CUTOFF = 20.0      # high-pass just off the centre
    MAX_CUTOFF = 12000.0       # high-pass fully right
    SWEEP_CURVE = 1.3          # >1: finer control near the centre
    DEADZONE = 0.04

    def update(self):
        pos = max(-1.0, min(1.0, self.position))
        if abs(pos) < self.DEADZONE:
            self._bypass = True
            self._mode = 0
            return
        mode = -1 if pos < 0 else 1
        if mode != self._mode:
            # coming in from bypass (or flipping LP <-> HP) the old memory belongs to
            # another filter: starting from it is a click
            self._biquad.reset()
            self._mode = mode
        t = min(1.0, (abs(pos) - self.DEADZONE) / (1 - self.DEADZONE)) ** self.SWEEP_CURVE
        q = 0.707 + 0.4 * t        # a little more resonance the further it is turned
        nyquist_safe = 0.45 * self.samplerate
        if pos < 0:
            cutoff = self.LP_OPEN_CUTOFF * (self.MIN_CUTOFF / self.LP_OPEN_CUTOFF) ** t
            self._biquad.set_coeffs(_biquad_coeffs_lowpass(min(cutoff, nyquist_safe), self.samplerate, q=q))
        else:
            cutoff = self.HP_OPEN_CUTOFF * (self.MAX_CUTOFF / self.HP_OPEN_CUTOFF) ** t
            self._biquad.set_coeffs(_biquad_coeffs_highpass(min(cutoff, nyquist_safe), self.samplerate, q=q))
        self._bypass = False      # only now: the coefficients are in place

    def process(self, block: np.ndarray) -> np.ndarray:
        if self._bypass:
            return block.astype(np.float64)
        return self._biquad.process(block)


def apply_gain(block: np.ndarray, gain_linear: float) -> np.ndarray:
    return block * gain_linear


LIMITER_CEILING = 0.98


def soft_limiter(block: np.ndarray, ceiling: float = LIMITER_CEILING) -> np.ndarray:
    """Soft-knee limiter (F-12: prevents digital clipping without hard distortion)."""
    out = np.multiply(block, 1.0 / ceiling)
    np.tanh(out, out=out)
    out *= ceiling
    return out


class DeckChain:
    """A deck's 3-band EQ followed by its sweep filter, run as ONE scipy `sosfilt` call
    (a cascade of the very same direct-form-II biquads - same output as running them
    one after the other, up to rounding) instead of four `lfilter` calls, each with its
    own Python-side overhead and its own release/re-acquire of the GIL. The EQ / filter
    objects keep owning the coefficients, the flat-EQ settle logic and the filter's
    reset flag; the filter memory of all four sections lives here.

    Sections are [low, mid, high, sweep]; the active ones are always a contiguous slice
    (EQ only, sweep only, or all four), so state and coefficients are sliced, not copied."""

    __slots__ = ("eq", "filter", "_zi", "_sos", "_seen", "_raw_ok")

    def __init__(self, eq: ThreeBandEQ, sweep: SweepFilter):
        self.eq = eq
        self.filter = sweep
        self._zi = np.zeros((2, 4, 2), dtype=np.float64)       # (channel, section, 2)
        self._sos = np.zeros((4, 6), dtype=np.float64)
        self._seen: tuple = (None, None, None, None)
        self._raw_ok = _sosfilt_raw is not None

    def _coefficients(self):
        eq, sweep = self.eq, self.filter
        bas = (eq._low._ba, eq._mid._ba, eq._high._ba, sweep._biquad._ba)
        seen = self._seen
        if bas[0] is not seen[0] or bas[1] is not seen[1] or bas[2] is not seen[2] or bas[3] is not seen[3]:
            sos = self._sos
            for i, (b, a) in enumerate(bas):
                sos[i, :3] = b
                sos[i, 3:] = a
            self._seen = bas
        return self._sos

    def process(self, block: np.ndarray) -> np.ndarray:
        """block: (n, channels) float32/float64 -> (n, channels) float64 (a fresh array)."""
        eq_on = self.eq.needs_processing()
        sweep = self.filter
        sweep_on = not sweep._bypass
        if not eq_on and not sweep_on:
            return block.astype(np.float64)
        if sweep_on and sweep._biquad._reset:
            sweep._biquad._reset = False
            self._zi[:, 3, :] = 0.0
        lo, hi = (0 if eq_on else 3), (4 if sweep_on else 3)
        sos = self._coefficients()[lo:hi]
        zi = self._zi
        if block.shape[1] != zi.shape[0]:
            zi = self._zi = np.zeros((block.shape[1], 4, 2), dtype=np.float64)
        part = zi[:, lo:hi, :]
        if self._raw_ok:
            try:
                x = np.array(block.T, dtype=np.float64, order="C")     # channel-major copy
                # a sub-range of sections is a non-contiguous view, which the compiled
                # routine rejects (EQ-only / filter-only would silently lose the fast path)
                state = part if part.flags.c_contiguous else np.ascontiguousarray(part)
                _sosfilt_raw(sos, x, state)                            # in place, state too
                if state is not part:
                    part[...] = state
                return x.T
            except (TypeError, ValueError):
                self._raw_ok = False                                   # unexpected build: fall back
        out, zf = sosfilt(sos, block, axis=0, zi=np.ascontiguousarray(part.transpose(1, 2, 0)))
        part[...] = zf.transpose(2, 0, 1)
        return out


class LevelMeter:
    """Peak + RMS meter with simple time-based decay, read by the UI meter widget."""

    def __init__(self, decay_per_second: float = 12.0):
        self.peak_db = -120.0
        self.rms_db = -120.0
        self._decay_per_second = decay_per_second

    def decay(self, num_frames: int, samplerate: int):
        """Let the readings fall for a block of silence that is not worth processing."""
        fall = self._decay_per_second * num_frames / samplerate
        self.peak_db = max(-120.0, self.peak_db - fall)
        self.rms_db = max(-120.0, self.rms_db - fall)

    def update(self, block: np.ndarray, samplerate: int):
        if block.size == 0:
            return
        # no temporaries: min/max for the peak, one dot product for the sum of squares
        peak = max(float(block.max()), -float(block.min()))
        flat = block.reshape(-1) if block.flags.c_contiguous else np.ascontiguousarray(block).reshape(-1)
        rms = math.sqrt(float(np.dot(flat, flat)) / flat.size)
        peak_db = 20 * math.log10(max(peak, 1e-6))
        rms_db = 20 * math.log10(max(rms, 1e-6))
        block_seconds = block.shape[0] / samplerate
        decay = self._decay_per_second * block_seconds
        self.peak_db = max(peak_db, self.peak_db - decay)
        self.rms_db = max(rms_db, self.rms_db - decay)
