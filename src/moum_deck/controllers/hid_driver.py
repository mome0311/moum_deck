"""Generic HID controller driver: dispatches raw input reports through a user-calibrated
HidMapping (see hid_mapping.py) instead of a hardcoded per-device byte layout, so any
HID DJ controller can be used once it has been calibrated in Controller Setup.

Also owns loading the `hid` package itself (and the bundled hidapi.dll on Windows /
libhidapi.dylib on macOS).
"""
from __future__ import annotations

import ctypes
import functools
import logging
import operator
import os
import platform
import sys
import threading
import time
from pathlib import Path

from .actions import Action, ControllerEvent
from .hid_mapping import (
    KIND_ABSOLUTE, KIND_BUTTON, KIND_ENCODER, HidLearner, HidMapping, NoiseProfile,
    STEP_ACTIONS, encoder_delta, encoder_steps, jitter_threshold, normalize_absolute,
)
from .calibration import calibrated_value, shape_relative
from .led_state import DeckLedState
from .errorlog import RateLimitedLog
from .midi_mapping import parse_target

_parse_target = functools.lru_cache(maxsize=None)(parse_target)   # targets are few and immutable


def _register_bundled_hidapi_dll():
    """`pip install hid` installs the Python ctypes wrapper only, not the native
    hidapi shared library it loads at import time - on Windows that library
    (hidapi.dll) is usually not present system-wide, so `import hid` fails even
    though the package itself installed fine (confirmed on this project's own dev
    machine). We bundle the official prebuilt DLL (see vendor/hidapi/THIRD_PARTY_NOTICE.txt
    for source/license) and register its folder via os.add_dll_directory() - copying it
    next to python.exe was tried first and did NOT work reliably (venv's python.exe
    does not always resolve as its own "application directory" for DLL search purposes),
    so add_dll_directory is the confirmed-working approach."""
    if sys.platform != "win32":
        return
    arch = "x64" if platform.machine().endswith("64") else "x86"
    dll_dir = Path(__file__).parent / "vendor" / "hidapi" / arch
    if dll_dir.is_dir():
        try:
            os.add_dll_directory(str(dll_dir))
        except (AttributeError, OSError):
            pass  # older Python without add_dll_directory, or dir already registered


BUNDLED_MAC_HIDAPI = Path(__file__).parent / "vendor" / "hidapi" / "macos" / "libhidapi.dylib"
_preloaded_hidapi = None   # keeps the preloaded macOS library referenced for the process lifetime


def _preload_bundled_hidapi_dylib(path: Path = BUNDLED_MAC_HIDAPI):
    """macOS counterpart of _register_bundled_hidapi_dll. The `hid` package looks the
    library up by bare name ("libhidapi.dylib"), which only finds a system-wide install
    (e.g. Homebrew). We bundle a universal2 (x86_64 + arm64) build of hidapi 0.15.0
    whose install name is "@rpath/libhidapi.dylib"; loading it by absolute path first
    makes the bare-name lookup in `import hid` resolve to this already-loaded copy
    (confirmed on macOS 12, Intel). Returns the loaded library, or None."""
    # ★VERIFY: Apple Silicon (arm64 slice untested), and a copy downloaded with the
    # quarantine attribute (Gatekeeper may refuse an ad-hoc signed library).
    global _preloaded_hidapi
    if sys.platform != "darwin" or not path.is_file():
        return None
    try:
        _preloaded_hidapi = ctypes.CDLL(str(path))
    except OSError as exc:
        # e.g. blocked by Gatekeeper/quarantine or a damaged file: `import hid` below may
        # still find a system-wide hidapi; otherwise HID support is reported unavailable.
        logging.getLogger(__name__).warning("could not load the bundled hidapi (%s): %s", path.name, exc)
        return None
    return _preloaded_hidapi


_register_bundled_hidapi_dll()
_preload_bundled_hidapi_dylib()

try:
    import hid
    HID_AVAILABLE = True
except (ImportError, OSError):
    # The native hidapi library may still be missing (e.g. Linux has no bundled copy);
    # degrade to "HID controllers unsupported on this machine" rather than crash.
    hid = None
    HID_AVAILABLE = False



