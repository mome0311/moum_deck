"""Offline analysis: BPM + beat grid, musical key, multi-band waveform peaks (F-09, F-10).

Pure numpy/scipy implementation (no librosa/aubio) to avoid heavy/GPL dependencies and
keep install reliable across Windows and both Apple Silicon and Intel Mac (T_ENVIRONMENT).
Accuracy is not studio-grade - BPM/key are a starting point the user can correct by hand
(F-09 explicitly requires manual correction to be possible), same as every DJ tool.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.signal import find_peaks

FRAME = 1024
HOP = 256

# Camelot wheel lookup: (pitch_class, is_major) -> "8A" style code
_CAMELOT = {
    (0, True): "8B", (0, False): "5A",
    (1, True): "3B", (1, False): "12A",
    (2, True): "10B", (2, False): "7A",
    (3, True): "5B", (3, False): "2A",
    (4, True): "12B", (4, False): "9A",
    (5, True): "7B", (5, False): "4A",
    (6, True): "2B", (6, False): "11A",
    (7, True): "9B", (7, False): "6A",
    (8, True): "4B", (8, False): "1A",
    (9, True): "11B", (9, False): "8A",
    (10, True): "6B", (10, False): "3A",
    (11, True): "1B", (11, False): "10A",
}
_PITCH_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]

# Krumhansl-Kessler key profiles
_MAJOR_PROFILE = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_MINOR_PROFILE = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])


@dataclass
class BeatGrid:
    bpm: float
    first_beat_sec: float
    beat_period_sec: float

    def beat_times(self, duration_sec: float) -> np.ndarray:
        if self.beat_period_sec <= 0:
            return np.array([])
        n = int((duration_sec - self.first_beat_sec) / self.beat_period_sec) + 1
        return self.first_beat_sec + np.arange(max(0, n)) * self.beat_period_sec

    def display_beats(self, duration_sec: float) -> tuple[np.ndarray, int]:
        """Every beat from the start of the track, and the index of the first bar line in
        it. first_beat_sec is beat 1 of a bar and can be up to a bar into the track; the
        beats before it (a pickup, an intro) are still beats and are drawn too."""
        p = self.beat_period_sec
        if p <= 0:
            return np.array([]), 0
        before = int(np.floor(self.first_beat_sec / p + 1e-9))
        start = self.first_beat_sec - before * p
        n = int((duration_sec - start) / p) + 1
        return start + np.arange(max(0, n)) * p, before % 4


@dataclass
class KeyResult:
    pitch_class: int
    is_major: bool

    @property
    def name(self) -> str:
        return f"{_PITCH_NAMES[self.pitch_class]} {'Major' if self.is_major else 'Minor'}"

    @property
    def camelot(self) -> str:
        return _CAMELOT[(self.pitch_class, self.is_major)]


# Octave preference for dance music: a tempo and its double/half are equally periodic,
# so the final estimate is folded into this range (house/techno ~120-135, trance/hard
# ~135-150, DnB ~170-175 stay as they are; 71.8 becomes 143.6).
PREFERRED_BPM = (86.0, 176.0)
_COMB_BEATS = 8          # harmonics summed when scoring a coarse tempo candidate
_REFINE_BEATS = 32       # ... and when refining it (longer span = finer tempo resolution)


def _interp(arr: np.ndarray, x: np.ndarray) -> np.ndarray:
    """Linear interpolation of arr at fractional indices x (0 outside the array)."""
    i0 = np.floor(x).astype(np.int64)
    f = x - i0
    ok = (i0 >= 0) & (i0 + 1 < len(arr))
    i0c = np.clip(i0, 0, len(arr) - 2)
    out = arr[i0c] * (1 - f) + arr[i0c + 1] * f
    return np.where(ok, out, 0.0)


def _comb_score(ac: np.ndarray, periods: np.ndarray, beats: int) -> np.ndarray:
    """Sum of autocorrelation at 1..beats multiples of each period (fractional lags)."""
    k = np.arange(1, beats + 1)[:, None]
    lags = k * periods[None, :]
    vals = _interp(ac, lags)
    return vals.sum(axis=0) / np.maximum(1, (lags < len(ac) - 1).sum(axis=0))


# ---------------------------------------------------------------------------------------
# Tempo + beat grid
#
# Why the previous version put the grid "off every time" (root causes, measured on
# synthetic tracks with a known first kick):
#  * novelty was a full-band, log-compressed spectral flux: with offbeat hats (house,
#    techno) the hats out-weighed the kick, so the phase (and sometimes the tempo octave)
#    locked onto the hats - a half-beat offset;
#  * flux frame i was mapped back to time with a hand-calibrated constant for ONE click
#    shape; hop 512 (11.6 ms) plus 0.25-frame phase steps limited the grid to several ms
#    of quantisation, and a smeared 2048-sample window has a different latency for a
#    soft kick than for a hard click;
#  * the phase was the argmax of a sum over the whole track with a (possibly) slightly
#    wrong period, so it described the middle of the track rather than its start.
#
# Now: kick attacks are found in a zero-phase low-band envelope (~0.18 ms resolution)
# and moved to the start of the kick's click if there is one; tempo is refined by
# maximising how many of those attack times fall on one beat line modulo the period,
# over growing time windows (continuous in the period - no integer-lag quantisation);
# the phase is the weighted median of the attacks around that beat line. A spectral flux
# of everything above the kick band is the fallback for material with no sub/bass content
# and also feeds the coarse tempo. Validated on synthetic tracks (known tempo/first kick)
# and on real tracks against their BPM tags.
# ---------------------------------------------------------------------------------------
_LOW_DECIM = 8              # envelopes are computed at samplerate / 8 (5.5 kHz): ~0.18 ms steps
_LOW_BAND = (30.0, 150.0)   # Hz, kick / sub-bass (the 30 Hz edge is only used by the flux split)
_LOW_ONSET_DELAY_SEC = -0.003  # event time minus true transient start (calibrated on synthetic kicks)
_FOOT = 0.25                # attack start = where the slope still is this fraction of its peak
_CLICK_LEAD_SEC = 0.035     # a click-band attack up to this long before a kick-band attack belongs to it
_REST_OFFSET_SEC = 0.017    # flux frame start -> transient start (window centre + latency), calibrated on hat/pluck clicks
_LOW_WEIGHT = 2.0           # kick novelty counts double in the combined tempo novelty
_REST_PENALTY = 0.8
_MIN_LOW_SHARE = 0.1        # 95th-percentile kick-band envelope relative to the signal RMS (real tracks: >1.5)
_MIN_KICK_CONC = 0.10       # share of kick-event weight on the beat line below which the low band is not trusted


# Long files (recorded 1-2 h mixes) are processed in blocks of _CHUNK samples with filter state /
# resampler history carried across, so peak memory is the decoded track plus a few block-sized
# temporaries instead of several full-length float64 copies. The block results equal the
# whole-signal ones (same filters, same arithmetic order) up to float rounding.
_CHUNK = 1 << 20            # 23.8 s at 44.1 kHz; a multiple of every bucket / hop / decimation size below


def _mono_block(samples: np.ndarray, a: int, b: int) -> np.ndarray:
    """Mono mix (channel mean) of samples[a:b] - computed per block, never for the whole track."""
    blk = samples[a:b]
    if blk.ndim != 2:
        return blk
    if blk.shape[1] == 2 and blk.dtype.kind == "f":      # (L + R) / 2: same result as mean(), ~3x faster
        mono = blk[:, 0] + blk[:, 1]
        mono *= 0.5
        return mono
    return blk.mean(axis=1)


class _Decimator:
    """Streaming `scipy.signal.resample_poly(x, 1, _LOW_DECIM)`: push() consecutive blocks (all but
    the last a multiple of _LOW_DECIM long), `.out` ends up the same as one call on the whole
    signal. Each call to resample_poly sees the not-yet-final tail plus a margin of the filter
    half-length, and only outputs whose whole FIR support is inside it are kept."""
    _HALF = 10 * _LOW_DECIM          # resample_poly's default half filter length

    def __init__(self, n_in: int):
        self.n_out = -(-n_in // _LOW_DECIM)
        self.out = None
        self.buf = None
        self.off = 0      # global index of buf[0] (a multiple of _LOW_DECIM)
        self.done = 0     # outputs stored so far

    def push(self, x: np.ndarray, last: bool = False) -> None:
        from scipy.signal import resample_poly

        d = _LOW_DECIM
        self.buf = x if self.buf is None else np.concatenate([self.buf, x])
        total = self.off + len(self.buf)
        ready = self.n_out if last else max(0, (total - self._HALF - 1) // d + 1)
        if ready <= self.done:
            return
        y = resample_poly(self.buf, 1, d)
        if self.out is None:
            self.out = np.empty(self.n_out, dtype=y.dtype)
        o = self.off // d
        self.out[self.done:ready] = y[self.done - o:ready - o]
        self.done = ready
        keep = max(self.off, d * self.done - (self._HALF + d))
        self.buf = self.buf[keep - self.off:]
        self.off = keep


def _zero_phase(sos: np.ndarray, x: np.ndarray) -> np.ndarray:
    """`scipy.signal.sosfiltfilt(sos, x)` (odd padding, steady-state start) done in blocks and
    in place on a single float64 array, instead of the several full-length copies sosfiltfilt
    makes. Same sequence of operations per sample, so the result is identical."""
    from scipy.signal import sosfilt, sosfilt_zi

    ntaps = 2 * sos.shape[0] + 1 - min(int((sos[:, 2] == 0).sum()), int((sos[:, 5] == 0).sum()))
    edge = ntaps * 3
    n = len(x)
    ext = np.empty(n + 2 * edge)
    ext[:edge] = 2 * x[:1] - x[1:edge + 1][::-1]          # odd extension, computed in the input dtype
    ext[edge:edge + n] = x
    ext[edge + n:] = 2 * x[-1:] - x[-2:-edge - 2:-1]
    zi = sosfilt_zi(sos)
    m = len(ext)
    state = zi * ext[0]
    for a in range(0, m, _CHUNK):
        ext[a:a + _CHUNK], state = sosfilt(sos, ext[a:a + _CHUNK], zi=state)
    rev = ext[::-1]
    state = zi * rev[0]
    for a in range(0, m, _CHUNK):
        rev[a:a + _CHUNK], state = sosfilt(sos, rev[a:a + _CHUNK], zi=state)
    return ext[edge:edge + n]


def _hilbert_envelope(x: np.ndarray, block: int = 1 << 20, margin: int = 1 << 15) -> np.ndarray:
    """abs(hilbert(x)). Signals up to `block` samples (~3 min of audio) are
    done in one piece, exactly; longer ones in overlapping blocks (the Hilbert kernel decays as
    1/t, so with `margin` samples of context the block interiors differ from the whole-signal
    result by a tiny fraction of the band amplitude)."""
    from scipy.signal import hilbert

    n = len(x)
    if n <= block + margin:
        return np.abs(hilbert(x))
    out = np.empty(n)
    for s in range(0, n, block):
        e = min(n, s + block)
        lo, hi = max(0, s - margin), min(n, e + margin)
        out[s:e] = np.abs(hilbert(x[lo:hi]))[s - lo:e - lo]
    return out


def _band_envelopes(samples: np.ndarray, samplerate: int) -> tuple[np.ndarray, np.ndarray, float, float]:
    """Amplitude envelopes of the kick band (30-150 Hz) and of the click band (> 2.5 kHz) at
    samplerate/_LOW_DECIM, plus the RMS of the mono mix. The kick band is low-passed zero-phase
    (sosfiltfilt) on the decimated signal and taken through a Hilbert envelope, so it has no
    filter delay; the click band uses a 2nd-order causal high-pass at 2.5 kHz (~0.1 ms delay)."""
    from scipy.signal import butter, sosfilt

    n = len(samples)
    rate = samplerate / _LOW_DECIM
    hp = butter(2, 2500.0 / (samplerate / 2), btype="high", output="sos")
    zi = np.zeros((hp.shape[0], 2))
    dec_stream, hi_stream = _Decimator(n), _Decimator(n)
    sumsq = 0.0
    for a in range(0, n, _CHUNK):
        last = a + _CHUNK >= n
        m = _mono_block(samples, a, a + _CHUNK)
        m64 = m.astype(np.float64)
        sumsq += float(np.dot(m64, m64))
        x = m.astype(np.float32, copy=False)
        dec_stream.push(x, last)
        y, zi = sosfilt(hp, x, zi=zi)
        hi_stream.push(np.abs(y), last)
        del m, m64, x, y
    sos = butter(2, _LOW_BAND[1] / (rate / 2), btype="low", output="sos")
    filtered = _zero_phase(sos, dec_stream.out)
    del dec_stream
    low = _hilbert_envelope(filtered)
    del filtered
    k = max(1, int(round(0.004 * rate)))
    low = np.convolve(low, np.ones(k) / k, mode="same")
    k = max(1, int(round(0.003 * rate)))
    hi = np.convolve(hi_stream.out, np.ones(k) / k, mode="same")
    del hi_stream
    return low, hi, rate, float(np.sqrt(sumsq / max(1, n)))


def _rise(env: np.ndarray, rate: float) -> np.ndarray:
    """Positive slope of an envelope over +-2 ms (linear, not log: a log slope fires on
    the tail of a ducked / sidechained bass and smears the kick position)."""
    d = max(1, int(round(0.002 * rate)))
    on = np.zeros(len(env))
    if len(env) > 2 * d:
        np.subtract(env[2 * d:], env[:-2 * d], out=on[d:-d])
    return np.maximum(on, 0.0, out=on)


def _foot_events(on: np.ndarray, rate: float, gap_sec: float = 0.08, rel_height: float = 0.25,
                 foot: float = _FOOT) -> tuple[np.ndarray, np.ndarray]:
    """Attack events from a rise curve: each local maximum is walked back to the point
    where the slope is still `foot` of its peak - the start of the attack rather than the
    middle of the ramp (a soft sub-kick ramps for 20-40 ms; a DJ grid belongs on its
    beginning). Returns (time in seconds, weight = peak slope)."""
    if on.size < 5 or not np.any(on > 0):
        return np.zeros(0), np.zeros(0)
    top = float(np.percentile(on[on > 0], 98, overwrite_input=True))
    peaks, _ = find_peaks(on, height=rel_height * top, distance=max(1, int(gap_sec * rate)))
    if peaks.size == 0:
        return np.zeros(0), np.zeros(0)
    max_back = int(0.06 * rate)
    ts = np.empty(len(peaks))
    for i, p in enumerate(peaks):
        q = p
        thr = foot * on[p]
        lim = max(0, p - max_back)
        while q > lim and on[q - 1] >= thr:
            q -= 1
        ts[i] = q
    return ts / rate, on[peaks]


def _kick_events(low_rise: np.ndarray, hi_env_box: list, rate: float
                 ) -> tuple[np.ndarray, np.ndarray]:
    """Kick attack events from the kick-band rise curve. A kick's sub ramps up for 20-50 ms but
    its click (beater, > 2.5 kHz) starts at the very beginning, so if a click-band attack lies
    just before a kick-band attack, the click is taken as the kick's start. The click-band
    envelope arrives in a one-element list that is emptied here so its (long) array can be
    freed as soon as its rise curve exists. Returns (t, w)."""
    tl, wl = _foot_events(low_rise, rate)
    hi_env = hi_env_box.pop()
    if tl.size:
        hi_rise = _rise(hi_env, rate)
        del hi_env
        th, _ = _foot_events(hi_rise, rate, gap_sec=0.03)
        del hi_rise
        if th.size:
            i1 = np.searchsorted(th, tl - _CLICK_LEAD_SEC)       # first click in the window
            i2 = np.searchsorted(th, tl + 0.004)
            has = i2 > i1
            tl = np.where(has, th[np.minimum(i1, len(th) - 1)], tl)
    return tl, wl


def _rest_flux(samples: np.ndarray, samplerate: int) -> np.ndarray:
    """Log-compressed spectral flux of everything above the kick band, one value per HOP.
    Chunked (and the mono mix made per chunk) so memory stays small for long tracks."""
    n_frames = (len(samples) - FRAME) // HOP
    if n_frames < 2:
        return np.zeros(1)
    window = np.hanning(FRAME).astype(np.float32)
    lo_bin = int(np.ceil(_LOW_BAND[1] * FRAME / samplerate))
    flux = np.zeros(n_frames)
    prev = None
    step = 2048
    for s in range(0, n_frames, step):
        e = min(n_frames, s + step)
        mono = _mono_block(samples, s * HOP, (e - 1) * HOP + FRAME).astype(np.float32, copy=False)
        view = np.lib.stride_tricks.sliding_window_view(mono, FRAME)
        frames = view[0:(e - s) * HOP:HOP] * window
        spec = np.log1p(100.0 * np.abs(np.fft.rfft(frames, axis=1))[:, lo_bin:])
        if prev is not None:
            spec = np.vstack([prev, spec])
            flux[s:e] = np.sum(np.maximum(np.diff(spec, axis=0), 0.0), axis=1)
        else:
            flux[s + 1:e] = np.sum(np.maximum(np.diff(spec, axis=0), 0.0), axis=1)
        prev = spec[-1:]
    return flux


def _norm_novelty(x: np.ndarray, frame_rate: float) -> np.ndarray:
    win = max(3, int(frame_rate * 0.5))
    local = np.convolve(x, np.ones(win) / win, mode="same")
    nov = np.maximum(x - local, 0.0)
    s = float(np.sqrt(np.mean(nov ** 2)))
    return nov / s if s > 0 else nov


def _pick_events(sig: np.ndarray, rate: float, min_gap_sec: float, rel_height: float
                 ) -> tuple[np.ndarray, np.ndarray]:
    """Onset events (time in seconds, weight) = local maxima of sig, with parabolic
    sub-sample position."""
    if sig.size < 5 or not np.any(sig > 0):
        return np.zeros(0), np.zeros(0)
    top = float(np.percentile(sig[sig > 0], 98))
    peaks, _ = find_peaks(sig, height=rel_height * top, distance=max(1, int(min_gap_sec * rate)))
    p = peaks[(peaks > 0) & (peaks < len(sig) - 1)]
    if p.size == 0:
        return np.zeros(0), np.zeros(0)
    y0, y1, y2 = sig[p - 1], sig[p], sig[p + 1]
    den = y0 - 2 * y1 + y2
    frac = np.where(np.abs(den) > 1e-12, 0.5 * (y0 - y2) / np.where(den == 0, 1, den), 0.0)
    return (p + np.clip(frac, -0.5, 0.5)) / rate, sig[p]


_PEAK_HALF_WIDTH_SEC = 0.006   # events within +-6 ms of the beat line count (triangular)


def _vector_strength(t: np.ndarray, w: np.ndarray, period: float) -> tuple[float, float]:
    """(concentration, phase in seconds) of event times modulo `period`: the fraction of
    the total event weight that falls within +-_PEAK_HALF_WIDTH_SEC of the best beat
    line (triangular kernel), and where that line is. Unlike a plain circular mean
    (vector strength) this is not dragged around by a second cluster of events at
    another phase, e.g. a bass-only intro followed by kicks."""
    tot = float(np.sum(w))
    if tot <= 0 or t.size == 0:
        return 0.0, 0.0
    nb = 1024
    idx = ((t % period) / period * nb).astype(np.int64) % nb
    hist = np.bincount(idx, weights=w, minlength=nb)
    half = max(1, int(round(_PEAK_HALF_WIDTH_SEC / period * nb)))
    kern = np.concatenate([np.arange(1, half + 1), np.arange(half - 1, 0, -1)]).astype(float)
    kern /= kern.max()
    padded = np.concatenate([hist[-half:], hist, hist[:half]])
    sm = np.convolve(padded, kern, mode="same")[half:half + nb]
    i = int(np.argmax(sm))
    return float(sm[i] / tot), (i + 0.5) / nb * period


def _scan_bpm(t: np.ndarray, w: np.ndarray, centre: float, half_width: float, step: float,
              window_sec: float) -> float:
    """BPM near `centre` that maximises the vector strength of the events in the first
    `window_sec` seconds (the busiest such window)."""
    if t.size == 0:
        return centre
    if t[-1] - t[0] > window_sec:
        # the window with the most onset weight (a drumless intro / breakdown would
        # otherwise decide the tempo); starts are spread by half a window
        starts = np.arange(t[0], t[-1] - window_sec + window_sec / 2, window_sec / 2)
        csum = np.concatenate([[0.0], np.cumsum(w)])
        lo_i, hi_i = np.searchsorted(t, starts), np.searchsorted(t, starts + window_sec)
        s0 = starts[int(np.argmax(csum[hi_i] - csum[lo_i]))]
        sel = (t >= s0) & (t <= s0 + window_sec)
    else:
        sel = np.ones(len(t), bool)
    ts, ws = t[sel], w[sel]
    cands = np.arange(centre - half_width, centre + half_width + step / 2, step)
    r = np.array([_vector_strength(ts, ws, 60.0 / b)[0] for b in cands])
    if r.max() <= 0:
        return centre
    # centre of the plateau of near-maximal candidates (robust to a flat/noisy top)
    good = np.where(r >= r.max() - 0.15 * (r.max() - np.median(r)))[0]
    groups = np.split(good, np.where(np.diff(good) > 1)[0] + 1)
    best = max(groups, key=lambda g: r[g].sum())
    return float(np.sum(cands[best] * r[best]) / np.sum(r[best]))


def _robust_phase(t: np.ndarray, w: np.ndarray, period: float) -> tuple[float, float]:
    """Beat phase (seconds, 0..period) of the events and its concentration R. The
    histogram peak is only quantised to ~0.4 ms, so it just seeds a weighted median of the events that lie within +-25 ms of it."""
    r, ph = _vector_strength(t, w, period)
    off = (t - ph + period / 2) % period - period / 2
    near = np.abs(off) <= min(0.025, period / 6)
    if np.count_nonzero(near) >= 3:
        o, ww = off[near], w[near]
        order = np.argsort(o)
        cum = np.cumsum(ww[order])
        ph += float(o[order][int(np.searchsorted(cum, cum[-1] / 2))])
    return ph % period, r


def detect_bpm_and_grid(samples: np.ndarray, samplerate: int,
                        min_bpm: float = 60.0, max_bpm: float = 200.0,
                        preferred: tuple[float, float] = PREFERRED_BPM) -> BeatGrid:
    """Tempo + beat grid.

    1. Two onset sources: kick attacks (low band, zero-phase, 0.18 ms resolution, moved to the
       kick click if present) and
       spectral flux above 150 Hz (hats/snares/melodic onsets).
    2. Coarse tempo: autocorrelation of the combined novelty with a comb score
       (1..8 beat multiples), folded into PREFERRED_BPM.
    3. Precise tempo: scan of how many onset events share one beat line, over growing
       time windows (0.0002-BPM steps at the end).
    4. Near-integer results snap to the integer (most dance tracks are).
    5. Grid phase: robust phase of the kick events (flux events if the low band has no
       usable beat), expressed as the first beat at/after t=0."""
    default = BeatGrid(bpm=120.0, first_beat_sec=0.0, beat_period_sec=0.5)
    if len(samples) < samplerate * 4:
        return default

    rest = _rest_flux(samples, samplerate)
    frame_rate = samplerate / HOP
    if len(rest) < int(frame_rate * 4):
        return default
    low_env, hi_env, low_rate, rms = _band_envelopes(samples, samplerate)
    low_fine = _rise(low_env, low_rate)
    # (partitions low_env in place - it is not used after this)
    low_share = float(np.percentile(low_env, 95, overwrite_input=True) / (rms + 1e-12))
    del low_env
    hi_box = [hi_env]
    del hi_env
    tl, wl = _kick_events(low_fine, hi_box, low_rate)
    if low_share < _MIN_LOW_SHARE:      # no sub / bass content at all: the "kick" events would be noise
        tl, wl = np.zeros(0), np.zeros(0)
    tl = tl - _LOW_ONSET_DELAY_SEC
    # pool the fine low-band onsets onto the HOP grid (max keeps the sharp transient)
    pool = HOP // _LOW_DECIM
    n = len(rest)
    lp = np.zeros(n)
    m = min(n, len(low_fine) // pool)
    lp[:m] = low_fine[:m * pool].reshape(m, pool).max(axis=1)
    del low_fine
    nov_low = _norm_novelty(lp, frame_rate)
    nov_rest = _norm_novelty(rest, frame_rate)
    novelty = _LOW_WEIGHT * nov_low + nov_rest
    if not np.any(novelty > 0):
        return default
    novelty = novelty - novelty.mean()

    max_lag = min(len(novelty) - 2, int(frame_rate * 60.0 / min_bpm * _REFINE_BEATS) + 2)
    n_fft = 1 << int(np.ceil(np.log2(2 * len(novelty))))
    spec = np.fft.rfft(novelty, n_fft)
    ac = np.fft.irfft(spec * np.conj(spec), n_fft)[:max_lag + 1]
    if ac[0] <= 0:
        return default
    ac = ac / ac[0]

    bpms = np.arange(min_bpm, max_bpm, 0.05)
    scores = _comb_score(ac, frame_rate * 60.0 / bpms, _COMB_BEATS)
    coarse = float(bpms[int(np.argmax(scores))])
    lo, hi = preferred
    while coarse < lo and coarse * 2 < max_bpm * 2:
        coarse *= 2
    while coarse >= hi and coarse / 2 >= min_bpm / 2:
        coarse /= 2

    fine = np.arange(coarse - 1.0, coarse + 1.0, 0.005)
    fine_scores = _comb_score(ac, frame_rate * 60.0 / fine, _REFINE_BEATS)
    bpm = float(fine[int(np.argmax(fine_scores))])

    # onset events: kick events, and the fallback from the flux curve
    tr, wr = _pick_events(nov_rest, frame_rate, 0.06, 0.25)
    if tr.size:
        tr = tr + _REST_OFFSET_SEC

    def refine(t, w, b):
        for win, half, step in ((30.0, 0.5, 0.01), (90.0, 0.08, 0.003), (1e9, 0.02, 0.0007),
                                (1e9, 0.003, 0.0002)):
            b = _scan_bpm(t, w, b, half, step, win)
        return b

    cand = []
    if tl.size >= 16:
        bl = refine(tl, wl, bpm)
        pl, rl = _robust_phase(tl, wl, 60.0 / bl)
        cand.append((rl + (1.0 if rl >= _MIN_KICK_CONC else 0.0), bl, pl, tl, wl))   # kick grid wins when usable
    if tr.size >= 16:
        br = refine(tr, wr, bpm)
        pr, rr = _robust_phase(tr, wr, 60.0 / br)
        cand.append((rr * _REST_PENALTY, br, pr, tr, wr))
    if not cand:
        return BeatGrid(bpm=round(bpm, 2), first_beat_sec=0.0, beat_period_sec=round(60.0 / bpm, 6))
    _, bpm, phase, te, we = max(cand, key=lambda c: c[0])

    if abs(bpm - round(bpm)) <= 0.02:
        bpm = float(round(bpm))
        phase, _ = _robust_phase(te, we, 60.0 / bpm)
    period_sec = 60.0 / bpm
    first_beat_sec = phase % period_sec
    return BeatGrid(bpm=round(bpm, 3), first_beat_sec=round(float(first_beat_sec), 4),
                    beat_period_sec=round(period_sec, 6))


# ---------------------------------------------------------------------------------------
# Bar lines (which beat is the 1) and the tempo octave
#
# detect_bpm_and_grid() finds the beat itself precisely, but on its own it put "beat 1" on
# whichever beat came first (so bar lines were right about one time in four) and folded
# every tempo into PREFERRED_BPM, which turned 82 BPM hip-hop into 164 and some 174 BPM
# drum & bass into 87. analyse_beat_grid() adds two decisions on top of that grid, from
# a second, cheap look at the track (mono at samplerate / 8):
#  * octave: only where both T and 2T are plausible DJ tempos (OCTAVE_RANGE). On the fast
#    grid a backbeat (snare / clap) on two of every four beats means the fast tempo
#    (drum & bass two-step); one in four means a backbeat at the slow tempo (hip-hop).
#  * bar phase: for each of the 4 candidate positions of beat 1, how well the kick / snare
#    pattern fits common bar patterns, how much the harmony changes there (chords change on
#    bar lines) and how much louder the next bar is than the previous one (sections,
#    crashes and drops start on bar lines).
# Measured on a synthetic set with known bar lines (tools/grid_benchmark.py).
# ---------------------------------------------------------------------------------------
OCTAVE_RANGE = (78.0, 180.0)
_ST_F, _ST_H = 256, 64          # onset STFT at samplerate/8: 46 ms frames, 11.6 ms hop
_CH_F, _CH_H = 2048, 256        # chroma STFT: 370 ms frames, 46 ms hop
_ONSET_WIN_SEC = 0.035          # an onset belongs to a beat when it is within +-35 ms of it
_BAR_PATTERNS = (               # (kick, snare) strength per beat of the bar, beat 1 first
    ((1, 0, 1, 0), (0, 1, 0, 1)),       # rock / pop / hip-hop backbeat
    ((1, 0, 0.5, 0), (0, 1, 0, 1)),     # backbeat, lighter kick on 3
    ((1, 1, 1, 1), (0, 1, 0, 1)),       # four to the floor with claps on 2 and 4
    ((1, 0, 0, 0), (0, 0, 1, 0)),       # half-time (dubstep, trap)
    ((1, 0, 0, 0), (0, 1, 0, 1)),       # drum & bass two-step
)


@dataclass
class _Structure:
    rate: float              # frames per second of the onset curves
    offset: float            # time of frame 0's centre
    low_on: np.ndarray       # kick-band (30-150 Hz) onset strength per frame
    mid_on: np.ndarray       # snare-band (250-2700 Hz) onset strength per frame
    sub_on: np.ndarray       # sub band (30-90 Hz, longer frames) amplitude rise per frame, 1 = a strong kick
    loud: np.ndarray         # log energy per frame
    chroma_rate: float
    chroma_offset: float
    chroma: np.ndarray       # (frames, 12)
    duration: float


_SUB_F = 512                    # 93 ms frames at samplerate/8: 10.8 Hz bins, enough to tell 50 Hz from 150 Hz
_SUB_BAND = (30.0, 90.0)


def _sub_onsets(x: np.ndarray, nframes: int, rate: float) -> np.ndarray:
    """Onset strength of the sub band, one value per onset-STFT frame (same frame centres). A
    kick's body sits down here; a snare's low body (110-200 Hz) and its noise do not."""
    pad = (_SUB_F - _ST_F) // 2
    xp = np.concatenate([np.zeros(pad, np.float32), x, np.zeros(_SUB_F, np.float32)])
    win = np.hanning(_SUB_F).astype(np.float32)
    freqs = np.fft.rfftfreq(_SUB_F, 1 / rate)
    band = (freqs >= _SUB_BAND[0]) & (freqs <= _SUB_BAND[1])
    e = np.zeros(nframes)
    for s in range(0, nframes, 4096):
        t = min(nframes, s + 4096)
        frames = np.lib.stride_tricks.sliding_window_view(xp[s * _ST_H:(t - 1) * _ST_H + _SUB_F], _SUB_F)[::_ST_H] * win
        e[s:t] = (np.abs(np.fft.rfft(frames, axis=1)) ** 2)[:, band].sum(axis=1)
    # the rise of the band's amplitude, in units of the track's strong kicks - not a ratio to the
    # previous frame: a quiet floor under a snare's noise would make that ratio as large as a kick's
    rise = np.maximum(np.diff(np.sqrt(e), prepend=0.0), 0.0)
    top = float(np.percentile(rise, 99.0)) if rise.size else 0.0
    return rise / top if top > 0 else rise


def _structure_features(samples: np.ndarray, samplerate: int) -> _Structure | None:
    n = len(samples)
    dec = _Decimator(n)
    for a in range(0, n, _CHUNK):
        dec.push(_mono_block(samples, a, a + _CHUNK).astype(np.float32, copy=False), a + _CHUNK >= n)
    x = dec.out
    del dec
    rate = samplerate / _LOW_DECIM
    if x is None or len(x) < _CH_F * 2:
        return None
    win = np.hanning(_ST_F).astype(np.float32)
    freqs = np.fft.rfftfreq(_ST_F, 1 / rate)
    low = (freqs >= _LOW_BAND[0]) & (freqs <= _LOW_BAND[1])
    mid = (freqs >= 250.0) & (freqs <= 2700.0)
    nf = (len(x) - _ST_F) // _ST_H
    low_e, tot = np.zeros(nf), np.zeros(nf)
    mid_b = np.zeros((nf, int(mid.sum())), np.float32)    # per-bin log level of the snare band
    for s in range(0, nf, 4096):
        e = min(nf, s + 4096)
        frames = np.lib.stride_tricks.sliding_window_view(x[s * _ST_H:(e - 1) * _ST_H + _ST_F], _ST_F)[::_ST_H] * win
        sp = np.abs(np.fft.rfft(frames, axis=1)) ** 2
        low_e[s:e] = sp[:, low].sum(axis=1)
        mid_b[s:e] = np.log1p(1e3 * sp[:, mid])
        tot[s:e] = sp.sum(axis=1)
    low_on = np.maximum(np.diff(np.log1p(1e3 * low_e), prepend=0.0), 0.0)
    sub_on = _sub_onsets(x, nf, rate)
    # median over the band's bins of each bin's rise: a snare / clap lifts the whole band, while a
    # chord change or one ringing note lifts a few bins only
    mid_on = np.median(np.maximum(np.diff(mid_b, axis=0, prepend=0.0), 0.0), axis=1)
    loud = np.log(tot + 1e-9)
    del low_e, mid_b, tot
    win2 = np.hanning(_CH_F).astype(np.float32)
    f2 = np.fft.rfftfreq(_CH_F, 1 / rate)
    sel = (f2 >= 65.0) & (f2 <= 2000.0)
    pitch = (np.round(12 * np.log2(f2[sel] / 440.0)) % 12).astype(np.int64)
    fold = np.zeros((int(sel.sum()), 12))
    fold[np.arange(len(pitch)), pitch] = 1.0
    nf2 = (len(x) - _CH_F) // _CH_H
    chroma = np.zeros((nf2, 12))
    for s in range(0, nf2, 256):
        e = min(nf2, s + 256)
        frames = np.lib.stride_tricks.sliding_window_view(x[s * _CH_H:(e - 1) * _CH_H + _CH_F], _CH_F)[::_CH_H] * win2
        chroma[s:e] = np.sqrt(np.abs(np.fft.rfft(frames, axis=1))[:, sel]) @ fold
    return _Structure(rate=rate / _ST_H, offset=_ST_F / 2 / rate, low_on=low_on, mid_on=mid_on, sub_on=sub_on, loud=loud,
                      chroma_rate=rate / _CH_H, chroma_offset=_CH_F / 2 / rate, chroma=chroma,
                      duration=len(x) / rate)


def _beats(st: _Structure, phase: float, period: float) -> np.ndarray:
    return phase + np.arange(max(0, int((st.duration - phase) / period))) * period


def _onsets_at(st: _Structure, beats: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Strongest kick-band and snare-band onset within +-_ONSET_WIN_SEC of each beat."""
    n = len(st.low_on)
    a = np.clip(((beats - _ONSET_WIN_SEC - st.offset) * st.rate).astype(np.int64), 0, n)
    b = np.clip(((beats + _ONSET_WIN_SEC - st.offset) * st.rate).astype(np.int64) + 1, 0, n)
    w = int(np.max(b - a, initial=0))
    if w <= 0:
        return np.zeros(len(beats)), np.zeros(len(beats))
    idx = np.minimum(a[:, None] + np.arange(w)[None, :], n - 1)
    valid = idx < b[:, None]
    lo = np.where(valid, st.low_on[idx], 0.0).max(axis=1)
    mi = np.where(valid, st.mid_on[idx], 0.0).max(axis=1)
    return lo, mi


