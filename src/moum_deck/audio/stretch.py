"""Variable-speed playback with optional pitch-preserving time-stretch (key lock).

The whole track is decoded into memory (see decode.py) so random-access seeking (cue
points, loops, scratch) is just array indexing. Two read modes:

- direct varispeed (key lock OFF, or while scratching): band-limited (windowed-sinc)
  resampling at the current rate. This changes pitch with tempo, matching vinyl/turntable feel,
  which is expected behaviour while physically scratching even in software that has
  key lock enabled elsewhere.
- WSOLA (key lock ON, normal playback/pitch-bend): time-domain Waveform-Similarity
  Overlap-Add. Keeps pitch constant while the effective playback rate changes with the
  tempo fader. Chosen over a phase-vocoder because it needs no persistent phase state
  and stays correct across scratch <-> keylock mode switches and instant seeks.
"""
from __future__ import annotations

import threading

import numpy as np
from scipy import fft as sfft
from numpy.lib.stride_tricks import sliding_window_view


def _lerp_read(source: np.ndarray, positions: np.ndarray) -> np.ndarray:
    """Linear-interpolated read of `source` (n_samples, channels) at fractional `positions`.
    Positions outside the valid range are clamped to silence at the edges."""
    n = source.shape[0]
    idx0 = np.floor(positions).astype(np.int64)
    frac = (positions - idx0)[:, None]
    idx0c = np.clip(idx0, 0, n - 1)
    idx1c = np.clip(idx0 + 1, 0, n - 1)
    valid = (positions >= 0) & (positions < n)
    out = source[idx0c] * (1 - frac) + source[idx1c] * frac
    out[~valid] = 0.0
    return out


SINC_TAPS = 16   # 8 source samples each side of the read position
SINC_PHASES = 512        # sub-sample positions in the precomputed kernel table
_CUTOFF_STEPS = 100      # the anti-alias cutoff (1 / rate) is quantised to 1 %
_SINC_TABLES: dict[int, np.ndarray] = {}


def _sinc_table(cutoff_key: int) -> np.ndarray:
    """(SINC_PHASES + 1, SINC_TAPS) float32 table of normalised Blackman-windowed sinc
    kernels, one row per sub-sample phase, for the cutoff `cutoff_key / 100`. Built once per
    cutoff bucket (it used to be recomputed - np.sinc plus two cosines over frames x taps -
    for every block of every deck)."""
    table = _SINC_TABLES.get(cutoff_key)
    if table is None:
        half = SINC_TAPS // 2
        frac = np.arange(SINC_PHASES + 1) / SINC_PHASES
        k = np.arange(-half + 1, half + 1)                     # -7 .. 8
        x = k[None, :] - frac[:, None]                           # distance to each tap
        kernel = np.sinc(x * (cutoff_key / _CUTOFF_STEPS))
        u = np.clip(x / half, -1.0, 1.0)                         # Blackman window over |x| < half
        kernel *= 0.42 + 0.5 * np.cos(np.pi * u) + 0.08 * np.cos(2 * np.pi * u)
        kernel /= np.maximum(kernel.sum(axis=1, keepdims=True), 1e-9)
        table = kernel.astype(np.float32)
        _SINC_TABLES[cutoff_key] = table
    return table


_SINC_TABLES2: dict[int, np.ndarray] = {}


def _sinc_table2(cutoff_key: int) -> np.ndarray:
    """(SINC_PHASES, 2, SINC_TAPS) float32: kernel row and its step to the next phase side
    by side, so one gather per output sample yields both (kernel = row + step * weight)."""
    table = _SINC_TABLES2.get(cutoff_key)
    if table is None:
        base = _sinc_table(cutoff_key)
        table = np.ascontiguousarray(np.stack([base[:-1], base[1:] - base[:-1]], axis=1))
        _SINC_TABLES2[cutoff_key] = table
    return table


_sinc_table(_CUTOFF_STEPS)
_sinc_table2(_CUTOFF_STEPS)