class _DlInfo(ctypes.Structure):
    _fields_ = [("dli_fname", ctypes.c_char_p), ("dli_fbase", ctypes.c_void_p),
                ("dli_sname", ctypes.c_char_p), ("dli_saddr", ctypes.c_void_p)]


def loaded_hidapi_file() -> str | None:
    """Diagnostics: the file the native hidapi library was actually loaded from (macOS /
    Linux, via dladdr), so a check can tell the bundled copy from a system install.
    None when unknown (Windows, HID unavailable)."""
    if not HID_AVAILABLE or sys.platform == "win32":
        return None
    try:
        func = ctypes.cast(hid.hidapi.hid_enumerate, ctypes.c_void_p)
        libc = ctypes.CDLL(None)
        libc.dladdr.argtypes = [ctypes.c_void_p, ctypes.POINTER(_DlInfo)]
        info = _DlInfo()
        if libc.dladdr(func, ctypes.byref(info)) and info.dli_fname:
            return os.fsdecode(info.dli_fname)
    except (AttributeError, OSError, ValueError):
        pass
    return None

READ_SIZE = 256  # larger than any report we expect; hidapi returns the actual length

# Usage pages/usages that are keyboards, mice, media keys, telephony - never offer
# these for registration (learning on a keyboard would swallow typing).
_EXCLUDED_USAGES = {(0x01, 0x02), (0x01, 0x06), (0x01, 0x80)}
_EXCLUDED_USAGE_PAGES = {0x0C, 0x0B}


def device_key(vendor_id: int, product_id: int, interface_number: int) -> str:
    return f"hid:{vendor_id:04x}:{product_id:04x}:{interface_number}"


def enumerate_candidate_devices() -> list[dict]:
    """HID interfaces that could be a controller: everything except keyboards, mice
    and media/telephony keys. Each dict is hidapi's enumerate() entry."""
    if not HID_AVAILABLE:
        return []
    try:
        devices = hid.enumerate()
    except Exception:  # noqa: BLE001 - hidapi backend unavailable
        return []
    out = []
    for d in devices:
        page, usage = d.get("usage_page") or 0, d.get("usage") or 0
        if page in _EXCLUDED_USAGE_PAGES or (page, usage) in _EXCLUDED_USAGES:
            continue
        out.append(d)
    return out


def find_device_path(mapping: HidMapping) -> bytes | None:
    """Re-locate a registered device after a reconnect by vendor/product/interface (the
    OS path itself embeds a per-plug instance id and is not stable)."""
    for d in enumerate_candidate_devices():
        if (d["vendor_id"], d["product_id"]) != (mapping.vendor_id, mapping.product_id):
            continue
        if mapping.interface_number >= 0 and d.get("interface_number", -1) != mapping.interface_number:
            continue
        if mapping.usage_page and (d.get("usage_page") or 0) != mapping.usage_page:
            continue
        return d["path"]
    return None


BASELINE_WINDOW_SEC = 0.5   # first reports after connecting are the initial state, not presses


