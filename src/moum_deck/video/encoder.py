"""ffmpeg-backed MP4 writer for the mix video.

The picture goes to ffmpeg as raw frames at FEED_FPS; ffmpeg repeats them up to the output rate,
so the Python side composes and pipes only that many frames a second. Frame N is pushed when the
recorder's audio clock passes N / FEED_FPS, which keeps picture and sound in step. After the last
frame the picture is muxed with the recorder's WAV into the final MP4 (AAC audio). Nothing here
touches the realtime audio thread; a failure only ends the video, never the audio recording."""
from __future__ import annotations

import logging
import queue
import subprocess
import sys
import threading
from pathlib import Path

from ..ffmpeg_setup import find_ffmpeg

logger = logging.getLogger(__name__)

FEED_FPS = 24                 # the jacket spins: one composed frame per output frame
OUTPUT_FPS = 24
QUEUE_FRAMES = 8
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def ffmpeg_path() -> str | None:
    return find_ffmpeg()


def video_command(ffmpeg: str, width: int, height: int, out: Path) -> list[str]:
    return [ffmpeg, "-y", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "bgra", "-s", f"{width}x{height}", "-framerate", str(FEED_FPS), "-i", "-",
            "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
            "-r", str(OUTPUT_FPS), str(out)]


def mux_command(ffmpeg: str, video: Path, audio: Path, out: Path) -> list[str]:
    # apad + shortest: the picture (audio length + the end card) decides the length; the end card is silent
    return [ffmpeg, "-y", "-loglevel", "error", "-i", str(video), "-i", str(audio),
            "-c:v", "copy", "-c:a", "aac", "-b:a", "256k", "-af", "apad", "-shortest",
            "-movflags", "+faststart", str(out)]


class VideoWriter:
    def __init__(self):
        self._proc: subprocess.Popen | None = None
        self._queue: "queue.Queue[bytes | None]" = queue.Queue(maxsize=QUEUE_FRAMES)
        self._thread: threading.Thread | None = None
        self._error: str | None = None
        self.frames = 0
        self.dropped = 0

    @property
    def error(self) -> str | None:
        return self._error

    @property
    def active(self) -> bool:
        return self._proc is not None and self._error is None

    def start(self, width: int, height: int, out: Path, ffmpeg: str | None = None):
        ffmpeg = ffmpeg or ffmpeg_path()
        if not ffmpeg:
            raise RuntimeError("ffmpeg was not found")
        self._proc = subprocess.Popen(video_command(ffmpeg, width, height, out), stdin=subprocess.PIPE,
                                      stderr=subprocess.PIPE, creationflags=_NO_WINDOW)
        logger.info("video writer started: %dx%d -> %s", width, height, out)
        self._thread = threading.Thread(target=self._loop, daemon=True, name="video-writer")
        self._thread.start()

    def push(self, frame: bytes, wait: bool = False) -> bool:
        """True when the frame was taken. Without `wait` this never blocks the UI: when ffmpeg
        falls behind it returns False and the caller offers the frame again on its next tick, so
        no frame goes missing and picture and sound stay in step."""
        if not self.active:
            return False
        try:
            if wait:
                self._queue.put(frame, timeout=30)
            else:
                self._queue.put_nowait(frame)
        except queue.Full:
            self.dropped += 1
            return False
        self.frames += 1
        return True

    def _loop(self):
        proc = self._proc
        while True:
            frame = self._queue.get()
            if frame is None:
                break
            try:
                proc.stdin.write(frame)
            except (OSError, ValueError) as exc:
                self._error = f"ffmpeg stopped: {exc}"
                logger.warning("video writer: %s", self._error)
                break

    def abort(self):
        """Stop at once (a start that went wrong): kill ffmpeg, end the writer thread. Never raises."""
        self._error = self._error or "the video was cancelled"
        proc = self._proc
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        if proc is not None:
            try:
                proc.kill()
            except OSError:
                pass
            for stream in (proc.stdin, proc.stderr):
                try:
                    stream.close()
                except (OSError, ValueError, AttributeError):
                    pass
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                logger.warning("video writer: ffmpeg did not end after kill")
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5)

    def finish(self) -> bool:
        """Close the picture file. True when ffmpeg ended cleanly."""
        if self._proc is None:
            return False
        if self._thread and self._thread.is_alive():
            try:
                self._queue.put(None, timeout=30)         # waits for the writer to make room
            except queue.Full:
                self._error = self._error or "ffmpeg is not accepting frames"
            self._thread.join(timeout=30)
        try:
            self._proc.stdin.close()
        except OSError:
            pass
        try:
            code = self._proc.wait(timeout=120)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._error = "ffmpeg took too long to finish the video"
            logger.warning("video writer: %s", self._error)
            return False
        stderr = self._proc.stderr.read().decode(errors="ignore").strip()[-300:]
        if code != 0 and self._error is None:
            self._error = stderr or f"ffmpeg exited with code {code}"
        ok = code == 0 and self._error is None
        if ok:
            logger.info("video writer finished: %d frames (%d dropped)", self.frames, self.dropped)
        else:
            logger.warning("video writer failed (ffmpeg exit code %s, %d frames): %s", code, self.frames, self._error)
        return ok


def mux(video: Path, audio: Path, out: Path, ffmpeg: str | None = None) -> str | None:
    """Combine picture and sound. Returns None on success, else a short error message."""
    ffmpeg = ffmpeg or ffmpeg_path()
    if not ffmpeg:
        return "ffmpeg was not found"
    try:
        subprocess.run(mux_command(ffmpeg, video, audio, out), capture_output=True, check=True,
                       timeout=30 * 60, creationflags=_NO_WINDOW)
    except subprocess.CalledProcessError as exc:
        msg = exc.stderr.decode(errors="ignore").strip()[-300:] or "ffmpeg failed"
        logger.warning("video mux failed (ffmpeg exit code %s): %s", exc.returncode, msg)
        return msg
    except (subprocess.TimeoutExpired, OSError) as exc:
        logger.warning("video mux failed: %s", exc)
        return str(exc)
    logger.info("video mux finished: %s", out)
    return None
