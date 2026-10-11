"""Auto audio-buffer mode: pick a starting block size per host API / device, then step
up (never down) when dropouts keep happening. Pure logic - no audio device is opened
here, so it is unit-testable; the GUI thread owns the timer that feeds it
(ui/main_window.py) and reopens the streams, never the audio callback."""
from __future__ import annotations

import time
from collections import deque

import sounddevice as sd

AUTO_STEPS = [128, 256, 512, 1024, 2048]
DEFAULT_START = 256

# start size per host API (substring match, lower case): MME needs large buffers,
# WASAPI shared / DirectSound / WDM-KS medium, ASIO and Core Audio small.
_HOSTAPI_START = (
    ("asio", 128),
    ("core audio", 128),
    ("alsa", 256),
    ("jack", 256),
    ("wasapi", 256),
    ("directsound", 256),
    ("wdm-ks", 256),
    ("mme", 512),
)

DROPOUT_WINDOW_S = 10.0
DROPOUT_THRESHOLD = 2
GRACE_S = 3.0          # after (re)opening streams: start-up glitches are not counted


def next_size(current: int) -> int | None:
    """The next larger Auto step, or None at the top."""
    return next((s for s in AUTO_STEPS if s > current), None)


def snap_up(frames: int) -> int:
    """Smallest Auto step >= frames (the top step when above all of them)."""
    return next((s for s in AUTO_STEPS if s >= frames), AUTO_STEPS[-1])


def choose_start_size(hostapi_name: str, low_latency: float | None = None,
                      high_latency: float | None = None, samplerate: int = 44100) -> int:
    """Starting block size from the host API and the device's reported latencies (seconds)."""
    api = (hostapi_name or "").lower()
    size = next((s for key, s in _HOSTAPI_START if key in api), DEFAULT_START)
    if low_latency and low_latency > 0:
        # a device whose own minimum latency is large wants a larger block (capped:
        # the adaptive step covers the rest)
        size = max(size, snap_up(min(int(low_latency * samplerate / 8), 1024)))
    return snap_up(size)


def device_key(name: str | None, hostapi_name: str = "") -> str:
    return f"{name or '(default)'}|{hostapi_name or ''}"


def device_start_size(device, samplerate: int) -> int:
    """choose_start_size() for a resolved sounddevice device (index/name/None)."""
    try:
        info = sd.query_devices(device, "output") if device is None else sd.query_devices(device)
        api = sd.query_hostapis()[info["hostapi"]]["name"]
        return choose_start_size(api, info.get("default_low_output_latency"),
                                 info.get("default_high_output_latency"), samplerate)
    except Exception:  # noqa: BLE001 - no backend / unknown device: the generic default
        return DEFAULT_START


class AutoBufferPolicy:
    """Counts dropouts over a sliding window and decides when to step the size up.
    Steps only ever go up, and each step needs a fresh set of dropouts after a grace
    period, so the size can neither oscillate nor cascade."""

    def __init__(self, start: int, clock=time.monotonic, window: float = DROPOUT_WINDOW_S,
                 threshold: int = DROPOUT_THRESHOLD, grace: float = GRACE_S):
        self.current = start
        self._clock = clock
        self.window = window
        self.threshold = threshold
        self.grace = grace
        self._events: deque[float] = deque()
        self._opened_at = clock()

    def reset(self, size: int | None = None):
        """Streams were (re)opened: start the grace period, forget old dropouts."""
        if size is not None:
            self.current = size
        self._events.clear()
        self._opened_at = self._clock()

    def record(self, count: int):
        """`count` new dropouts happened just now."""
        now = self._clock()
        if now - self._opened_at < self.grace:
            return
        self._events.extend([now] * min(max(count, 0), 100))

    def decide(self) -> int | None:
        """The new size if the streams should be reopened larger, else None. Accepting
        the step is implicit: the policy already moved to it and restarted its grace."""
        now = self._clock()
        while self._events and now - self._events[0] > self.window:
            self._events.popleft()
        if len(self._events) < self.threshold:
            return None
        bigger = next_size(self.current)
        if bigger is None:
            self._events.clear()
            return None
        self.reset(bigger)
        return bigger