def _sub_at(st: _Structure, beats: np.ndarray) -> np.ndarray:
    """Strongest sub-band onset within +-_ONSET_WIN_SEC of each beat."""
    n = len(st.sub_on)
    a = np.clip(((beats - _ONSET_WIN_SEC - st.offset) * st.rate).astype(np.int64), 0, n)
    b = np.clip(((beats + _ONSET_WIN_SEC - st.offset) * st.rate).astype(np.int64) + 1, 0, n)
    w = int(np.max(b - a, initial=0))
    if w <= 0:
        return np.zeros(len(beats))
    idx = np.minimum(a[:, None] + np.arange(w)[None, :], n - 1)
    return np.where(idx < b[:, None], st.sub_on[idx], 0.0).max(axis=1)


def _window_mean(arr: np.ndarray, rate: float, offset: float, t0: np.ndarray, t1: np.ndarray) -> np.ndarray:
    """Mean of arr (frames along axis 0) over [t0, t1) for each pair; NaN where the window
    runs off either end of the track (the silence before the first note would otherwise
    read as a huge jump at the first beat)."""
    csum = np.concatenate([np.zeros((1,) + arr.shape[1:]), np.cumsum(arr, axis=0)])
    a = np.clip(((t0 - offset) * rate).astype(np.int64), 0, len(arr))
    b = np.clip(((t1 - offset) * rate).astype(np.int64), 0, len(arr))
    cnt = (b - a).astype(float)
    out = (csum[b] - csum[a]) / np.maximum(cnt, 1).reshape((-1,) + (1,) * (arr.ndim - 1))
    out[cnt < 0.9 * (t1 - t0) * rate] = np.nan
    return out