class GenericHidDriver:
    thread_name_prefix = "hid"

    def __init__(self, controller_id: str, device_path: bytes, on_event, mapping: HidMapping | None = None,
                 on_learned=None):
        self.controller_id = controller_id
        self.device_path = device_path
        self.on_event = on_event
        self.mapping = mapping or HidMapping(name=controller_id)
        self.on_learned = on_learned  # (target: str) -> None, after a learned binding is stored
        self._device = None
        self._io_lock = threading.Lock()    # output writes vs. close (see stop)
        self._thread: threading.Thread | None = None
        self._running = False
        self._lock = threading.Lock()
        self._last_raw: dict[str, int] = {}
        self._last_report_by_id: dict[int, bytes] = {}
        self._last_report: bytes | None = None
        self._latest_by_id: dict[int, bytes] = {}
        self._latest_report: bytes | None = None
        self.hits: dict[str, int] = {}   # target -> presses/changes seen (press test)
        # Calibration state (see start_noise_capture / start_learning)
        self.noise = NoiseProfile()
        self._noise_until = 0.0
        self._learner: HidLearner | None = None
        # Diagnostics shown in Controller Setup ("is the device sending anything?")
        self.reports_received = 0
        self.last_report_time = 0.0
        self.read_error: str | None = None
        self._errors = RateLimitedLog()
        self._started_at = time.monotonic()
        # report id -> [(target, binding, (slot, action, payload))]; rebuilt whenever the
        # mapping's bindings change (see _refresh_index)
        self._index: dict[int | None, list] = {}
        self._index_key: tuple = ()
        self._byte_index: dict[int, dict] = {}
        self._last_dispatched: dict[int | None, bytes] = {}

    @property
    def failed(self) -> bool:
        """The read thread died (device unplugged / read error); the manager recreates
        the driver on its next scan."""
        return self.read_error is not None

    # ---- lifecycle -----------------------------------------------------
    def start(self):
        # `hid` package API (verified on real hardware): hid.Device(path=...) opens in the
        # constructor; `.nonblocking` is a property; read(size, timeout=ms).
        self._device = hid.Device(path=self.device_path)
        self._started_at = time.monotonic()
        self._device.nonblocking = False
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name=f"{self.thread_name_prefix}-{self.controller_id}")
        self._thread.start()

    def stop(self):
        self._running = False
        if self._thread:
            self._thread.join(timeout=1.0)
        # under the I/O lock: the LED thread may be inside a write right now, and closing the
        # native handle under it is a use-after-free in hidapi. Cleared so later writes no-op.
        with self._io_lock:
            device, self._device = self._device, None
        if device:
            try:
                device.close()
            except Exception:  # noqa: BLE001 - already gone (unplugged)
                pass

    def _run(self):
        while self._running and self._device:
            try:
                data = self._device.read(READ_SIZE, timeout=100)
            except Exception as exc:  # noqa: BLE001 - unplugged mid-read; manager re-detects
                self.read_error = str(exc)
                return
            if data:
                try:
                    self.handle_report(bytes(data))
                except Exception as exc:  # noqa: BLE001 - one bad report must not kill the thread
                    self._errors.error("HID report handling", exc)

    # ---- report handling -----------------------------------------------------
    def handle_report(self, report: bytes):
        self.reports_received += 1
        self.last_report_time = time.monotonic()
        learned = None
        with self._lock:
            if report:
                # always-current copy for Controller Setup's live input / captures
                self._latest_by_id[report[0]] = report
                self._latest_report = report
            if report and self._learner is None:
                self._last_report_by_id[report[0]] = report
                self._last_report = report
            if time.monotonic() < self._noise_until:
                self.noise.feed(report)
                return
            learner = self._learner
            if learner is not None:
                if learner.feed(report):
                    learned = self._store_learned()
                else:
                    return
        if learned is not None:
            self._notify_learned(learned)
            return
        self._dispatch(report)

    def _refresh_index(self):
        """Pre-parsed bindings per report id. Rebuilt when the mapping's bindings were
        added/removed/replaced (learning, clearing, factory repair). Called for every
        report, so the staleness check is one C-level pass (identity of each binding
        object), not a tuple built in Python."""
        bindings = self.mapping.bindings
        values = bindings.values()
        snapshot = self._index_key
        if len(snapshot) == len(values) and all(map(operator.is_, snapshot, values)):
            return
        index: dict[int | None, list] = {}
        for target, b in list(bindings.items()):
            try:
                parsed = _parse_target(target)
            except (KeyError, ValueError):
                continue   # action unknown to this version: ignore the binding
            index.setdefault(b.report_id, []).append((target, b, parsed))
        self._index, self._index_key = index, tuple(bindings.values())
        self._byte_index.clear()
        self._last_dispatched.clear()

    def _entries_for(self, report_id: int) -> list:
        entries = self._index.get(report_id, []) + self._index.get(None, [])
        return entries

    def _changed_entries(self, report_id: int, prev: bytes, report: bytes) -> list:
        """Only the bindings whose bytes differ between two consecutive reports of the same
        id and length: an unchanged binding would read the same raw value as last time
        and return without doing anything (every binding has been evaluated once on the
        first report of its id), so they are skipped - a 62-byte report with a few moved
        controls used to evaluate ~35 bindings."""
        by_byte = self._byte_index.get(report_id)
        if by_byte is None:
            by_byte = {}
            for pos, entry in enumerate(self._entries_for(report_id)):
                b = entry[1]
                for off in range(b.byte_offset, b.byte_offset + (b.width if b.kind != KIND_BUTTON else 1)):
                    by_byte.setdefault(off, []).append((pos, entry))
            self._byte_index[report_id] = by_byte
        diff = int.from_bytes(prev, "little") ^ int.from_bytes(report, "little")
        picked: dict[int, tuple] = {}
        while diff:
            low = (diff & -diff).bit_length() - 1          # lowest differing bit
            off = low >> 3
            for pos, entry in by_byte.get(off, ()):
                picked[pos] = entry
            diff &= ~(0xFF << (off << 3))                    # next differing byte
        return [picked[pos] for pos in sorted(picked)]

    def _dispatch(self, report: bytes):
        if not report:
            return
        # report_id None = the device does not use numbered reports: matches() decides
        self._refresh_index()
        rid = report[0]
        # Without numbered reports byte 0 is data, not an id: keying on it compared a
        # report with an older one (a button's release looked "unchanged" and was lost).
        # Such devices compare with the immediately previous report, all bindings.
        unnumbered = None in self._index
        key = None if unnumbered else rid
        prev = self._last_dispatched.get(key)
        if prev == report:
            return   # identical to the previous report: nothing can have changed
        self._last_dispatched[key] = report
        if unnumbered or prev is None or len(prev) != len(report):
            entries = self._entries_for(rid)                 # first report of this id: all of them
        else:
            entries = self._changed_entries(rid, prev, report)
        for target, b, parsed in entries:
            if not b.matches(report):
                continue
            try:
                self._dispatch_binding(report, target, b, parsed)
            except Exception as exc:  # noqa: BLE001 - never let one control kill the thread
                self._errors.error(f"HID dispatch of {target}", exc)

    def _dispatch_binding(self, report: bytes, target: str, b, parsed):
        raw = b.raw_value(report)
        if raw is None:
            return
        prev = self._last_raw.get(target)
        if prev is None and b.kind == KIND_BUTTON and time.monotonic() - self._started_at > BASELINE_WINDOW_SEC:
            # a change-only device sends nothing until something changes, so the first
            # report we see long after connecting IS the press (0 -> 1 edge). Reports in
            # the first moments are the device's initial state: a baseline, not a press.
            prev = 0
        if b.kind == KIND_ABSOLUTE and prev is not None and raw != prev:
            # ignore sub-threshold flicker, but always let the end stops through
            if abs(raw - prev) < jitter_threshold(b) and raw not in (b.raw_min, b.raw_max):
                return
        self._last_raw[target] = raw
        if prev == raw:
            return
        if b.kind != KIND_BUTTON or raw == 1:
            self.hits[target] = self.hits.get(target, 0) + 1
        slot, action, payload = parsed
        cal = self.mapping.calibrations.get(target)
        if b.kind == KIND_BUTTON:
            if action in (Action.JOG_TOUCH, Action.SHIFT):
                self.on_event(ControllerEvent(slot, action, value=float(raw)))
            elif raw == 1 and prev is not None:
                self.on_event(ControllerEvent(slot, action, value=payload))
            elif raw == 0 and prev == 1 and action is Action.CUE:
                self.on_event(ControllerEvent(slot, action, value=-1.0))   # CUE released
            elif raw == 0 and prev == 1 and action is Action.PAD_PRESS:
                self.on_event(ControllerEvent(slot, action, value=-(payload + 1)))   # pad released
        elif b.kind == KIND_ABSOLUTE:
            value = (calibrated_value(cal, raw, action) if cal and "raw_min" in cal
                     else normalize_absolute(b, raw, action))
            self.on_event(ControllerEvent(slot, action, value=value))
        elif b.kind == KIND_ENCODER and prev is not None and action in STEP_ACTIONS:
            steps = encoder_steps(b, prev, raw)
            if cal and cal.get("reversed"):
                steps = -steps
            self.on_event(ControllerEvent(slot, action, value=float(steps)))
        elif b.kind == KIND_ENCODER and prev is not None:
            delta = encoder_delta(b, prev, raw)
            if cal and cal.get("ticks_per_rev"):
                delta = delta * b.wrap / cal["ticks_per_rev"]
            self.on_event(ControllerEvent(slot, action, value=shape_relative(cal, delta)))

    # ---- Controller Setup helpers -----------------------------------------------------
    def latest_reports(self) -> dict[int, bytes]:
        with self._lock:
            return dict(self._latest_by_id)

    def raw_from(self, target: str, reports: dict[int, bytes]) -> int | None:
        """Value of `target`'s bound bits/bytes in a snapshot from latest_reports()."""
        b = self.mapping.bindings.get(target)
        if b is None or not reports:
            return None
        report = reports.get(b.report_id) if b.report_id is not None else self._latest_report
        return b.raw_value(report) if report else None

    def live_raw(self, target: str) -> int | None:
        return self.raw_from(target, self.latest_reports())

    def raw_range(self, target: str) -> tuple[int, int] | None:
        """Full native range of the bound value (for the LIVE INPUT bar/caption)."""
        b = self.mapping.bindings.get(target)
        if b is None:
            return None
        if b.kind == KIND_BUTTON:
            return (0, 1)
        if b.kind == KIND_ENCODER:
            return (0, b.wrap - 1)
        return (0, 255 if b.width == 1 else max(b.raw_max, 4095 if b.raw_max <= 4095 else 65535))

    def swept_range(self, target: str) -> tuple[int, int] | None:
        b = self.mapping.bindings.get(target)
        return (b.raw_min, b.raw_max) if b is not None and b.kind == KIND_ABSOLUTE else None

    def encoder_ticks(self, target: str, before: dict[int, bytes], after: dict[int, bytes]) -> int | None:
        b = self.mapping.bindings.get(target)
        a, z = self.raw_from(target, before), self.raw_from(target, after)
        if b is None or a is None or z is None:
            return None
        delta = z - a
        half = b.wrap // 2
        if delta > half:
            delta -= b.wrap
        elif delta < -half:
            delta += b.wrap
        return delta

    def set_calibration(self, target: str, calibration: dict | None):
        with self._lock:
            if calibration is None:
                self.mapping.calibrations.pop(target, None)
            else:
                self.mapping.calibrations[target] = calibration
        self._notify_learned(target)

    # ---- calibration -----------------------------------------------------
    def start_noise_capture(self, seconds: float = 2.0):
        """Learn which bytes change on their own (counters etc.) while untouched."""
        with self._lock:
            self._learner = None
            self.noise = NoiseProfile()
            self._noise_until = time.monotonic() + seconds

    @property
    def is_capturing_noise(self) -> bool:
        return time.monotonic() < self._noise_until

    def start_learning(self, target: str):
        with self._lock:
            # Baseline = the state just before the user touches the control, not the
            # first report after (on a change-only controller that one IS the press).
            self._learner = HidLearner(target, self.noise, baseline=dict(self._last_report_by_id),
                                       latest=self._last_report)

    def cancel_learning(self):
        with self._lock:
            self._learner = None

    @property
    def is_learning(self) -> bool:
        return self._learner is not None

    @property
    def learning_target(self) -> str | None:
        return self._learner.target if self._learner else None

    def learning_progress(self) -> str:
        learner = self._learner
        return learner.progress_text() if learner else ""

    def finish_learning(self) -> bool:
        """Confirm a knob/fader/jog calibration. False if nothing moved yet."""
        with self._lock:
            if self._learner is None or self._learner.finish() is None:
                return False
            target = self._store_learned()
        self._notify_learned(target)
        return True

    def _store_learned(self) -> str:
        """Caller holds self._lock. on_learned is invoked separately, after the lock is
        released: it persists settings through ControllerManager, which takes its own
        lock - and the manager holds that lock while stopping drivers."""
        learner, self._learner = self._learner, None
        self.mapping.set_binding(learner.target, learner.result)
        self._last_raw.pop(learner.target, None)
        return learner.target

    def _notify_learned(self, target: str):
        if self.on_learned:
            self.on_learned(target)

    def clear_binding(self, target: str):
        with self._lock:
            self.mapping.remove_binding(target)
        self._notify_learned(target)

    # ---- LED output (device-specific; none by default) ------------------------
    def update_leds(self, deck_slot: int, state: DeckLedState):
        pass
