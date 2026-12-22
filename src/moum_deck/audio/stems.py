"""Per-deck, per-track recordings made alongside ● Rec, to be laid out in a DAW (Ableton Live etc.).

What each file holds is what that deck contributed to the master: its sound after GAIN / EQ / FILTER / FX,
the channel fader, the crossfader and the master level - so the files laid at their positions add up
to the master recording (apart from the master limiter, which acts on the sum). A new file starts
whenever a different track is loaded on the deck, and again after the deck has been silent for
SILENCE_CLOSE_SEC; the position of each file in the recording is in its name and in positions.json.
The partner PC's decks are not included. Headphone cue is never recorded.

In "dry" mode the files hold the sound before GAIN / EQ / FILTER / FX and the faders (tempo, key lock and
loops are in it, and the track's own loudness match), so the mix can be done again in the DAW; the movements of
the controls are then what automation.csv is for. A dry file whose deck never reached the master (the fader
stayed down: a track only pre-listened) is not kept. automation.csv is written in both modes.

Like the master recorder, nothing here touches the disk on the audio thread: push() only does a
non-blocking queue put, and a writer thread does all the file work (StemWriter, which is plain
synchronous code so it can be tested without threads).
"""
from __future__ import annotations

import csv
import json
import logging
import queue
import re
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np
import soundfile as sf

QUEUE_MAXSIZE = 600
SILENCE_CLOSE_SEC = 30.0        # a deck silent for this long ends its file; the next sound starts a new one
COUNTED_SEC = 30.0              # a track counts as played (as in the mix video's setlist) after this much sound
MIN_FREE_BYTES = 500 * 1024 * 1024      # below this the stem files stop (the master recording goes on)
WARN_FREE_BYTES = 4 * 1024 ** 3         # below this, starting with stems on shows a warning
DISK_CHECK_SEC = 10.0
SUBTYPE = "FLOAT"      # 32-bit float: a deck alone may go past 1.0 (GAIN / EQ up) and must not be cut
STOP_WAIT_SEC = 5.0

logger = logging.getLogger(__name__)

_BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def clean_name(text: str, limit: int = 60) -> str:
    text = _BAD.sub("", text or "").strip(" .")
    text = re.sub(r"\s+", " ", text)
    return text[:limit].rstrip(" .") or "track"