_SIXTEENTHS_MIN = 0.3                  # event weight at 1/4 + 3/4 of a fast beat, relative to that on the beat + half
_SIXTEENTHS_EACH = 0.05                # ...and each of the two quarters needs this share of all event weight
_KICK_BEAT_MIN = 0.5                   # a kick position counts when it is this strong against the strongest


def _hat_events(samples: np.ndarray, samplerate: int) -> tuple[np.ndarray, np.ndarray]:
    """Onset events above 150 Hz at full rate (hats, snares, melodic onsets): time and weight."""
    frame_rate = samplerate / HOP
    t, w = _pick_events(_norm_novelty(_rest_flux(samples, samplerate), frame_rate), frame_rate, 0.06, 0.25)
    return t + _REST_OFFSET_SEC if t.size else t, w


def _fast_stays(ph: float, pf: float, ks: np.ndarray, events) -> bool:
    """True when the fast grid is the tempo even if the backbeat looks like one in four: either
    the kick is on two beats two fast beats apart (kick on fast 1 and 3; at the slow tempo that
    would be a kick on every beat) or the onsets are packed into the quarters of the fast beat
    (16th hats; at the slow tempo they would be 32nds). ks: the sub-band onset strength (kicks,
    not snare bodies) at each of the 4 fast beats of a bar. No tempo range: the caller only asks
    where both T and 2T are plausible DJ tempos (OCTAVE_RANGE). events() gives the (times,
    weights) of the onsets, computed on demand."""
    kp = ks
    top = float(kp.max())
    if top > 0 and any(kp[a] >= _KICK_BEAT_MIN * top and kp[a + 2] >= _KICK_BEAT_MIN * top for a in (0, 1)):
        return True
    if events is None:
        return False
    t, w = events()
    if t.size < 32:
        return False
    h, _ = np.histogram(((t - ph) / pf) % 1.0, bins=8, range=(0.0, 1.0), weights=w)
    h = h / (h.sum() + 1e-12)
    quarters, beats = h[2] + h[6], h[0] + h[4]
    return bool(min(h[2], h[6]) >= _SIXTEENTHS_EACH and quarters >= _SIXTEENTHS_MIN * beats)


