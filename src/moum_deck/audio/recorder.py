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

import logging
import queue
import threading
import time
from pathlib import Path

import numpy as np
import soundfile as sf

QUEUE_MAXSIZE = 400  # generous headroom (several seconds at typical block sizes)
TAP_SECONDS = 6      # how far back the picture may look (the mix video's wobbling line)
STOP_WAIT_SEC = 5.0  # how long stop() waits for the writer to flush and close the file

logger = logging.getLogger(__name__)


class _Job:
    """One recording: its own file, queue and stop flag. The writer thread of a recording only
    ever touches its own job, so a writer that is still flushing a slow disk after stop() can
    never write into (or close) the next recording's file."""

    def __init__(self, file: sf.SoundFile):
        self.file = file
        self.path = Path(file.name)
        self.queue: "queue.Queue[np.ndarray | None]" = queue.Queue(maxsize=QUEUE_MAXSIZE)
        self.stopping = threading.Event()
        self.closed = threading.Event()

    def write(self, block: np.ndarray):
        # PCM_16 wraps around instead of saturating: a master level above 1.0
        # (limiter off) would come out as loud noise. Clip on the writer thread.
        self.file.write(np.clip(np.nan_to_num(block), -1.0, 1.0))


class Recorder:
    def __init__(self):
        self._job: _Job | None = None
        self._unclosed: list[_Job] = []          # stopped or running recordings whose file is not closed yet
        self._thread: threading.Thread | None = None
        self._recording = False
        self._dropped_blocks = 0
        self._frames_written = 0
        self._samplerate = 44100
        self._write_error: str | None = None
        self._tap: np.ndarray | None = None      # mono ring of the latest samples (off unless enable_tap())
        self._pushed_frames = 0                  # frames offered since start(): the clock the tap is indexed by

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
        job = _Job(sf.SoundFile(str(path), mode="w", samplerate=samplerate,
                                channels=channels, subtype="PCM_16"))
        self._samplerate = samplerate
        self._frames_written = 0
        self._dropped_blocks = 0
        self._write_error = None
        self._tap = None
        self._pushed_frames = 0
        self._job = job                          # a fresh queue: nothing of an earlier recording is in it
        self._unclosed = [j for j in self._unclosed if not j.closed.is_set()] + [job]
        self._recording = True
        self._thread = threading.Thread(target=self._writer_loop, args=(job,), daemon=True,
                                        name="recorder-writer")
        self._thread.start()

    def push(self, block: np.ndarray):
        """Non-blocking; safe to call from the realtime audio callback every tick,
        recording or not (it is a no-op when not recording)."""
        job = self._job
        if not self._recording or job is None:
            return
        tap = self._tap
        if tap is not None:                              # a few microseconds: one mean over a small block
            mono = block.mean(axis=1) if block.ndim == 2 else block
            n, size = len(mono), len(tap)
            i = self._pushed_frames % size
            first = min(n, size - i)
            tap[i:i + first] = mono[:first]
            if first < n:
                tap[:n - first] = mono[first:]
        self._pushed_frames += block.shape[0]
        try:
            job.queue.put_nowait(block.copy())
        except queue.Full:
            self._dropped_blocks += 1

    def enable_tap(self):
        """Start keeping the last TAP_SECONDS of the master signal (mono) for window()."""
        self._tap = np.zeros(int(self._samplerate * TAP_SECONDS), dtype=np.float32)

    def window(self, t_sec: float, dur_sec: float = 0.04) -> np.ndarray | None:
        """The mono samples ending at recording time `t_sec`, or None when that time is not (or no
        longer) in the ring. Read by the video thread; the audio thread only ever writes."""
        tap = self._tap
        if tap is None:
            return None
        end = int(t_sec * self._samplerate)
        n = int(dur_sec * self._samplerate)
        size = len(tap)
        if n <= 0 or end > self._pushed_frames or end - n < self._pushed_frames - size or end - n < 0:
            return None
        return tap[np.arange(end - n, end) % size].copy()

    def _writer_loop(self, job: _Job):
        """Drains `job`'s queue into its file until stop() asks it to finish, then writes what is
        left and closes the file itself - the file is only ever touched by this thread."""
        try:
            while True:
                try:
                    block = job.queue.get(timeout=0.1)
                except queue.Empty:
                    if job.stopping.is_set():
                        break
                    continue
                if block is None:
                    # a block the audio thread pushed while stop() ran can sit behind the stop mark:
                    # write it too, rather than lose the last few milliseconds
                    while True:
                        try:
                            block = job.queue.get_nowait()
                        except queue.Empty:
                            break
                        if block is not None:
                            self._write_block(job, block)
                    break
                self._write_block(job, block)
        finally:
            try:
                job.file.close()
            except Exception as exc:  # noqa: BLE001
                if self._job is job:
                    self._write_error = str(exc)
            job.closed.set()

    def _write_block(self, job: _Job, block: np.ndarray):
        try:
            job.write(block)
            if self._job is job:
                self._frames_written += block.shape[0]
        except Exception as exc:  # noqa: BLE001 - surfaced via write_error, never raised
            if self._job is job:
                self._write_error = str(exc)

    def stop(self) -> Path | None:
        if not self._recording:
            return None
        self._recording = False
        self._tap = None
        job = self._job
        if job is None:
            return None
        job.stopping.set()
        try:
            job.queue.put_nowait(None)               # never block the GUI thread on a full queue
        except queue.Full:
            pass                                     # the writer sees `stopping` once the queue is drained
        if not job.closed.wait(STOP_WAIT_SEC):
            # a very slow disk: the writer keeps going and closes the file when it is done
            logger.warning("recording to %s is still being written after %.0f s", job.path, STOP_WAIT_SEC)
        return job.path

    def wait_closed(self, path: Path | str | None = None, timeout: float | None = None) -> bool:
        """Wait until the file of the recording at `path` (or of every recording, with no path) has
        been fully written and closed. True when it is; False when `timeout` seconds ran out first.
        timeout=0 only looks. A stopped recording on a slow disk is still being written after stop()
        returns: read the file (mix video, the "saved" note) or quit the app only once this is True."""
        want = None if path is None else Path(path)
        jobs = [j for j in tuple(self._unclosed) if want is None or j.path == want]
        if timeout is None:
            for job in jobs:
                job.closed.wait()
            return True
        deadline = time.monotonic() + timeout
        for job in jobs:
            if not job.closed.wait(max(0.0, deadline - time.monotonic())):
                return False
        return True