def clock_text(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 3600:d}-{sec % 3600 // 60:02d}-{sec % 60:02d}"


def free_bytes(folder: Path) -> int | None:
    try:
        return shutil.disk_usage(folder).free
    except OSError:
        return None


@dataclass
class _Segment:
    deck_id: str
    stamp: object
    file: sf.SoundFile
    path: Path
    start_frame: int
    letter: str
    title: str
    artist: str
    frames: int = 0
    sound_frames: int = 0
    air_frames: int = 0             # frames that reached the master (a dry file also holds the rest)
    quiet_frames: int = 0           # the silent run at the end


AUTOMATION_FILE = "automation.csv"
AUTOMATION_UNITS = {
    "volume": "channel fader 0..1", "gain": "GAIN knob, linear factor (1 = unity)",
    "eq_high/eq_mid/eq_low": "-1..+1, 0 flat; -1 = -26 dB, +1 = +6 dB", "filter": "-1..+1, 0 off; below 0 low-pass, above 0 high-pass",
    "tempo": "tempo fader as a fraction of the pitch range, -1..+1", "playing": "0 / 1",
    "xfader_side": "THRU, A or B: which side of the crossfader the channel is on",
    "xfader_pair": "which crossfader the channel follows", "crossfader position": "-1 (A side) .. +1 (B side)",
    "master gain": "linear factor", "master crossfader_curve": "SMOOTH, LINEAR or SHARP",
}
AUTOMATION_MIN_STEP = 0.0005
AUTOMATION_EVERY_SEC = 0.05


class AutomationLog:
    """automation.csv: time_sec,target,parameter,value - a row whenever a mixer control moves (the first row of
    each control is its starting value). `controls() -> {(target, parameter): value}` is read every
    AUTOMATION_EVERY_SEC by the writer thread; `time_sec` is a position in the master recording."""

    def __init__(self, path: Path, controls: Callable[[], dict]):
        self.path = Path(path)
        self.controls = controls
        self._file = open(self.path, "w", newline="", encoding="utf-8")
        self._csv = csv.writer(self._file)
        self._csv.writerow(["time_sec", "target", "parameter", "value"])
        self._last: dict = {}

    def sample(self, time_sec: float):
        for key, value in self.controls().items():
            old = self._last.get(key)
            if isinstance(value, float):
                if old is not None and abs(value - old) < AUTOMATION_MIN_STEP:
                    continue
            elif old == value:
                continue
            self._last[key] = value
            self._csv.writerow([f"{time_sec:.3f}", key[0], key[1], f"{value:.5f}" if isinstance(value, float) else value])
        self._file.flush()

    def close(self):
        try:
            self._file.close()
        except OSError:
            pass


class StemWriter:
    """Turns the per-block messages into files. `describe(deck_id) -> (letter, title, artist)` names a file
    when it opens; `now_free` is the free-space check (replaceable in tests)."""

    def __init__(self, folder: Path, samplerate: int, describe: Callable[[str], tuple[str, str, str]],
                 free: Callable[[Path], int | None] = free_bytes, dry: bool = False):
        self.dry = dry
        self.folder = Path(folder)
        self.samplerate = samplerate
        self.describe = describe
        self._free = free
        self.folder.mkdir(parents=True, exist_ok=True)
        self.segments: dict[str, _Segment] = {}
        self.entries: list[dict] = []           # one per file, in the order they started
        self.error: str | None = None
        self.stopped_for_space = False
        self._count = 0
        self._last_disk_check = 0.0

    # -- one audio block: `blocks` maps deck id -> (track stamp, samples or None for silence) --
    def handle(self, clock_frames: int, num_frames: int, blocks: dict[str, tuple]):
        if self.stopped_for_space or self.error:
            return
        try:
            for deck_id, (stamp, samples, on_air) in blocks.items():
                self._deck(deck_id, stamp, samples, on_air, clock_frames, num_frames)
            if clock_frames / self.samplerate - self._last_disk_check >= DISK_CHECK_SEC and self.segments:
                self._last_disk_check = clock_frames / self.samplerate
                self._check_space()
        except Exception as exc:  # noqa: BLE001 - the stems must never disturb the master recording
            logger.exception("stem recording failed")
            self.error = str(exc)
            self.finish()

    def _deck(self, deck_id, stamp, samples, on_air, clock, n):
        seg = self.segments.get(deck_id)
        if seg is not None and (stamp is None or seg.stamp != stamp):
            self._close(seg)
            seg = None
        if stamp is None:
            return
        if seg is None:
            if samples is None:
                return
            seg = self._open(deck_id, stamp, clock)
        if samples is None:
            seg.file.write(np.zeros((n, 2), dtype=np.float32))
            seg.quiet_frames += n
            seg.frames += n
            if seg.quiet_frames >= SILENCE_CLOSE_SEC * self.samplerate:
                self._close(seg)
            return
        seg.file.write(np.nan_to_num(samples))
        seg.quiet_frames = 0
        seg.frames += n
        seg.sound_frames += n
        if on_air:
            seg.air_frames += n

    def _open(self, deck_id, stamp, clock) -> _Segment:
        letter, title, artist = self.describe(deck_id)
        self._count += 1
        start = clock / self.samplerate
        name = f"{self._count:02d}_{clock_text(start)}_{clean_name(letter, 4)}_{clean_name(title)}" \
               f"{'_dry' if self.dry else ''}.wav"
        path = self.folder / name
        file = sf.SoundFile(str(path), mode="w", samplerate=self.samplerate, channels=2, subtype=SUBTYPE)
        seg = _Segment(deck_id, stamp, file, path, clock, letter, title, artist)
        self.segments[deck_id] = seg
        self.entries.append(self._entry(seg, open_=True))
        self._write_positions()
        return seg

    def _entry(self, seg: _Segment, open_: bool = False) -> dict:
        sound = (seg.air_frames if self.dry else seg.sound_frames) / self.samplerate
        return {"file": seg.path.name, "deck": seg.letter, "title": seg.title, "artist": seg.artist,
                "start_sec": round(seg.start_frame / self.samplerate, 3),
                "duration_sec": round(seg.frames / self.samplerate, 3),
                "sound_sec": round(sound, 3), "kind": "dry" if self.dry else "mix", "in_setlist": sound >= COUNTED_SEC, "open": open_}

    def _close(self, seg: _Segment):
        self.segments.pop(seg.deck_id, None)
        try:
            seg.file.close()
        except Exception as exc:  # noqa: BLE001
            self.error = str(exc)
        if self.dry and seg.air_frames == 0:        # never reached the master: only listened to in the headphones
            try:
                seg.path.unlink()
            except OSError:
                pass
            self.entries = [e for e in self.entries if e["file"] != seg.path.name]
            self._write_positions()
            return
        for i, entry in enumerate(self.entries):
            if entry["file"] == seg.path.name:
                self.entries[i] = self._entry(seg)
        self._write_positions()

    def _check_space(self):
        free = self._free(self.folder)
        if free is not None and free < MIN_FREE_BYTES:
            self.stopped_for_space = True
            self.finish()

    def finish(self):
        for seg in tuple(self.segments.values()):
            self._close(seg)
        self._write_positions()

    def _write_positions(self):
        data = {"samplerate": self.samplerate, "kind": "dry" if self.dry else "mix", "tracks": self.entries,
                "automation": {"file": AUTOMATION_FILE, "columns": "time_sec,target,parameter,value",
                               "units": AUTOMATION_UNITS},
                "note": "start_sec is the position in the master recording; a file laid at start_sec on its "
                        "own track in a DAW plays as it did in the mix."}
        tmp = self.folder / "positions.json.tmp"
        try:
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.folder / "positions.json")
        except OSError as exc:
            logger.warning("positions.json not written: %s", exc)