def _choose_octave(st: _Structure, bpm: float, phase: float, events=None) -> tuple[float, float]:
    """(bpm, phase) after deciding between T and 2T where both are plausible."""
    lo, hi = OCTAVE_RANGE
    if 2 * lo <= bpm < hi:
        slow, fast = bpm / 2, bpm
    elif lo <= bpm < hi / 2:
        slow, fast = bpm, bpm * 2
    else:
        return bpm, phase
    pf = 60.0 / fast
    low_ref, mid_ref = float(st.low_on.mean()) + 1e-12, float(st.mid_on.mean()) + 1e-12
    # the fast grid on the hits (a slow grid can sit half a fast beat off, on the hats)
    best = None
    for k in (0, 1):
        ph = phase + k * pf / 2
        kk, ss = _onsets_at(st, _beats(st, ph, pf))
        if len(kk) < 16:
            return bpm, phase
        score = kk.mean() / low_ref + ss.mean() / mid_ref
        if best is None or score > best[0]:
            best = (score, ph, kk, ss)
    _, ph, kk, ss = best
    kp = np.array([kk[j::4].mean() for j in range(4)])
    sp = np.array([ss[j::4].mean() for j in range(4)])
    ksub = _sub_at(st, _beats(st, ph, pf))
    if _fast_stays(ph, pf, np.array([ksub[j::4].mean() for j in range(4)]), events):
        return fast, ph % pf
    excess = sp / (sp.mean() + 1e-12) - kp / (kp.mean() + 1e-12)     # snare beyond what the kick explains
    top = int(np.argmax(excess))
    base = float(np.mean([excess[(top + 1) % 4], excess[(top + 3) % 4]]))
    if excess[top] - base < 0.3:          # no clear backbeat: keep the octave detect_bpm_and_grid chose
        return bpm, phase
    if excess[(top + 2) % 4] - base > 0.4 * (excess[top] - base):
        return fast, ph % pf               # backbeat on 2 of 4 fast beats: the fast tempo
    ps = 60.0 / slow                       # one in four: a backbeat at the slow tempo
    cands = []
    for k in (0, 1):
        kk, ss = _onsets_at(st, _beats(st, (ph + k * pf) % ps, ps))
        cands.append((kk.mean() / low_ref + ss.mean() / mid_ref, (ph + k * pf) % ps))
    return slow, max(cands)[1]


