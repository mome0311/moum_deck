"""Audio file decoding (F-22: mp3 / AAC(m4a) / ALAC / wav / aiff / flac / Ogg Vorbis / Opus).

wav/aiff/flac and Ogg Vorbis / Opus - and mp3, with libsndfile >= 1.1 (the bundled soundfile
wheel) - are decoded directly via libsndfile (soundfile), no external binary needed; an Ogg or
mp3 file libsndfile cannot read (an older libsndfile, an odd stream) falls back to ffmpeg. m4a(AAC)/ALAC (and mp3 if
libsndfile can't read it) are decoded by shelling out to the `ffmpeg` binary, which must be
on PATH (see README_ja.md, "インストール"). Decoded PCM is cached on disk next to the analysis
cache so repeated loads of the same file are fast (see library/analysis_cache.py).
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf

from ..ffmpeg_setup import find_ffmpeg

# .ogg / .oga: Ogg Vorbis (or FLAC / Opus in an Ogg file), .opus: Opus (moum player's D-6)
SUPPORTED_EXTENSIONS = {".mp3", ".m4a", ".alac", ".wav", ".aiff", ".aif", ".flac", ".ogg", ".oga", ".opus"}
_SOUNDFILE_EXTENSIONS = {".wav", ".aiff", ".aif", ".flac"}
_FFMPEG_EXTENSIONS = {".mp3", ".m4a", ".alac"}
_SOUNDFILE_FIRST_EXTENSIONS = {".mp3", ".ogg", ".oga", ".opus"}   # libsndfile, then ffmpeg

ENGINE_SAMPLERATE = 44100
FFMPEG_TIMEOUT_SEC = 20 * 60   # a hung ffmpeg must not block a load worker forever


class UnsupportedFormatError(Exception):
    pass


class DecodeError(Exception):
    pass


@dataclass
class LoadedTrack:
    samples: np.ndarray  # (n_samples, 2) float32, resampled to ENGINE_SAMPLERATE
    samplerate: int
    duration_sec: float
    path: Path


def ffmpeg_available() -> bool:
    return find_ffmpeg() is not None


_ffmpeg_cached: bool | None = None


def reset_ffmpeg_cache():
    """ffmpeg was just installed: the next playable_here() looks again."""
    global _ffmpeg_cached
    _ffmpeg_cached = None


def playable_here(path) -> bool:
    """Can this file be decoded on this machine? AAC (m4a) / ALAC need ffmpeg; without it
    such tracks are hidden from the library instead of failing on load. The ffmpeg lookup is
    done once per run (installing ffmpeg takes effect after a restart)."""
    global _ffmpeg_cached
    ext = Path(str(path)).suffix.lower()
    if ext not in (".m4a", ".alac"):
        return True
    if _ffmpeg_cached is None:
        _ffmpeg_cached = ffmpeg_available()
    return _ffmpeg_cached


def _to_stereo(data: np.ndarray) -> np.ndarray:
    if data.ndim == 1:
        return np.column_stack([data, data]).astype(np.float32)
    if data.shape[1] == 1:
        return np.column_stack([data[:, 0], data[:, 0]]).astype(np.float32)
    if data.shape[1] > 2:
        return data[:, :2].astype(np.float32)
    return data.astype(np.float32, copy=False)     # already float32 stereo: no second copy of a long file


def _resample(data: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """Band-limited polyphase sample-rate conversion (e.g. 44.1 <-> 48 kHz). The old
    linear interpolation dulled the top end and folded aliases into the audible range,
    so picking a different engine sample rate made every track sound worse."""
    if src_rate == dst_rate or data.shape[0] == 0:
        return data
    from math import gcd

    from scipy.signal import resample_poly

    g = gcd(int(src_rate), int(dst_rate))
    up, down = int(dst_rate) // g, int(src_rate) // g
    if up <= 2000 and down <= 2000:
        return resample_poly(data, up, down, axis=0).astype(np.float32)
    return _resample_linear(data, src_rate, dst_rate)


def _resample_linear(data: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    if src_rate == dst_rate or data.shape[0] == 0:
        return data
    duration = data.shape[0] / src_rate
    n_out = max(1, int(round(duration * dst_rate)))
    src_positions = np.linspace(0, data.shape[0] - 1, num=n_out)
    idx0 = np.floor(src_positions).astype(np.int64)
    idx1 = np.clip(idx0 + 1, 0, data.shape[0] - 1)
    frac = (src_positions - idx0)[:, None]
    return (data[idx0] * (1 - frac) + data[idx1] * frac).astype(np.float32)


_OGG_EXTENSIONS = {".ogg", ".oga", ".opus"}
_OGG_RESYNC_BYTES = 64 * 1024     # how far past a damaged page we look for the next one


def ogg_has_several_streams(path: Path) -> bool:
    """True when an Ogg file holds more than one logical stream: a chained file (two
    recordings joined end to end, as some recorders and streams save them) or a
    multiplexed one. libsndfile reads only the first stream of such a file - the rest of the
    set would silently go missing - so those are decoded by ffmpeg from the start.

    Only the 27-byte page headers are read (each page is skipped by its segment table), so
    this costs a few milliseconds even for a long file."""
    starts = 0
    try:
        with open(path, "rb") as fh:
            while True:
                head = fh.read(27)
                if len(head) < 27:
                    return False
                if head[:4] != b"OggS":
                    # a damaged page: look for the next capture pattern nearby, else give up
                    here = fh.tell() - len(head)
                    fh.seek(here + 1)
                    window = fh.read(_OGG_RESYNC_BYTES)
                    at = window.find(b"OggS")
                    if at < 0:
                        return False
                    fh.seek(here + 1 + at)
                    continue
                if head[5] & 0x02:          # beginning-of-stream page
                    starts += 1
                    if starts > 1:
                        return True
                segments = fh.read(head[26])
                if len(segments) < head[26]:
                    return False
                fh.seek(sum(segments), 1)
    except OSError:
        return False     # unreadable here: the decoder says what is wrong


def _decode_via_soundfile(path: Path) -> tuple[np.ndarray, int]:
    try:
        data, samplerate = sf.read(str(path), dtype="float32", always_2d=True)
    except Exception as exc:  # noqa: BLE001 - surfaced as DecodeError for the caller
        raise DecodeError(f"failed to decode {path.name}: {exc}") from exc
    return _to_stereo(data), samplerate


def _decode_via_ffmpeg(path: Path, target_samplerate: int) -> tuple[np.ndarray, int]:
    if not ffmpeg_available():
        raise DecodeError(
            f"ffmpeg not found on PATH; required to decode {path.suffix} files (install ffmpeg and restart moum deck)"
        )
    cmd = [
        # "file:" makes ffmpeg treat it as a local file whatever the name looks like
        # (otherwise a name such as "concat:..." or "http..." picks another protocol)
        find_ffmpeg() or "ffmpeg", "-nostdin", "-v", "error", "-i", "file:" + str(path),
        "-f", "f32le", "-ac", "2", "-ar", str(target_samplerate), "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, check=True, timeout=FFMPEG_TIMEOUT_SEC)
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.decode(errors="ignore").strip()[-500:]     # a damaged file can make ffmpeg very chatty
        raise DecodeError(f"ffmpeg failed to decode {path.name}: {detail}") from exc
    except subprocess.TimeoutExpired as exc:
        raise DecodeError(f"ffmpeg took too long to decode {path.name} (gave up after "
                          f"{FFMPEG_TIMEOUT_SEC // 60} minutes)") from exc
    except OSError as exc:      # found on PATH but cannot be started
        raise DecodeError(f"could not run ffmpeg for {path.name}: {exc}") from exc
    raw = np.frombuffer(proc.stdout, dtype=np.float32)
    if raw.size == 0:
        raise DecodeError(f"ffmpeg produced no audio for {path.name} (corrupt or unsupported file)")
    data = raw.reshape(-1, 2)
    return data, target_samplerate


def load_audio(path: Path, target_samplerate: int = ENGINE_SAMPLERATE) -> LoadedTrack:
    """Decode `path` fully into memory, resampled to `target_samplerate` (the engine's
    configured sample rate - see Settings > Audio buffer's sample rate choice), stereo."""
    path = Path(path)
    ext = path.suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise UnsupportedFormatError(f"unsupported extension: {ext}")

    try:
        return _load_audio(path, ext, target_samplerate)
    except MemoryError as exc:   # a multi-hour file on a small machine: a clear message, not a crash
        raise DecodeError(f"not enough memory to load {path.name} (too long for this computer)") from exc


def _load_audio(path: Path, ext: str, target_samplerate: int) -> LoadedTrack:
    if ext in _SOUNDFILE_EXTENSIONS:
        data, samplerate = _decode_via_soundfile(path)
    elif ext in _OGG_EXTENSIONS and ogg_has_several_streams(path) and ffmpeg_available():
        data, samplerate = _decode_via_ffmpeg(path, target_samplerate)
    elif ext in _SOUNDFILE_FIRST_EXTENSIONS:
        try:
            data, samplerate = _decode_via_soundfile(path)
        except DecodeError:
            data, samplerate = _decode_via_ffmpeg(path, target_samplerate)
    elif ext in _FFMPEG_EXTENSIONS:
        data, samplerate = _decode_via_ffmpeg(path, target_samplerate)
    else:  # pragma: no cover - guarded by SUPPORTED_EXTENSIONS check above
        raise UnsupportedFormatError(f"unsupported extension: {ext}")

    if data.shape[0] == 0:
        raise DecodeError(f"{path.name} contains no audio (empty file)")

    if not np.isfinite(data).all():
        # a NaN / inf from a decoder would poison the biquad state (EQ / filter) for good
        data = np.nan_to_num(data, nan=0.0, posinf=0.0, neginf=0.0)

    if samplerate != target_samplerate:
        data = _resample(data, samplerate, target_samplerate)
        samplerate = target_samplerate

    duration_sec = data.shape[0] / samplerate
    return LoadedTrack(samples=data, samplerate=samplerate, duration_sec=duration_sec, path=path)
