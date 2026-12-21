"""Partner PC audio (stage 2, P2): one PC sends its master signal over UDP, the other mixes it in.

Qt-free and socket-light so the hard parts (jitter, loss, clock drift, rate conversion) can be
tested with simulated time:

- `pack_audio` / `unpack_audio`: the packet format - 16-bit stereo PCM in packets of at most
  256 frames (so a packet fits one Ethernet frame and is never fragmented), each signed with an
  HMAC under the session's audio key. A forged, altered or malformed packet is refused.
- `JitterBuffer`: where the receiver puts what arrived and the audio callback takes what it plays.
  It puts packets back in order, hides a lost packet with a short fade, keeps a cushion (40 ms,
  up to 120 ms after trouble) and - because the two PCs' sound cards do not run at exactly the
  same speed - nudges the playback rate by a few hundred parts per million (a PI controller on
  the cushion) with cubic interpolation. The same interpolation converts between sample rates.
- `AudioSender` / `AudioReceiver`: the threads that move packets. The sender's `push()` is called
  from the realtime audio callback and never waits.
- `PartnerAudio`: what the app holds - mode (off / send / receive), the sender, the receiver and
  the jitter buffers the mixer reads.

Channels: a packet's flags byte says which channel it belongs to. Channel 0 is the sender's master
(what every version sends); channels 1-4 are the sender's decks 1-4, one stream each, taken after
the deck's own GAIN / EQ / FILTER and before its channel fader - so the receiver mixes each of them
like one of its own decks. A sender only splits into decks when the receiver said it understands
that (`"decks": true` in its `audio_listen` message); otherwise it sends the master, as before.
Each channel has its own jitter buffer, so each is ordered, loss-hidden and drift-corrected alone.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import queue
import secrets
import socket
import struct
import threading
import time
from collections import deque

import numpy as np

from .protocol import ProtocolError

logger = logging.getLogger(__name__)

MAGIC = b"MA"
AUDIO_VERSION = 1
MAX_PACKET_FRAMES = 256
TAG_BYTES = 16
_HEADER = struct.Struct("<2sBBIIIH")           # magic, version, flags, stream, seq, samplerate, frames
HEADER_BYTES = _HEADER.size
MAX_PACKET_BYTES = HEADER_BYTES + MAX_PACKET_FRAMES * 4 + TAG_BYTES

DEFAULT_TARGET_MS = 40.0
MAX_TARGET_MS = 120.0
# The cushion is the integral of (what arrives - what is played), and the rate nudge is a PI controller on
# it: a second-order loop. These two are chosen for a ~40 s period and a damping ratio near 0.8, so the
# cushion settles instead of swinging (the first version, with a much smaller KP, rang for minutes).
KP = 0.010                                     # playback-rate nudge per unit of (smoothed) cushion error
KI = 0.0009                                    # ... and per unit-second of accumulated error
FILL_SMOOTH_SEC = 2.0                          # the cushion is measured through this low-pass (packets arrive in bursts)
MAX_ADJUST = 0.003                             # never bend the rate by more than 0.3 %
LOSS_WAIT_SEC = 0.03                           # how long a gap may stay open before the packet counts as lost
LOSS_PENDING = 6                               # ... or how many later packets may arrive while it is still missing
MAX_HIDDEN_PACKETS = 8                         # at most this much silence stands in for a run of lost packets
SAMPLE_RATES = (8000, 192000)                  # accepted sender rates
MASTER_CHANNEL = 0                             # the sender's master; 1..MAX_DECK_CHANNEL are its decks
MAX_DECK_CHANNEL = 4
DECK_HOLD_SEC = 0.5                            # a deck that went quiet keeps streaming this long (its tail)
STREAM_IDLE_SEC = 2.0                          # a channel with no packet for this long is not "live"


# ---- packets ---------------------------------------------------------------------------------
def to_int16(block: np.ndarray) -> np.ndarray:
    return (np.clip(np.nan_to_num(block), -1.0, 1.0) * 32767.0).astype("<i2")


def pack_audio(key: bytes, stream: int, seq: int, samplerate: int, block: np.ndarray, channel: int = 0) -> bytes:
    """One packet from up to MAX_PACKET_FRAMES frames of float32 stereo (`channel`: see the module notes)."""
    if not 0 <= channel <= MAX_DECK_CHANNEL:
        raise ValueError("channel 0..%d" % MAX_DECK_CHANNEL)
    if block.ndim != 2 or block.shape[1] != 2 or not 0 < block.shape[0] <= MAX_PACKET_FRAMES:
        raise ValueError("a packet carries 1..%d stereo frames" % MAX_PACKET_FRAMES)
    body = _HEADER.pack(MAGIC, AUDIO_VERSION, channel, stream & 0xFFFFFFFF, seq & 0xFFFFFFFF, samplerate,
                        block.shape[0]) + to_int16(block).tobytes()
    return body + hmac.new(key, body, hashlib.sha256).digest()[:TAG_BYTES]


def unpack_audio(key: bytes, data: bytes) -> tuple[int, int, int, np.ndarray]:
    """(stream, seq, samplerate, float32 stereo block) or ProtocolError for anything not right."""
    return unpack_audio_channel(key, data)[1:]


def unpack_audio_channel(key: bytes, data: bytes) -> tuple[int, int, int, int, np.ndarray]:
    """(channel, stream, seq, samplerate, float32 stereo block) or ProtocolError for anything not right."""
    if not HEADER_BYTES + TAG_BYTES + 4 <= len(data) <= MAX_PACKET_BYTES:
        raise ProtocolError("bad audio packet size")
    body, tag = data[:-TAG_BYTES], data[-TAG_BYTES:]
    if not hmac.compare_digest(hmac.new(key, body, hashlib.sha256).digest()[:TAG_BYTES], tag):
        raise ProtocolError("bad audio signature")
    magic, version, channel, stream, seq, rate, frames = _HEADER.unpack_from(body)
    if magic != MAGIC or version != AUDIO_VERSION or not SAMPLE_RATES[0] <= rate <= SAMPLE_RATES[1] \
            or channel > MAX_DECK_CHANNEL:
        raise ProtocolError("bad audio header")
    if not 0 < frames <= MAX_PACKET_FRAMES or len(body) != HEADER_BYTES + frames * 4:
        raise ProtocolError("bad audio length")
    pcm = np.frombuffer(body, dtype="<i2", offset=HEADER_BYTES).reshape(frames, 2)
    return channel, stream, seq, rate, pcm.astype(np.float32) / 32767.0


# ---- the jitter buffer -----------------------------------------------------------------------
def _cubic(buf: np.ndarray, idx: np.ndarray) -> np.ndarray:
    """Catmull-Rom interpolation of an (m, 2) buffer at fractional indices (each needs idx-1 .. idx+2)."""
    i = np.floor(idx).astype(np.int64)
    f = (idx - i)[:, None].astype(np.float32)
    p0, p1, p2, p3 = buf[i - 1], buf[i], buf[i + 1], buf[i + 2]
    return p1 + 0.5 * f * (p2 - p0 + f * (2.0 * p0 - 5.0 * p1 + 4.0 * p2 - p3 + f * (3.0 * (p1 - p2) + p3 - p0)))


class JitterBuffer:
    """Thread-safe: `write_packet` from the receive thread, `read` from the audio callback."""

    HISTORY = 2                                 # frames kept behind the read position (interpolation needs them)

    def __init__(self, local_rate: int, target_ms: float = DEFAULT_TARGET_MS):
        self.local_rate = int(local_rate)
        self.base_target_ms = float(target_ms)
        self._lock = threading.Lock()
        self.reset()

    def reset(self):
        with self._lock:
            self._buf = np.zeros((self.HISTORY, 2), dtype=np.float32)
            self._pos = float(self.HISTORY)
            self._primed = False
            self._rate = 0
            self._stream = None
            self._next_seq: int | None = None
            self._pending: dict[int, np.ndarray] = {}
            self._gap_since: float | None = None
            self._last_block: np.ndarray | None = None
            self._fade_in_next = False
            self._integral = 0.0
            self._adjust = 0.0
            self._fill_ema: float | None = None
            self._target_ms = self.base_target_ms
            self._quiet_reads = 0
            self.last_rx = 0.0                      # when the latest packet arrived (monotonic; 0: none yet)
            self.stats = {"received": 0, "lost": 0, "late": 0, "duplicate": 0, "underruns": 0, "overruns": 0,
                          "streams": 0}

    # ---- the receive thread ---------------------------------------------------------------
    def write_packet(self, stream: int, seq: int, rate: int, block: np.ndarray, now: float | None = None):
        now = time.monotonic() if now is None else now
        with self._lock:
            if stream != self._stream or rate != self._rate:        # a new stream (or another rate): start over
                self._buf = np.zeros((self.HISTORY, 2), dtype=np.float32)
                self._pos = float(self.HISTORY)
                self._primed = False
                self._rate, self._stream = rate, stream
                self._next_seq, self._pending, self._gap_since, self._last_block = seq, {}, None, None
                self._fade_in_next = False
                self._integral = self._adjust = 0.0
                self._fill_ema = None
                self.stats["streams"] += 1
            self.stats["received"] += 1
            self.last_rx = now
            if self._next_seq is None:
                self._next_seq = seq
            gap = (seq - self._next_seq) & 0xFFFFFFFF
            if gap >= 0x80000000:                                   # behind what was already played / given up on
                self.stats["late"] += 1
                return
            if seq in self._pending:
                self.stats["duplicate"] += 1
                return
            self._pending[seq] = block
            self._drain(now)

    def _drain(self, now: float):
        while True:
            block = self._pending.pop(self._next_seq, None)
            if block is not None:
                self._append(block)
                self._next_seq = (self._next_seq + 1) & 0xFFFFFFFF
                self._gap_since = None
                continue
            if not self._pending:
                return
            if self._gap_since is None:
                self._gap_since = now
            if len(self._pending) >= LOSS_PENDING or now - self._gap_since >= LOSS_WAIT_SEC:
                # give up on the whole run of missing packets up to the first one that did arrive, in one
                # step: after a long dropout (Wi-Fi gone for seconds) that run is thousands of packets, and
                # hiding them one by one copied the buffer once per packet while holding the lock the audio
                # callback waits on - the master stalled. A short run keeps its length of silence; a long
                # one is capped (the reader skips ahead anyway when far too much is queued).
                missing = min((s - self._next_seq) & 0xFFFFFFFF for s in self._pending)
                self.stats["lost"] += missing
                self._hide_loss(min(missing, MAX_HIDDEN_PACKETS))
                self._next_seq = (self._next_seq + missing) & 0xFFFFFFFF
                self._gap_since = None
                continue
            return

    FADE_FRAMES = 64                            # ~1.5 ms: long enough not to click, short enough to be a blink

    def _hide_loss(self, packets: int = 1):
        """`packets` packets are gone for good: fade the audio queued so far out, leave their place
        silent, and let the next real packet fade in. A dip of a few milliseconds, never a click."""
        n = (len(self._last_block) if self._last_block is not None else MAX_PACKET_FRAMES) * max(1, packets)
        start = max(len(self._buf) - self.FADE_FRAMES, int(self._pos) + 3)   # only what has not been played yet
        if start < len(self._buf):
            ramp = np.linspace(1.0, 0.0, len(self._buf) - start, dtype=np.float32)[:, None]
            self._buf[start:] *= ramp
        self._buf = np.concatenate([self._buf, np.zeros((n, 2), dtype=np.float32)], axis=0)
        self._fade_in_next = True

    def _append(self, block: np.ndarray):
        self._last_block = block
        if self._fade_in_next:
            block = block.copy()
            k = min(self.FADE_FRAMES, len(block))
            block[:k] *= np.linspace(0.0, 1.0, k, dtype=np.float32)[:, None]
            self._fade_in_next = False
        self._buf = np.concatenate([self._buf, block], axis=0)

    # ---- the audio callback ---------------------------------------------------------------
    @property
    def ratio(self) -> float:
        return (self._rate / self.local_rate if self._rate else 1.0) * (1.0 + self._adjust)

    def is_live(self, now: float | None = None, idle: float = STREAM_IDLE_SEC) -> bool:
        """Packets are arriving (one came within `idle` seconds)."""
        now = time.monotonic() if now is None else now
        return self._rate != 0 and now - self.last_rx <= idle

    def fill_frames(self) -> float:
        with self._lock:
            return len(self._buf) - self._pos

    def read(self, n: int) -> np.ndarray:
        """`n` frames at the local rate. Silence until the cushion is built, and again after an underrun."""
        out = np.zeros((n, 2), dtype=np.float32)
        with self._lock:
            if not self._rate:
                return out
            target = self._target_ms / 1000.0 * self._rate
            fill = len(self._buf) - self._pos
            if not self._primed:
                if fill < target:
                    return out
                self._primed = True
            ratio = self.ratio
            if fill > 2.0 * target + n * ratio:                       # far too much piled up (a stall): skip ahead
                self._pos = len(self._buf) - target - n * ratio
                self.stats["overruns"] += 1
                fill = len(self._buf) - self._pos
            last = self._pos + (n - 1) * ratio
            usable = n
            if int(last) + 2 >= len(self._buf):                       # not enough: play what there is, then wait
                usable = max(0, int((len(self._buf) - 3 - self._pos) / ratio) + 1)
                self._primed = False
                self.stats["underruns"] += 1
                self._target_ms = min(MAX_TARGET_MS, self._target_ms * 1.5)
                self._quiet_reads = 0
            if usable:
                idx = self._pos + np.arange(usable, dtype=np.float64) * ratio
                out[:usable] = _cubic(self._buf, idx)
                if usable < n:                                       # the cut-off must not click
                    fade = min(64, usable)
                    out[usable - fade:usable] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)[:, None]
                self._pos += usable * ratio
            drop = int(self._pos) - self.HISTORY
            if drop > 0:
                self._buf = self._buf[drop:]
                self._pos -= drop
            if self._primed:
                self._steer(n, fill, target)
                self._quiet_reads += 1
                if self._target_ms > self.base_target_ms and self._quiet_reads * n / self.local_rate > 30.0:
                    self._target_ms = max(self.base_target_ms, self._target_ms * 0.9)   # calm for 30 s: relax
                    self._quiet_reads = 0
        return out

    def _steer(self, n: int, fill: float, target: float):
        """Keep the cushion at its target by bending the playback rate a hair (the clocks differ)."""
        dt = n / self.local_rate
        alpha = min(1.0, dt / FILL_SMOOTH_SEC)
        self._fill_ema = fill if self._fill_ema is None else self._fill_ema + alpha * (fill - self._fill_ema)
        err = (self._fill_ema - target) / target
        self._integral = max(-1.0, min(1.0, self._integral + err * dt))
        self._adjust = max(-MAX_ADJUST, min(MAX_ADJUST, KP * err + KI * self._integral))

    def snapshot(self) -> dict:
        with self._lock:
            rate = self._rate or self.local_rate
            return dict(self.stats, fill_ms=(len(self._buf) - self._pos) / rate * 1000.0,
                        target_ms=self._target_ms, drift_ppm=self._adjust * 1e6, active=bool(self._rate),
                        primed=self._primed)


# ---- threads -----------------------------------------------------------------------------------
class AudioSender:
    def __init__(self, dest: tuple[str, int], key: bytes, samplerate: int):
        self._dest = dest
        self._key = key
        self._rate = int(samplerate)
        self._stream = secrets.randbits(32)
        self._seqs: dict[int, int] = {}
        self._queue: "queue.Queue[tuple[int, np.ndarray] | None]" = queue.Queue(maxsize=64)
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sent = 0
        self.dropped = 0
        self._thread = threading.Thread(target=self._run, daemon=True, name="partner-audio-send")
        self._thread.start()

    def push(self, block: np.ndarray, channel: int = MASTER_CHANNEL):
        """Called from the audio callback every block: copies and returns at once (full queue: dropped)."""
        try:
            self._queue.put_nowait((channel, np.array(block, dtype=np.float32, copy=True)))
        except queue.Full:
            self.dropped += 1

    def _run(self):
        while True:
            item = self._queue.get()
            if item is None:
                return
            channel, block = item
            for start in range(0, len(block), MAX_PACKET_FRAMES):
                chunk = block[start:start + MAX_PACKET_FRAMES]
                seq = self._seqs.get(channel, 0)
                try:
                    self._sock.sendto(pack_audio(self._key, self._stream, seq, self._rate, chunk, channel), self._dest)
                    self.sent += 1
                except OSError:
                    self.dropped += 1
                self._seqs[channel] = (seq + 1) & 0xFFFFFFFF

    def stop(self):
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        self._thread.join(timeout=2)
        self._sock.close()


class AudioReceiver:
    """`jitter`: a JitterBuffer (only the master channel is taken) or a function channel -> JitterBuffer."""

    def __init__(self, jitter, key: bytes, from_ip: str | None = None):
        self._jitter_for = jitter if callable(jitter) else (lambda ch, j=jitter: j if ch == MASTER_CHANNEL else None)
        self._key = key
        self._from_ip = from_ip
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.bind(("0.0.0.0", 0))
        self._sock.settimeout(0.3)
        self.port = self._sock.getsockname()[1]
        self.rejected = 0
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="partner-audio-recv")
        self._thread.start()

    def _run(self):
        while not self._stopped.is_set():
            try:
                data, addr = self._sock.recvfrom(MAX_PACKET_BYTES + 16)
            except socket.timeout:
                continue
            except OSError:
                break
            if self._from_ip is not None and addr[0] != self._from_ip:
                self.rejected += 1
                continue
            try:
                channel, stream, seq, rate, block = unpack_audio_channel(self._key, data)
            except ProtocolError:
                self.rejected += 1
                continue
            jitter = self._jitter_for(channel)
            if jitter is None:
                self.rejected += 1
                continue
            jitter.write_packet(stream, seq, rate, block)

    def stop(self):
        self._stopped.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=2)


# ---- what the app holds -------------------------------------------------------------------------
class PartnerAudio:
    """The mode and the moving parts. `push` and `read`/`active` are what the engine and the mixer use."""

    def __init__(self, samplerate: int):
        self.samplerate = int(samplerate)
        self.mode = "off"                       # "off" | "send" | "receive"
        self.jitter = JitterBuffer(samplerate)  # channel 0: the partner's master
        self.jitters: dict[int, JitterBuffer] = {MASTER_CHANNEL: self.jitter}   # copy-on-write: read by the mixer thread
        self.deck_mode = False                  # the receiver wants our decks one by one (it said so)
        self.want_channels: set[int] | None = None   # ... and only these (it shows two of them); None: all
        self._hold: dict[int, float] = {}       # deck channel -> when it last made sound (sender side)
        self.sender: AudioSender | None = None
        self.receiver: AudioReceiver | None = None
        self.silence_speakers = False           # while sending: this PC's own speakers stay quiet
        self._lock = threading.Lock()
        self._lock_jitters = threading.Lock()

    # engine side (realtime thread): both are cheap and never wait
    def push(self, block: np.ndarray):
        sender = self.sender
        if sender is not None:
            sender.push(block)

    def push_decks(self, blocks: dict[int, np.ndarray], live: dict[int, bool], now: float | None = None):
        """Sender side, per block: `blocks` = {deck channel 1..4: its block}, `live`: whether the deck makes
        sound. A quiet deck stops streaming after DECK_HOLD_SEC (its tail), so idle decks cost no bandwidth."""
        sender = self.sender
        if sender is None:
            return
        now = time.monotonic() if now is None else now
        for channel, block in blocks.items():
            if self.want_channels is not None and channel not in self.want_channels:
                continue
            if live.get(channel):
                self._hold[channel] = now
            elif now - self._hold.get(channel, -1e9) > DECK_HOLD_SEC:
                continue
            sender.push(block, channel)

    @property
    def active(self) -> bool:                   # the mixer adds the partner's audio only in receive mode
        return self.receiver is not None

    def read(self, n: int) -> np.ndarray:
        return self.jitter.read(n)

    def jitter_for(self, channel: int) -> JitterBuffer | None:
        """The buffer of one channel, made on first use (the receive thread asks)."""
        if not 0 <= channel <= MAX_DECK_CHANNEL:
            return None
        jb = self.jitters.get(channel)
        if jb is None:
            with self._lock_jitters:
                jb = self.jitters.get(channel)
                if jb is None:
                    jb = JitterBuffer(self.samplerate)
                    self.jitters = {**self.jitters, channel: jb}
        return jb

    def channels(self) -> list[int]:
        """Channels that have received something since receiving started, in order."""
        return sorted(ch for ch, jb in self.jitters.items() if jb._rate)

    @property
    def mute_main(self) -> bool:
        return self.silence_speakers and self.sender is not None

    # control side
    def start_receiving(self, key: bytes, from_ip: str | None) -> int:
        with self._lock:
            self.stop_receiving()
            self.jitter.reset()
            self.receiver = AudioReceiver(self.jitter_for, key, from_ip)
            return self.receiver.port

    def stop_receiving(self):
        receiver, self.receiver = self.receiver, None
        if receiver is not None:
            receiver.stop()
        self.jitter.reset()
        self.jitters = {MASTER_CHANNEL: self.jitter}

    def start_sending(self, dest: tuple[str, int], key: bytes):
        with self._lock:
            self.stop_sending()
            self.sender = AudioSender(dest, key, self.samplerate)

    def stop_sending(self):
        self._hold.clear()
        sender, self.sender = self.sender, None
        if sender is not None:
            sender.stop()

    def stop_all(self):
        self.stop_sending()
        self.stop_receiving()

    def snapshot(self) -> dict:
        info = self.jitter.snapshot() if self.receiver is not None else {}
        if self.receiver is not None:                  # the numbers of every channel together (the worst drift is shown)
            snaps = [jb.snapshot() for jb in self.jitters.values() if jb._rate]
            if snaps:
                info = dict(info)
                for key in ("received", "lost", "late", "duplicate", "underruns", "overruns", "streams"):
                    info[key] = sum(s[key] for s in snaps)
                info["fill_ms"] = min(s["fill_ms"] for s in snaps)
                info["drift_ppm"] = max((s["drift_ppm"] for s in snaps), key=abs)
                info["active"] = True
        sender, receiver = self.sender, self.receiver
        return {"mode": self.mode, "sending": sender is not None,
                "sent": sender.sent if sender else 0, "send_dropped": sender.dropped if sender else 0,
                "rejected": receiver.rejected if receiver else 0, **info}