class StemRecorder:
    """The audio thread's side: push() once per mixer block, never blocks."""

    def __init__(self, folder: Path, samplerate: int, describe: Callable[[str], tuple[str, str, str]],
                 dry: bool = False, controls: Callable[[], dict] | None = None):
        self.writer = StemWriter(folder, samplerate, describe, dry=dry)
        self.automation = AutomationLog(self.writer.folder / AUTOMATION_FILE, controls) if controls else None
        self._samplerate = samplerate
        self._next_sample = 0.0
        self.queue: "queue.Queue[tuple | None]" = queue.Queue(maxsize=QUEUE_MAXSIZE)
        self.dropped_blocks = 0
        self._clock = 0
        self._stop = threading.Event()
        self.closed = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="stem-writer")
        self._thread.start()

    @property
    def folder(self) -> Path:
        return self.writer.folder

    @property
    def problem(self) -> str | None:
        """Why the stem files stopped ("space" / an error text), or None while all is well."""
        if self.writer.stopped_for_space:
            return "space"
        return self.writer.error

    def push(self, num_frames: int, blocks: dict[str, tuple]):
        clock = self._clock
        self._clock += num_frames
        try:
            self.queue.put_nowait((clock, num_frames, blocks))
        except queue.Full:
            self.dropped_blocks += 1

    def _sample_controls(self):
        now = time.monotonic()
        if self.automation is None or now < self._next_sample:
            return
        self._next_sample = now + AUTOMATION_EVERY_SEC
        try:
            self.automation.sample(self._clock / self._samplerate)
        except Exception:  # noqa: BLE001 - the movements are a bonus: the sound files go on without them
            logger.exception("automation log failed")
            self.automation.close()
            self.automation = None

    def _loop(self):
        try:
            while True:
                self._sample_controls()
                try:
                    item = self.queue.get(timeout=0.02)
                except queue.Empty:
                    if self._stop.is_set():
                        break
                    continue
                if item is None:
                    break
                self.writer.handle(*item)
        finally:
            try:
                self._next_sample = 0.0
                self._sample_controls()                 # the last positions
                if self.automation is not None:
                    self.automation.close()
                self.writer.finish()
            finally:
                self.closed.set()

    def stop(self):
        self._stop.set()
        try:
            self.queue.put_nowait(None)
        except queue.Full:
            pass
        self.closed.wait(STOP_WAIT_SEC)

    def wait_closed(self, timeout: float | None = None) -> bool:
        return self.closed.wait(timeout)