def _corr(a, b) -> float:
    a = np.asarray(a, float) - np.mean(a)
    b = np.asarray(b, float) - np.mean(b)
    na, nb = float(np.linalg.norm(a)), float(np.linalg.norm(b))
    return float(a @ b / (na * nb)) if na > 1e-12 and nb > 1e-12 else 0.0


_BAR_T_MIN = 4.0         # a bar position other than the detector's own needs this paired t over the bars
_PARITY_MIN = 0.3        # beats 1+3 vs 2+4: snare-minus-kick must differ by this much (in mean-normalised units)
_VOTE_MIN = 0.1          # a 1-vs-3 clue counts when the two beats differ by this share of the clue's mean


def _bar_phase(st: _Structure, phase: float, period: float, phi0: int = 0) -> int:
    """Which of the beats phase + k*period (k = 0..3) is beat 1 of the bar. phi0 is the beat the
    detector itself took for the first beat (what the analysis answered before bar lines were
    looked for); it stays the answer unless the track shows another position clearly:
      * beats 1+3 against 2+4: the pair whose snare-minus-kick (both over their means) is the
        lower is the pair with beat 1;
      * beat 1 against 3: where the chord changes, the level jumps up and the kick is stronger (the jump only
        votes: it shows at section starts, not in every bar).
        When those clues disagree, phi0 stays;
      * whatever that picks has to beat phi0 bar by bar (paired t over the bars > 4)."""
    beats = _beats(st, phase, period)
    if len(beats) < 16:
        return phi0
    kk, ss = _onsets_at(st, beats)
    c0 = _window_mean(st.chroma, st.chroma_rate, st.chroma_offset, beats - 2 * period, beats)
    c1 = _window_mean(st.chroma, st.chroma_rate, st.chroma_offset, beats, beats + 2 * period)
    n0, n1 = np.linalg.norm(c0, axis=1), np.linalg.norm(c1, axis=1)
    ok = (n0 > 1e-9) & (n1 > 1e-9) & np.isfinite(n0) & np.isfinite(n1)
    harm = np.zeros(len(beats))
    harm[ok] = 1.0 - np.sum(c0[ok] * c1[ok], axis=1) / (n0[ok] * n1[ok])
    l0 = _window_mean(st.loud, st.rate, st.offset, beats - 4 * period, beats)
    l1 = _window_mean(st.loud, st.rate, st.offset, beats, beats + 4 * period)
    jump = np.nan_to_num(np.maximum(l1 - l0, 0.0))

    def profile(v):
        return np.array([v[j::4].mean() for j in range(4)])

    kp, sp, hp, lp = profile(kk), profile(ss), profile(harm), profile(jump)
    kick_varies = np.std(kp) / (kp.mean() + 1e-12) > 0.05

    # per bar: how well the bar starting at beat 4g+phi fits, for every phi
    def drum_fit(k4, s4):
        return max(0.5 * (_corr(k4, tk) * kick_varies + _corr(s4, ts)) for tk, ts in _BAR_PATTERNS)

    h_mu, h_sd = float(harm.mean()), float(harm.std()) + 1e-12
    nbars = (len(beats) - 3) // 4
    if nbars < 8:
        return phi0
    score = np.zeros((4, nbars))
    for phi in range(4):
        for g in range(nbars):
            a = 4 * g + phi
            score[phi, g] = drum_fit(kk[a:a + 4], ss[a:a + 4]) + 0.5 * (harm[a] - h_mu) / h_sd

    # bars with (nearly) no drums - a beatless intro, a breakdown - say nothing about the bar line
    act = np.array([kk[4 * g:4 * g + 4].sum() / (kk.mean() + 1e-12) + ss[4 * g:4 * g + 4].sum() / (ss.mean() + 1e-12)
                    for g in range(nbars)])
    live = act >= 0.25 * np.median(act)
    if live.sum() < 8:
        live[:] = True

    def paired_t(c):
        d = (score[c] - score[phi0])[live]
        n = len(d)
        sd = float(d.std(ddof=1))
        return float(d.mean()) / (sd / np.sqrt(n) + 1e-12)

    # which pair holds beat 1
    e = sp / (sp.mean() + 1e-12) - kp / (kp.mean() + 1e-12)
    odd, even = e[1] + e[3], e[0] + e[2]
    if abs(odd - even) >= _PARITY_MIN:
        side = (0, 2) if even < odd else (1, 3)
    else:
        side = (0, 1, 2, 3)
    if len(side) == 2:
        a, b = side
        votes = []
        for prof in (hp, lp, kp):
            d = (prof[a] - prof[b]) / (abs(prof).mean() + 1e-12)
            votes.append(0 if abs(d) < _VOTE_MIN else (1 if d > 0 else -1))
        nz = {v for v in votes if v}
        if len(nz) == 1:
            cand = a if nz == {1} else b
        else:                                  # no clue, or the clues disagree: only the bars can move it
            cand = max(side, key=lambda c: paired_t(c) if c != phi0 else -1e9)
    else:
        cand = max(range(4), key=lambda c: paired_t(c) if c != phi0 else -1e9)
    if cand != phi0 and paired_t(cand) > _BAR_T_MIN:
        return cand
    return phi0


