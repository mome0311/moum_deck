"""Master-bus recording (common feature list, stage 3 item pulled forward on request).

Master audio only - headphone/cue monitoring is never captured, matching the explicit
spec constraint ("録音はマスター音のみ。ヘッドホンのモニター音は含めない").

Writing to disk must never happen on the realtime audio callback thread: disk I/O can
block for tens of milliseconds (more under load), which would show up as exactly the
audio dropouts F-20/F-21 forbid. So `push()` (called from the callback) only ever does a
non-blocking queue put; a separate writer thread drains the queue and does the actual
file I/O. If the writer thread falls behind (slow disk), `push()` drops the oldest-style
overflow rather than blocking - a recording with a few dropped blocks is recoverable,
audio glitches during a live set are not.
"""
from __future__ import annotations

import queue
import threading
from pathlib import Path

import numpy as np
import soundfile as sf

QUEUE_MAXSIZE = 400  # generous headroom (several seconds at typical block sizes)


class Recorder:
    def __init__(self):
        self._file: sf.SoundFile | None = None
        self._queue: "queue.Queue[np.ndarray | None]" = queue.Queue(maxsize=QUEUE_MAXSIZE)
        self._thread: threading.Thread | None = None
        self._recording = False
        self._dropped_blocks = 0
        self._frames_written = 0
        self._samplerate = 44100
        self._write_error: str | None = None

    @property
    def is_recording(self) -> bool:
        return self._recording

    @property
    def dropped_blocks(self) -> int:
        return self._dropped_blocks

    @property
    def write_error(self) -> str | None:
        return self._write_error

    @property
    def elapsed_sec(self) -> float:
        return self._frames_written / self._samplerate if self._samplerate else 0.0

    def start(self, path: Path, samplerate: int, channels: int = 2):
        if self._recording:
            self.stop()
        self._file = sf.SoundFile(str(path), mode="w", samplerate=samplerate,
                                   channels=channels, subtype="PCM_16")
        # a block the audio thread pushed while the previous recording was stopping can sit
        # in the queue behind the stop marker: it belongs to that recording, not to this one
        try:
            while True:
                self._queue.get_nowait()
        except queue.Empty:
            pass
        self._samplerate = samplerate
        self._frames_written = 0
        self._dropped_blocks = 0
        self._write_error = None
        self._recording = True
        self._thread = threading.Thread(target=self._writer_loop, daemon=True, name="recorder-writer")
        self._thread.start()

    def push(self, block: np.ndarray):
        """Non-blocking; safe to call from the realtime audio callback every tick,
        recording or not (it is a no-op when not recording)."""
        if not self._recording:
            return
        try:
            self._queue.put_nowait(block.copy())
        except queue.Full:
            self._dropped_blocks += 1

    def _writer_loop(self):
        while True:
            block = self._queue.get()
            if block is None:
                break
            try:
                # PCM_16 wraps around instead of saturating: a master level above 1.0
                # (limiter off) would come out as loud noise. Clip on the writer thread.
                self._file.write(np.clip(np.nan_to_num(block), -1.0, 1.0))
                self._frames_written += block.shape[0]
            except Exception as exc:  # noqa: BLE001 - surfaced via write_error, never raised
                self._write_error = str(exc)

    def stop(self) -> Path | None:
        if not self._recording:
            return None
        self._recording = False
        self._queue.put(None)
        if self._thread:
            self._thread.join(timeout=5.0)
        path = Path(self._file.name) if self._file else None
        if self._file:
            self._file.close()
            self._file = None
        return path