def _sinc_read(source: np.ndarray, positions: np.ndarray, rate: float) -> np.ndarray:
    """Band-limited (windowed-sinc) read of `source` at fractional `positions`.

    Linear interpolation (the previous varispeed path) acts as a poor low-pass: it dulls
    the top end and, when speeding up, folds content above the new Nyquist back down as
    audible grit - exactly "the sound gets worse when the tempo changes". This uses a
    16-tap Blackman-windowed sinc whose cutoff drops to 1/rate when playing faster than
    normal (anti-aliasing), normalised to unity gain. The kernels come from a polyphase
    table (512 phases, linearly interpolated between neighbouring phases: error < -90 dB)
    instead of being evaluated per sample."""
    n = source.shape[0]
    half = SINC_TAPS // 2
    idx0 = np.floor(positions).astype(np.int64)
    scaled = (positions - idx0) * SINC_PHASES
    phase = np.minimum(scaled.astype(np.int64), SINC_PHASES - 1)
    weight = (scaled - phase).astype(np.float32)
    cutoff = min(1.0, 1.0 / abs(rate)) if rate else 1.0
    key = max(1, int(round(cutoff * _CUTOFF_STEPS)))
    first = int(idx0.min())
    lo, hi = first - half + 1, int(idx0.max()) + half + 1
    if lo >= 0 and hi <= n:
        # the common case, every tap inside the track: kernels from the stacked table
        # (one gather), source windows as a strided view of ONE contiguous slice (no
        # per-sample index array, no clipping, no edge masking)
        rows = _sinc_table2(key)[phase]                           # (frames, 2, taps)
        kernel = rows[:, 0] + rows[:, 1] * weight[:, None]
        seg = source[lo:hi]
        if seg.flags.c_contiguous:       # overlapping (frames, ch, taps) view, built directly (cheap)
            stride0, stride1 = seg.strides
            view = np.ndarray((hi - lo - SINC_TAPS + 1, seg.shape[1], SINC_TAPS), dtype=seg.dtype,
                              buffer=seg, strides=(stride0, stride1, stride0))
        else:
            view = sliding_window_view(seg, SINC_TAPS, axis=0)
        windows = view[idx0 - first]                                # (frames, ch, taps)
        return np.einsum("fct,ft->fc", windows, kernel)
    table = _sinc_table(key)
    low = table[phase]
    kernel = low + (table[phase + 1] - low) * weight[:, None]
    idx = np.clip(idx0[:, None] + np.arange(-half + 1, half + 1)[None, :], 0, n - 1)
    out = np.einsum("ft,ftc->fc", kernel, source[idx])
    valid = (positions >= 0) & (positions < n)
    out[~valid] = 0.0
    return out