def analyse_beat_grid(samples: np.ndarray, samplerate: int) -> BeatGrid:
    """The beat grid the library stores: detect_bpm_and_grid() plus the tempo octave and
    the bar lines. first_beat_sec is beat 1 of a bar, folded into [0, one bar)."""
    grid = detect_bpm_and_grid(samples, samplerate)
    if grid.beat_period_sec <= 0 or len(samples) < samplerate * 4:
        return grid
    st = _structure_features(samples, samplerate)
    if st is None or not (np.any(st.low_on > 0) or np.any(st.mid_on > 0)):
        return grid
    cache: list = []

    def events():
        if not cache:
            cache.append(_hat_events(samples, samplerate))
        return cache[0]
    bpm, phase = _choose_octave(st, grid.bpm, grid.first_beat_sec, events)
    period = 60.0 / bpm
    phase %= period
    phi0 = int(round((grid.first_beat_sec - phase) / period)) % 4     # where the detector put the first beat
    phi = _bar_phase(st, phase, period, phi0)
    first = (phase + phi * period) % (4 * period)
    return BeatGrid(bpm=round(bpm, 3), first_beat_sec=round(float(first), 4), beat_period_sec=round(period, 6))


def detect_key(samples: np.ndarray, samplerate: int) -> KeyResult:
    """Krumhansl-Schmuckler key estimation from an averaged chroma vector."""
    # Downmix (per frame) and stride to bound analysis cost on long tracks; chroma is a slow-moving
    # summary statistic so a coarse hop is enough.
    frame = 8192
    hop = 4096
    n_frames = max(1, (len(samples) - frame) // hop)
    chroma = np.zeros(12)
    window = np.hanning(frame)
    freqs = np.fft.rfftfreq(frame, d=1.0 / samplerate)
    with np.errstate(divide="ignore"):
        midi = 69 + 12 * np.log2(np.maximum(freqs, 1e-6) / 440.0)
    pitch_class = np.round(midi).astype(int) % 12
    valid = (freqs > 55) & (freqs < 5000)

    step = max(1, n_frames // 200)  # cap work on very long tracks
    for i in range(0, n_frames, step):
        start = i * hop
        seg = _mono_block(samples, start, start + frame)
        if seg.shape[0] < frame:
            continue
        mag = np.abs(np.fft.rfft(seg * window))
        for pc in range(12):
            mask = valid & (pitch_class == pc)
            if np.any(mask):
                chroma[pc] += mag[mask].sum()

    if chroma.sum() <= 0:
        return KeyResult(pitch_class=0, is_major=True)

    best_score = -np.inf
    best = (0, True)
    for shift in range(12):
        major = np.roll(_MAJOR_PROFILE, shift)
        minor = np.roll(_MINOR_PROFILE, shift)
        score_major = np.corrcoef(chroma, major)[0, 1]
        score_minor = np.corrcoef(chroma, minor)[0, 1]
        if score_major > best_score:
            best_score, best = score_major, (shift, True)
        if score_minor > best_score:
            best_score, best = score_minor, (shift, False)

    return KeyResult(pitch_class=best[0], is_major=best[1])


@dataclass
class WaveformData:
    """Downsampled per-bucket waveform for rendering (F-10). One row per `bucket_size`
    source samples: [overall_peak, low_energy, mid_energy, high_energy], each 0-255."""
    bucket_size: int
    samplerate: int
    peaks: np.ndarray  # (n_buckets, 4) uint8

    def bucket_seconds(self) -> float:
        return self.bucket_size / self.samplerate


WAVEFORM_BUCKET = 128   # ~2.9 ms at 44.1 kHz -> 344 columns per second


def _finite_block(samples: np.ndarray, a: int, b: int, total: int) -> np.ndarray:
    """Mono float32 mix of samples[a:b] for the waveform builders, as if the whole track had been
    mixed, NaN / inf (a hostile or damaged file, or a caller that skipped load_audio's clean-up)
    turned into silence and the track zero-padded to `total` samples (a clip shorter than one
    bucket - 0-length / a few samples - still yields one bucket instead of failing the reshape)."""
    n = len(samples)
    blk = np.zeros(0, np.float32) if a >= n else _mono_block(samples, a, min(b, n)).astype(np.float32)
    if not np.isfinite(blk).all():
        blk = np.nan_to_num(blk, nan=0.0, posinf=0.0, neginf=0.0)
    if len(blk) < b - a:
        blk = np.pad(blk, (0, b - a - len(blk)))
    return blk


def _block_len(bucket_size: int) -> int:
    return max(bucket_size, (_CHUNK // bucket_size) * bucket_size)


def compute_waveform(samples: np.ndarray, samplerate: int, bucket_size: int = WAVEFORM_BUCKET) -> WaveformData:
    """Per-bucket [peak, low, mid, high] amplitudes (uint8), the way DJ software draws
    band waveforms: the signal is split with proper crossover filters (low < 200 Hz,
    mid 200 Hz - 2.5 kHz, high > 2.5 kHz), and each band's *peak amplitude* is taken per
    ~3 ms bucket.

    The previous version ran a 512-sample FFT per 11.6 ms bucket and summed magnitude
    bins: the low band was only 2-3 FFT bins wide (86 Hz resolution), results jumped
    between neighbouring buckets and the display looked coarse. Bands are scaled against
    a high percentile (not the single loudest sample) with a gentle curve so quiet
    passages still show detail."""
    from scipy.signal import butter, sosfilt

    n_buckets = max(1, max(len(samples), bucket_size) // bucket_size)
    total = n_buckets * bucket_size
    nyq = samplerate / 2
    sos = (butter(4, 200 / nyq, btype="low", output="sos"),
           butter(4, [200 / nyq, 2500 / nyq], btype="band", output="sos"),
           butter(4, 2500 / nyq, btype="high", output="sos"))
    zi = [np.zeros((s_.shape[0], 2)) for s_ in sos]
    peaks = np.empty((4, n_buckets), dtype=np.float64)     # overall, low, mid, high bucket peaks
    step = _block_len(bucket_size)
    for a in range(0, total, step):
        b = min(total, a + step)
        blk = _finite_block(samples, a, b, total)
        lo, hi = a // bucket_size, b // bucket_size
        peaks[0, lo:hi] = np.abs(blk).reshape(hi - lo, bucket_size).max(axis=1)
        for i, s_ in enumerate(sos):
            y, zi[i] = sosfilt(s_, blk, zi=zi[i])
            peaks[i + 1, lo:hi] = np.abs(y).reshape(hi - lo, bucket_size).max(axis=1)
        del blk, y

    def _to_u8(x: np.ndarray) -> np.ndarray:
        ref = np.percentile(x, 99.7) if x.size else 0.0
        if ref <= 0:
            return np.zeros_like(x, dtype=np.uint8)
        v = np.clip(x / ref, 0.0, 1.0) ** 0.8          # mild lift for quieter detail
        return np.round(v * 255).astype(np.uint8)

    out = np.empty((n_buckets, 4), dtype=np.uint8)
    for i in range(4):
        # the overall peak was a float32 array in the whole-signal version: keep its rounding
        out[:, i] = _to_u8(peaks[i].astype(np.float32) if i == 0 else peaks[i])
    return WaveformData(bucket_size=bucket_size, samplerate=samplerate, peaks=out)


# --- display waveform (v7): what the deck lanes and the overview draw ----------------------
# compute_waveform / compute_waveform_detail scale each band against its own loudest part, so
# a quiet pad or hi-hat line fills as much height as the kick and the lane turns into an even
# band with the hits buried in it ("coarse"). The display waveform scales all three bands
# against one shared reference (the loudness of the track as a whole), so a band is drawn as
# loud as it really is next to the others, and a kick or snare stands out of the bed again.
# It also holds each band's peak over about half a cycle of its lowest frequency, so a bass
# note reads as one envelope instead of a saw-tooth of single waves at close zoom.
DISPLAY_HOLD_SEC = (0.010, 0.002, 0.0)     # low / mid / high peak hold (trailing window)


DETAIL_BUCKET = 32       # ~0.7 ms at 44.1 kHz -> ~1380 columns per second
DETAIL_RMS_WINDOW = 256  # RMS window (samples) behind each detail bucket


def compute_waveform_detail(samples: np.ndarray, samplerate: int, bucket_size: int = DETAIL_BUCKET,
                            rms_window: int = DETAIL_RMS_WINDOW) -> np.ndarray:
    """Fine display-only waveform for the zoomed lanes, computed on load from the decoded
    samples (not stored, so existing analysis data stays valid). Returns (n, 6) uint8:
    [peak_low, peak_mid, peak_high, rms_low, rms_mid, rms_high], one row per `bucket_size`
    samples. Same crossover bands and scaling reference as `compute_waveform`; the RMS
    columns are the 'body' layer (RMS over `rms_window` samples ending at the bucket,
    scaled x1.6 so the body fills a visible fraction of the peak outline)."""
    from scipy.signal import butter, sosfilt

    n = max(1, max(len(samples), bucket_size, rms_window) // bucket_size)
    total = n * bucket_size
    nyq = samplerate / 2
    sos = (butter(4, 200 / nyq, btype="low", output="sos"),
           butter(4, [200 / nyq, 2500 / nyq], btype="band", output="sos"),
           butter(4, 2500 / nyq, btype="high", output="sos"))
    zi = [np.zeros((s_.shape[0], 2)) for s_ in sos]
    pks = [np.empty(n, np.float32) for _ in sos]
    mss = [np.empty(n, np.float32) for _ in sos]       # mean square per bucket
    step = _block_len(bucket_size)
    for a in range(0, total, step):
        b = min(total, a + step)
        blk = _finite_block(samples, a, b, total)
        lo, hi = a // bucket_size, b // bucket_size
        for i, s_ in enumerate(sos):
            y, zi[i] = sosfilt(s_, blk, zi=zi[i])
            x = y.astype(np.float32)
            pks[i][lo:hi] = np.abs(x).reshape(hi - lo, bucket_size).max(axis=1)
            mss[i][lo:hi] = (x * x).reshape(hi - lo, bucket_size).mean(axis=1)
        del blk, y, x
    out = np.empty((n, 6), dtype=np.uint8)
    win = max(1, rms_window // bucket_size)
    kernel_pad = np.zeros(win - 1, dtype=np.float32)
    for i in range(3):
        pk, ms = pks[i], mss[i]
        pks[i] = mss[i] = None
        cs = np.cumsum(np.concatenate([kernel_pad, ms]), dtype=np.float64)
        del ms
        cs = np.concatenate([[0.0], cs])
        rms = np.sqrt(np.maximum((cs[win:] - cs[:-win]) / win, 0.0)).astype(np.float32)
        del cs
        # centre the trailing window on its bucket
        shift = win // 2
        if shift:
            rms = np.concatenate([rms[shift:], np.zeros(shift, dtype=np.float32)])
        ref = float(np.percentile(pk[::4], 99.7)) if pk.size else 0.0
        if ref <= 0:
            out[:, i] = 0
            out[:, i + 3] = 0
            continue
        out[:, i] = np.round(np.clip(pk / ref, 0, 1) ** 0.8 * 255).astype(np.uint8)
        out[:, i + 3] = np.round(np.clip(rms * 1.6 / ref, 0, 1) ** 0.8 * 255).astype(np.uint8)
    return out


def compute_display_waveform(samples: np.ndarray, samplerate: int, bucket_size: int = DETAIL_BUCKET,
                             overview_bucket: int = WAVEFORM_BUCKET, rms_window: int = DETAIL_RMS_WINDOW):
    """Display-only waveforms for a loaded track, computed on load from the decoded samples
    (nothing is stored, so the library's analysis data is untouched). Returns
    (overview, detail):
    - overview: (m, 4) uint8 [peak, low, mid, high] per `overview_bucket` samples (the same
      layout as WaveformData.peaks, so the overview and the fallback path draw it as before);
    - detail: (n, 6) uint8 [peak low/mid/high, rms low/mid/high] per `bucket_size` samples
      (the layout compute_waveform_detail returns).
    Unlike those two, all bands share one scale (the loudest band of the track) and each band's
    peak is held over DISPLAY_HOLD_SEC, so hits stand out and bass notes read as envelopes."""
    from scipy.ndimage import maximum_filter1d
    from scipy.signal import butter, sosfilt

    n = max(1, max(len(samples), bucket_size, rms_window) // bucket_size)
    total = n * bucket_size
    nyq = samplerate / 2
    sos = (butter(4, 200 / nyq, btype="low", output="sos"),
           butter(4, [200 / nyq, 2500 / nyq], btype="band", output="sos"),
           butter(4, 2500 / nyq, btype="high", output="sos"))
    zi = [np.zeros((s_.shape[0], 2)) for s_ in sos]
    pks = [np.empty(n, np.float32) for _ in sos]
    mss = [np.empty(n, np.float32) for _ in sos]
    step = _block_len(bucket_size)
    for a in range(0, total, step):
        b = min(total, a + step)
        blk = _finite_block(samples, a, b, total)
        lo, hi = a // bucket_size, b // bucket_size
        for i, s_ in enumerate(sos):
            y, zi[i] = sosfilt(s_, blk, zi=zi[i])
            x = y.astype(np.float32)
            pks[i][lo:hi] = np.abs(x).reshape(hi - lo, bucket_size).max(axis=1)
            mss[i][lo:hi] = (x * x).reshape(hi - lo, bucket_size).mean(axis=1)
        del blk, y, x
    win = max(1, rms_window // bucket_size)
    kernel_pad = np.zeros(win - 1, dtype=np.float32)
    rmss = []
    for i in range(3):
        cs = np.concatenate([[0.0], np.cumsum(np.concatenate([kernel_pad, mss[i]]), dtype=np.float64)])
        mss[i] = None
        rms = np.sqrt(np.maximum((cs[win:] - cs[:-win]) / win, 0.0)).astype(np.float32)
        del cs
        shift = win // 2
        if shift:
            rms = np.concatenate([rms[shift:], np.zeros(shift, dtype=np.float32)])
        hold = int(round(DISPLAY_HOLD_SEC[i] * samplerate / bucket_size))
        if hold > 1:
            # trailing window: a hit starts where it starts (no early attack), its tail is held
            pks[i] = maximum_filter1d(pks[i], size=hold, mode="nearest", origin=(hold - 1) // 2)
        rmss.append(rms)
    loudest = np.maximum(np.maximum(pks[0], pks[1]), pks[2])
    ref = float(np.percentile(loudest[::4], 99.7)) if loudest.size else 0.0
    detail = np.zeros((n, 6), dtype=np.uint8)
    if ref > 0:
        for i in range(3):
            detail[:, i] = np.round(np.clip(pks[i] / ref, 0, 1) ** 0.8 * 255).astype(np.uint8)
            detail[:, i + 3] = np.round(np.clip(rmss[i] * 1.6 / ref, 0, 1) ** 0.8 * 255).astype(np.uint8)
    del pks, rmss
    factor = max(1, overview_bucket // bucket_size)
    m = max(1, n // factor)
    grouped = detail[:m * factor, :3].reshape(m, factor, 3).max(axis=1)
    overview = np.empty((m, 4), dtype=np.uint8)
    overview[:, 1:] = grouped
    overview[:, 0] = grouped.max(axis=1)
    return overview, detail
