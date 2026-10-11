"""Straightforward (slow) reference implementations of the audio hot paths, as they were
before the real-time optimisation pass. The tests compare the optimised code against these
on random input, so a speed-up can never quietly change the sound."""
from __future__ import annotations

import numpy as np
from scipy.signal import fftconvolve

from moum_deck.audio import stretch


class RefDelayLine:
    def __init__(self, max_samples: int):
        self.buf = np.zeros((max_samples, 2), dtype=np.float64)
        self.pos = 0

    def read(self, delay: int, n: int) -> np.ndarray:
        size = len(self.buf)
        idx = (self.pos - delay + np.arange(n)) % size
        return self.buf[idx]

    def write(self, block: np.ndarray):
        size = len(self.buf)
        idx = (self.pos + np.arange(len(block))) % size
        self.buf[idx] = block
        self.pos = (self.pos + len(block)) % size


def ref_feedback_delay(line, x, delay, feedback):
    out = np.empty_like(x)
    i, n = 0, len(x)
    while i < n:
        k = min(delay, n - i)
        delayed = line.read(delay, k)
        line.write(x[i:i + k] + feedback * delayed)
        out[i:i + k] = delayed
        i += k
    return out


def ref_reverb(reverb, x, amount, state):
    """The old Reverb.process, run on RefDelayLines kept in `state` (lists 'combs', 'aps')."""
    acc = np.zeros_like(x)
    room = 0.68 + 0.22 * amount
    for line, d in zip(state["combs"], reverb.comb_delays):
        acc += ref_feedback_delay(line, x, d, room)
    y = acc * 0.25
    g = 0.5
    for line, d in zip(state["aps"], reverb.ap_delays):
        out = np.empty_like(y)
        i = 0
        while i < len(y):
            k = min(d, len(y) - i)
            delayed = line.read(d, k)
            v = y[i:i + k] + g * delayed
            line.write(v)
            out[i:i + k] = delayed - g * v
            i += k
        y = out
    wet = reverb.wet * amount
    return x * (1 - 0.3 * wet) + wet * y


def ref_sinc_read(source, positions, rate):
    n = source.shape[0]
    half = stretch.SINC_TAPS // 2
    idx0 = np.floor(positions).astype(np.int64)
    scaled = (positions - idx0) * stretch.SINC_PHASES
    phase = np.minimum(scaled.astype(np.int64), stretch.SINC_PHASES - 1)
    weight = (scaled - phase).astype(np.float32)[:, None]
    cutoff = min(1.0, 1.0 / abs(rate)) if rate else 1.0
    table = stretch._sinc_table(max(1, int(round(cutoff * stretch._CUTOFF_STEPS))))
    low = table[phase]
    kernel = low + (table[phase + 1] - low) * weight
    idx = np.clip(idx0[:, None] + np.arange(-half + 1, half + 1)[None, :], 0, n - 1)
    out = np.einsum("ft,ftc->fc", kernel, source[idx])
    valid = (positions >= 0) & (positions < n)
    out[~valid] = 0.0
    return out


def ref_best_match_offset(reader, region):
    overlap = reader.frame_size - reader.hop_out
    template = reader._last_frame[reader.hop_out:reader.hop_out + overlap].mean(axis=1)
    max_start = region.shape[0] - reader.frame_size
    if max_start <= 0:
        return 0
    center = max(0, min(max_start, max_start // 2))
    lo = max(0, center - reader.search_radius)
    hi = min(max_start, center + reader.search_radius)
    template_energy = np.dot(template, template) + 1e-9
    seg = region[lo:hi + overlap].mean(axis=1, dtype=np.float64)
    scores_num = fftconvolve(seg, template[::-1], mode="valid")
    squares = np.concatenate(([0.0], np.cumsum(seg * seg)))
    seg_energy = np.maximum(squares[overlap:overlap + scores_num.shape[0]]
                            - squares[:scores_num.shape[0]], 0.0)
    scores = scores_num / (np.sqrt(seg_energy * template_energy) + 1e-9)
    return lo + int(np.argmax(scores))


def ref_meter(block):
    peak = float(np.max(np.abs(block)))
    rms = float(np.sqrt(np.mean(np.square(block))))
    return peak, rms