class VariableRateReader:
    """Streaming reader over an in-memory track with seek / rate / key-lock control."""

    # WSOLA parameters, chosen by measurement on real music (spectral distance between
    # the stretched output and the source, frame-matched in source time - see
    # docs/PJ_moum_deck_00_STATE.md DEC-37): the old 2048-sample / 75%-overlap setting
    # summed 4 frames taken at slightly different offsets, a comb filter heard as a
    # metallic / phasey mid range (distance 0.36-0.43 at +4% / -6%); ~70 ms frames at
    # 50% overlap with a +-11.6 ms search measured 0.15-0.16, and a larger search
    # radius made it worse again. Sizes are for 44.1 kHz and scale with the rate.
    DEFAULT_FRAME_SEC = 3072 / 44100
    DEFAULT_SEARCH_SEC = 512 / 44100

    def __init__(self, source: np.ndarray, samplerate: int,
                 frame_size: int | None = None, hop_ratio: float = 0.5, search_radius: int | None = None):
        if frame_size is None:
            frame_size = int(round(self.DEFAULT_FRAME_SEC * samplerate / 2)) * 2
        if search_radius is None:
            search_radius = int(round(self.DEFAULT_SEARCH_SEC * samplerate))
        self.source = source  # (n_samples, channels) float32
        self.samplerate = samplerate
        self.channels = source.shape[1]
        self.frame_size = frame_size
        self.hop_out = max(1, int(frame_size * hop_ratio))
        self.search_radius = search_radius

        self.position = 0.0  # fractional source-sample read position (WSOLA: the *next* frame)
        self.rate = 1.0
        self.keylock = False

        # Seeks come from the UI / HID / MIDI threads while the audio thread is inside a
        # read. A read works on a local copy of the position and only commits it if no
        # seek happened meanwhile (`_seek_gen`), so a seek is never overwritten by the
        # read that was already running. WSOLA state is only ever touched by the audio
        # thread: a seek just flags `_needs_reset`, the next keylock read does the reset.
        self._lock = threading.Lock()
        self._seek_gen = 0
        self._needs_reset = False
        self._lead = 0.0     # source samples the WSOLA FIFO holds beyond what was played

        self._fifo = np.zeros((0, self.channels), dtype=np.float64)
        self._window = np.hanning(frame_size)
        # COLA normalization for Hann window at hop = frame_size/4 (75% overlap): the
        # overlap-added window sum converges to a constant of 2.0; dividing it out keeps
        # WSOLA output at roughly unity gain relative to the source (verified numerically,
        # not just the textbook approximation - see tests/test_stretch.py).
        # (general form: a Hann window overlap-added every `hop` samples sums to
        # frame / (2 * hop), i.e. 2.0 at 75% overlap and 1.0 at 50%)
        self._ola_gain = 2.0 * self.hop_out / frame_size
        self._ola_buffer = np.zeros((frame_size, self.channels), dtype=np.float64)
        self._last_frame = np.zeros((frame_size, self.channels), dtype=np.float64)
        self._have_last_frame = False

    @property
    def audible_position(self) -> float:
        """Source position of the sample being heard right now. With key lock the WSOLA
        FIFO is filled a hop (up to ~35 ms) ahead of what is output, so `position` runs
        ahead of the audio in a sawtooth; phase / display / loop decisions use this."""
        with self._lock:
            return max(0.0, self.position - self._lead)

    def seek(self, sample_pos: float):
        pos = max(0.0, min(float(len(self.source)), float(sample_pos)))
        with self._lock:
            self.position = pos
            self._lead = 0.0
            self._seek_gen += 1
            self._needs_reset = True

    def set_rate(self, rate: float):
        self.rate = rate

    def set_keylock(self, enabled: bool):
        if enabled != self.keylock:
            with self._lock:
                self.position = max(0.0, self.position - self._lead)   # drop the FIFO's lead
                self._lead = 0.0
                self._seek_gen += 1
                self._needs_reset = True
        self.keylock = enabled

    def _commit(self, gen: int, position: float, lead: float = 0.0):
        """Store the position a read ended at - unless a seek came in while it ran."""
        with self._lock:
            if self._seek_gen == gen:
                self.position = position
                self._lead = lead

    def _reset_wsola_state(self, position: float):
        """Audio thread only. Empties the WSOLA state and primes the overlap-add with one
        frame taken a hop *before* `position` (its output is discarded): the first real
        hop is then a crossfade of identical audio. A zeroed buffer made it the rising
        half of the window alone - a ~35 ms fade-in on every loop wrap, hot cue, jump."""
        self._have_last_frame = False
        self._fifo = np.zeros((0, self.channels), dtype=np.float64)
        self._ola_buffer[:] = 0.0
        prime_from = position - self.hop_out * self.rate
        if self.rate > 0 and prime_from >= 0 and position < len(self.source):
            self._next_wsola_hop(prime_from)

    def read_direct(self, num_frames: int) -> np.ndarray:
        """Bypass WSOLA entirely: used for scratch/jog-touch, where pitch is expected
        to follow speed exactly like a real turntable."""
        if num_frames == 0:
            return np.zeros((0, self.channels), dtype=np.float32)
        with self._lock:
            gen = self._seek_gen
            start = self.position
        rate = self.rate
        if rate == 1.0 and float(start).is_integer():
            # exact 1x playback on sample boundaries: a plain copy, no filtering at all
            i = int(start)
            out = np.zeros((num_frames, self.channels), dtype=np.float32)
            chunk = self.source[max(0, i):max(0, i + num_frames)]
            out[:len(chunk)] = chunk
            self._commit(gen, start + num_frames)
            return out
        positions = start + np.arange(num_frames) * rate
        out = _sinc_read(self.source, positions, rate)
        self._commit(gen, float(positions[-1] + rate))
        return out

    def read_ramp(self, rate_from: float, rate_to: float, num_frames: int) -> np.ndarray:
        """Direct read whose speed glides from rate_from to rate_to over the block
        (either may be negative = backwards). Used for scratching, where the speed follows
        the hand and must not jump from block to block (that clicks)."""
        if num_frames == 0:
            return np.zeros((0, self.channels), dtype=np.float32)
        with self._lock:
            gen = self._seek_gen
            start = self.position
        if num_frames > 1:
            steps = rate_from + (rate_to - rate_from) * (np.arange(num_frames) / (num_frames - 1))
        else:
            steps = np.full(1, float(rate_from))
        positions = np.empty(num_frames)
        positions[0] = start
        np.cumsum(steps[:-1], out=positions[1:])
        positions[1:] += start
        cutoff_rate = max(1.0, abs(rate_from), abs(rate_to))
        out = _sinc_read(self.source, positions, cutoff_rate)
        self._commit(gen, max(0.0, min(float(len(self.source)), float(positions[-1] + steps[-1]))))
        return out

    def read(self, num_frames: int) -> np.ndarray:
        if not self.keylock or abs(self.rate) < 1e-6:
            return self.read_direct(num_frames)

        with self._lock:
            gen = self._seek_gen
            position = self.position
            reset, self._needs_reset = self._needs_reset, False
        if reset:
            self._reset_wsola_state(position)
        rate = self.rate
        while self._fifo.shape[0] < num_frames:
            hop, position = self._next_wsola_hop(position)
            self._fifo = np.concatenate([self._fifo, hop], axis=0)

        out = self._fifo[:num_frames].astype(np.float32)
        self._fifo = self._fifo[num_frames:]
        self._commit(gen, position, self._fifo.shape[0] * rate)
        return out

    def _next_wsola_hop(self, position: float) -> tuple[np.ndarray, float]:
        """Produce one hop's worth (`hop_out` samples) of pitch-preserved audio from the
        source frame at `position`; returns it with the position advanced by
        hop_out * rate (the WSOLA input hop)."""
        ideal_center = position
        start = int(round(ideal_center)) - self.search_radius
        end = int(round(ideal_center)) + self.frame_size + self.search_radius
        start_c = max(0, start)
        end_c = min(len(self.source), end)
        region = self.source[start_c:end_c]

        if region.shape[0] < self.frame_size:
            padded = np.zeros((self.frame_size, self.channels), dtype=np.float32)
            n = min(self.frame_size, region.shape[0])
            padded[:n] = region[:n]
            frame = padded
        else:
            if self._have_last_frame and region.shape[0] > self.frame_size:
                best_offset = self._best_match_offset(region)
            else:
                best_offset = int(round(ideal_center)) - start_c
                best_offset = max(0, min(region.shape[0] - self.frame_size, best_offset))
            frame = region[best_offset:best_offset + self.frame_size]

        # (float32 source x float64 window -> float64, straight into the buffer the next
        # hop's correlation template is read from)
        windowed = self._last_frame
        np.multiply(frame, self._window[:, None], out=windowed)

        # Standard overlap-add: sum this synthesis frame into the accumulator, emit the
        # now-final leading hop, then slide the accumulator forward by one hop.
        buf = self._ola_buffer
        buf += windowed
        out_hop = buf[:self.hop_out] * self._ola_gain
        buf[:-self.hop_out] = buf[self.hop_out:]
        buf[-self.hop_out:] = 0.0

        self._have_last_frame = True
        return out_hop, ideal_center + self.hop_out * self.rate

    def _best_match_offset(self, region: np.ndarray) -> int:
        """Cross-correlate the tail of the previous synthesized frame against candidate
        offsets in `region` to keep waveform continuity (this is the 'WS' in WSOLA).

        Vectorized over all candidate offsets at once (a per-offset Python loop here
        measured at ~92% of the entire real-time audio budget for a single deck with
        keylock on - see docs/PJ_moum_deck_00_STATE.md DEC-17/L-15 - the same "Python
        loop instead of vectorized numpy" anti-pattern as L-01). The correlation is one
        FFT convolution and the candidate window energies a running sum of squares, so
        the cost no longer grows with candidates x overlap (the old matrix product built
        a ~12 MB float64 copy of every candidate window per hop).
        """
        overlap = self.frame_size - self.hop_out
        last = self._last_frame[self.hop_out:self.hop_out + overlap]
        template = (last[:, 0] + last[:, 1]) * 0.5 if self.channels == 2 else last.mean(axis=1)
        max_start = region.shape[0] - self.frame_size
        if max_start <= 0:
            return 0
        center = max(0, min(max_start, max_start // 2))
        lo = max(0, center - self.search_radius)
        hi = min(max_start, center + self.search_radius)

        template_energy = np.dot(template, template) + 1e-9
        part = region[lo:hi + overlap]
        if self.channels == 2:
            seg = np.add(part[:, 0], part[:, 1], dtype=np.float64)
            seg *= 0.5
        else:
            seg = part.mean(axis=1, dtype=np.float64)
        # cross-correlation of the template against every candidate position: the valid
        # part of a linear correlation equals a circular one of any length >= len(seg),
        # so the FFT is only as long as the search window (a linear convolution needed
        # one nearly twice that)
        nfft = sfft.next_fast_len(seg.shape[0], real=True)
        spectrum = sfft.rfft(seg, nfft)
        spectrum *= np.conj(sfft.rfft(template, nfft))
        scores_num = sfft.irfft(spectrum, nfft)[:seg.shape[0] - overlap + 1]
        squares = np.empty(seg.shape[0] + 1)
        squares[0] = 0.0
        np.cumsum(seg * seg, out=squares[1:])
        seg_energy = np.maximum(squares[overlap:overlap + scores_num.shape[0]]
                                - squares[:scores_num.shape[0]], 0.0)
        scores = scores_num / (np.sqrt(seg_energy * template_energy) + 1e-9)
        return lo + int(np.argmax(scores))
