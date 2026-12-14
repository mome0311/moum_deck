"""Traktor Kontrol S2 MK3 (HID, F-01/F-02/F-18/F-19).

Input is handled by GenericHidDriver through a HidMapping, like any other HID
controller - the user calibrates the controls from Controller Setup, and that learned
mapping is saved in settings. Native Instruments has never published the report format,
so the built-in default below only contains the bindings confirmed on real hardware;
everything else is left for calibration rather than guessed (unverified placeholder
offsets fire the wrong actions, which is worse than doing nothing).

What IS device-specific here is LED output: the output report layout was verified on
real hardware, cross-referenced from Mixxx's MIT-licensed S2 MK3 mapping
(sauri1/mixxx-traktor-s2-mk3-hid - see vendor/mixxx_s2mk3/THIRD_PARTY_NOTICE.txt).
"""
from __future__ import annotations

import functools
import threading

from .actions import Action
from .errorlog import RateLimitedLog
from .hid_driver import HID_AVAILABLE, GenericHidDriver, hid
from .hid_mapping import KIND_ABSOLUTE, KIND_BUTTON, KIND_ENCODER, HidBinding, HidMapping
from .led_state import DeckLedState
from .midi_mapping import make_target

VENDOR_ID_NATIVE_INSTRUMENTS = 0x17CC
PRODUCT_ID_S2MK3 = 0x1710   # confirmed on real hardware (VID_17CC&PID_1710)
PRODUCT_NAME_HINT = "Kontrol S2 MK3"
S2MK3_INTERFACE = 3         # the vendor-defined (usage page 0xFF01) control interface

# Input reports come in two numbered shapes (verified): 0x01 buttons/switches, 0x02
# continuous controls (jog, faders, knobs).
REPORT_ID_BUTTONS = 0x01
REPORT_ID_ANALOG = 0x02


# Full input layout (report 0x01 buttons / 4-bit encoders / jog, report 0x02 12-bit
# analog controls), cross-referenced from the MIT-licensed Mixxx S2 MK3 mapping (see
# vendor/mixxx_s2mk3/THIRD_PARTY_NOTICE.txt - only the numeric byte/bit facts are
# used). Left PLAY/CUE and right PLAY were also captured on real hardware and match.
# (target action, [(byte, bit) for deck 0, deck 1])
_S2_BUTTONS = [
    ("SYNC", (2, 0), (5, 2)),
    ("KEYLOCK_TOGGLE", (2, 1), (5, 3)),
    ("CUE", (2, 2), (5, 4)),
    ("PLAY_PAUSE", (2, 3), (5, 5)),
    ("PFL_TOGGLE", (4, 0), (4, 1)),
    ("LOAD", (7, 0), (7, 3)),               # BROWSE encoder push
    ("RELOOP", (7, 1), (7, 4)),             # MOVE encoder push
    ("LOOP_ACTIVATE", (7, 2), (7, 5)),      # LOOP encoder push
    ("JOG_TOUCH", (8, 6), (8, 7)),
    ("PAD_MODE_HOTCUE", (1, 6), (5, 0)),    # HOTCUES
    ("PAD_MODE_LOOP", (1, 7), (5, 1)),      # SAMPLES (no sampler here: loop pads)
    ("SHIFT", (1, 5), (4, 7)),
    ("GRID_MODE", (1, 4), (4, 6)),
]
_S2_PADS = [[(2, 4), (2, 5), (2, 6), (2, 7), (3, 0), (3, 1), (3, 2), (3, 3)],
            [(5, 6), (5, 7), (6, 0), (6, 1), (6, 2), (6, 3), (6, 4), (6, 5)]]
# 4-bit encoder counters: (action, (byte, mask) deck 0, (byte, mask) deck 1)
_S2_ENCODERS = [
    ("BROWSE", (9, 0x0F), (10, 0xF0)),
    ("LOOP_SIZE", (10, 0x0F), (11, 0xF0)),
    ("MOVE", (9, 0xF0), (11, 0x0F)),
]
# report 0x02, little-endian 16-bit values ranging 16..4080: (action, offset deck 0, deck 1)
_S2_ANALOG = [
    ("TEMPO_FADER", 1, 9),
    ("CHANNEL_VOLUME", 3, 7),
    ("TRIM_GAIN", 11, 29),
    ("EQ_HIGH", 13, 31),
    ("EQ_MID", 15, 33),
    ("EQ_LOW", 17, 35),
    ("FILTER", 19, 37),
]
_S2_GLOBAL_ANALOG = [("CROSSFADER", 5), ("HEADPHONE_MIX", 25), ("HEADPHONE_VOLUME", 27)]
S2_ANALOG_MIN, S2_ANALOG_MAX = 16, 4080
S2_JOG_TICKS_PER_REV = 640      # low byte of the 32-bit jog field counts ticks


def default_s2mk3_mapping() -> HidMapping:
    """Factory mapping for every S2 MK3 control this app has a function for. The user's
    own calibration (Controller Setup) overrides any of these per control."""
    m = HidMapping(name="Traktor Kontrol S2 MK3", vendor_id=VENDOR_ID_NATIVE_INSTRUMENTS,
                   product_id=PRODUCT_ID_S2MK3, interface_number=S2MK3_INTERFACE, usage_page=0xFF01)
    btn = lambda byte, bit: HidBinding(report_id=REPORT_ID_BUTTONS, byte_offset=byte,  # noqa: E731
                                       kind=KIND_BUTTON, bit=bit)
    for action, *decks in _S2_BUTTONS:
        for slot, (byte, bit) in enumerate(decks):
            m.bindings[make_target(str(slot), action, None)] = btn(byte, bit)
    for slot, pads in enumerate(_S2_PADS):
        for i, (byte, bit) in enumerate(pads):
            m.bindings[make_target(str(slot), "PAD_PRESS", i)] = btn(byte, bit)
    m.bindings[make_target("G", "QUANTIZE_ALL", None)] = btn(6, 6)
    for i in range(4):                                     # FX select 1-4
        m.bindings[make_target("G", "FX_SELECT", i)] = btn(3, 4 + i)
    for action, *decks in _S2_ENCODERS:
        for slot, (byte, mask) in enumerate(decks):
            m.bindings[make_target(str(slot), action, None)] = HidBinding(
                report_id=REPORT_ID_BUTTONS, byte_offset=byte, kind=KIND_ENCODER,
                mask=mask, shift=4 if mask == 0xF0 else 0, wrap=16)
    for slot, byte in enumerate((12, 16)):
        m.bindings[make_target(str(slot), "JOG_MOVE", None)] = HidBinding(
            report_id=REPORT_ID_BUTTONS, byte_offset=byte, kind=KIND_ENCODER, wrap=256)
        m.calibrations[make_target(str(slot), "JOG_MOVE", None)] = {
            "kind": "jog", "ticks_per_rev": S2_JOG_TICKS_PER_REV, "sensitivity": 1.0, "reversed": False}
    analog = lambda off: HidBinding(report_id=REPORT_ID_ANALOG, byte_offset=off, kind=KIND_ABSOLUTE,  # noqa: E731
                                    width=2, big_endian=False, raw_min=S2_ANALOG_MIN, raw_max=S2_ANALOG_MAX)
    for action, *offsets in _S2_ANALOG:
        for slot, off in enumerate(offsets):
            m.bindings[make_target(str(slot), action, None)] = analog(off)
    for action, off in _S2_GLOBAL_ANALOG:
        m.bindings[make_target("G", action, None)] = analog(off)
    return m


def _cells(b: HidBinding) -> dict[tuple[int | None, int], int]:
    """(report, byte) -> bit mask covered by a binding."""
    if b.kind == KIND_BUTTON:
        return {(b.report_id, b.byte_offset): 1 << (b.bit or 0)}
    if b.width == 2:
        return {(b.report_id, b.byte_offset): 0xFF, (b.report_id, b.byte_offset + 1): 0xFF}
    return {(b.report_id, b.byte_offset): b.mask}


def _overlaps(a: HidBinding, b: HidBinding) -> bool:
    ca, cb = _cells(a), _cells(b)
    return any(k in cb and ca[k] & cb[k] for k in ca)


def _same_field(a: HidBinding, b: HidBinding) -> bool:
    return (a.report_id, a.byte_offset, a.kind, a.width, a.mask, a.bit) == \
        (b.report_id, b.byte_offset, b.kind, b.width, b.mask, b.bit)


def repair_s2mk3_mapping(saved: HidMapping) -> list[str]:
    """Drop saved S2 MK3 bindings that contradict the known hardware layout - the
    signature of a mis-learned calibration - so the factory binding takes over:
    - a fader/knob/encoder that only covers part of a known control (e.g. just the high
      byte of the 12-bit tempo fader: 16 coarse steps), or that sits on another
      control's bits (a browse "encoder" learned over the jog-touch byte);
    - a button learned on a fader/encoder/jog field.
    Buttons deliberately moved onto another *button's* bit are left alone. Jog
    calibrations whose ticks-per-revolution is far from the real 640 are reset too.
    Returns the repaired targets."""
    factory = default_s2mk3_mapping()
    repaired = []
    for target, b in list(saved.bindings.items()):
        bad = False
        for ftarget, f in factory.bindings.items():
            if not _overlaps(b, f):
                continue
            if b.kind != KIND_BUTTON and not (ftarget == target and _same_field(b, f)):
                bad = True
            elif b.kind == KIND_BUTTON and f.kind != KIND_BUTTON:
                bad = True
            if bad:
                break
        if bad:
            del saved.bindings[target]
            saved.calibrations.pop(target, None)
            repaired.append(target)
    for target, fcal in factory.calibrations.items():
        cal = saved.calibrations.get(target)
        ticks = (cal or {}).get("ticks_per_rev")
        if cal is not None and ticks and abs(ticks - fcal["ticks_per_rev"]) > 0.25 * fcal["ticks_per_rev"]:
            saved.calibrations[target] = {**fcal, "sensitivity": cal.get("sensitivity", 1.0),
                                          "reversed": cal.get("reversed", False)}
            repaired.append(target)
    return repaired


def with_s2mk3_defaults(saved: HidMapping) -> HidMapping:
    """A saved (user-calibrated) mapping, repaired (repair_s2mk3_mapping) and completed
    with the factory bindings for every control the user hasn't calibrated. Never
    overrides a valid saved binding, and skips a factory binding whose bits the user
    already assigned to some other function."""
    factory = default_s2mk3_mapping()
    repair_s2mk3_mapping(saved)

    def footprint(b: HidBinding):
        return (b.report_id, b.byte_offset, b.bit if b.kind == KIND_BUTTON else b.mask)

    used = {footprint(b) for b in saved.bindings.values()}
    for target, binding in factory.bindings.items():
        if target in saved.bindings or footprint(binding) in used:
            continue
        saved.bindings[target] = binding
        used.add(footprint(binding))
        if target in factory.calibrations and target not in saved.calibrations:
            saved.calibrations[target] = factory.calibrations[target]
    return saved


# ---- LED output (verified on real hardware, see module docstring) ------------------
# Every buffer length from 38 to 64 bytes reported exactly 62 bytes written, so 62 is
# the device's fixed output report size (covers every offset below, max 59). Pads are a
# single byte indexing a small fixed palette, not true RGB.
OUTPUT_REPORT_ID = 0x80
OUTPUT_LENGTH = 62
LED_BYTE_PLAY = {0: 12, 1: 51}
LED_BYTE_CUE = {0: 11, 1: 50}
LED_BYTE_SYNC = {0: 9, 1: 48}
LED_BYTE_KEYLOCK = {0: 10, 1: 49}
LED_PAD_BASE = {0: 13, 1: 52}  # one byte per pad (8 pads), not an RGB block
LED_BYTE_HOTCUES = {0: 7, 1: 46}
LED_BYTE_SAMPLES = {0: 8, 1: 47}
LED_BYTE_PFL = {0: 26, 1: 27}
LED_BYTE_QUANTIZE = 60
LED_BYTE_SHIFT = {0: 6, 1: 45}
LED_BYTE_GRID = {0: 5, 1: 44}
LED_BYTE_FX = [22, 23, 24, 25]
LED_VU_BASE = {0: 28, 1: 34}      # 5 segments each
LED_PEAK = {0: 33, 1: 39}
# Single-colour button LEDs take a 0x00-0x7F brightness (0x7F = the VU meters' full
# segment). 0x0F - what this used before - is only ~12% and was reported as "the
# buttons don't light". Like Traktor, available buttons idle at a dim glow and light
# up fully when on.
LED_OFF = 0x00
LED_DIM = 0x0C
LED_ON = 0x7F
# pad palette byte = colour | brightness (low 2 bits). DIM = an inactive pad of a lit mode
# (e.g. a loop size that is not the active one); needs a look on real hardware.
PAD_BRIGHT = 0x03
PAD_DIM = 0x01

LED_COLORS = {
    "off": 0x00, "on": 0x0F, "high": 0x0F, "mid": 0x0A,
    "red1": 0x04, "red2": 0x05, "highred": 0x06, "pink": 0x07,
    "darkred1": 0x08, "darkred2": 0x09, "lightgreen": 0x18, "lightblue": 0x29,
}
_HOTCUE_PALETTE_RGB = {
    "red1": (0x80, 0x00, 0x00), "red2": (0xA0, 0x00, 0x00), "highred": (0xFF, 0x00, 0x00),
    "pink": (0xFF, 0x60, 0x80), "darkred1": (0x60, 0x00, 0x00), "darkred2": (0x70, 0x00, 0x00),
    "lightgreen": (0x40, 0xFF, 0x40), "lightblue": (0x40, 0xC0, 0xFF),
}


def _hex_to_rgb(color: str) -> tuple[int, int, int]:
    color = color.lstrip("#")
    if len(color) != 6:
        return (0, 0, 0)
    return (int(color[0:2], 16), int(color[2:4], 16), int(color[4:6], 16))


@functools.lru_cache(maxsize=256)
def _nearest_palette_color(hex_color: str) -> int:
    """The pads only have a handful of fixed colors - pick the closest one to the
    HotCue's actual hex color rather than lighting every pad the same."""
    target = _hex_to_rgb(hex_color)
    best_name, best_dist = "lightblue", float("inf")
    for name, rgb in _HOTCUE_PALETTE_RGB.items():
        dist = sum((a - b) ** 2 for a, b in zip(target, rgb))
        if dist < best_dist:
            best_name, best_dist = name, dist
    return LED_COLORS[best_name]


class S2Mk3Driver(GenericHidDriver):
    thread_name_prefix = "s2mk3"

    def __init__(self, controller_id: str, device_path: bytes, on_event, mapping: HidMapping | None = None,
                 on_learned=None):
        super().__init__(controller_id, device_path, on_event, mapping or default_s2mk3_mapping(), on_learned)
        # Persists across update_leds() calls: manager.py calls it once per deck, and
        # both decks' LEDs share this one output report - rebuilding it from zero on each
        # call made each deck's update switch the other deck's LEDs back off (flicker).
        self._led_report = bytearray(OUTPUT_LENGTH)
        self._led_report[0] = OUTPUT_REPORT_ID
        self._last_sent = b""
        # compose + write happen under one lock: the report is one shared buffer, and a
        # half-composed frame must never reach the device
        self._led_lock = threading.Lock()
        self._led_errors = RateLimitedLog()
        self.led_write_failures = 0

    @staticmethod
    def find_device_path() -> bytes | None:
        if not HID_AVAILABLE:
            return None
        try:
            devices = hid.enumerate(VENDOR_ID_NATIVE_INSTRUMENTS, 0)
        except Exception:  # noqa: BLE001 - hidapi backend not available on this machine
            return None
        for d in devices:
            if PRODUCT_NAME_HINT.lower() in (d.get("product_string") or "").lower():
                return d["path"]
        return None

    def update_leds(self, deck_slot: int, state: DeckLedState):
        """One deck's LEDs (see update_all_leds, which the LED loop uses for both decks)."""
        self.update_all_leds([(deck_slot, state)])

    def update_all_leds(self, items):
        """items = [(deck_slot, DeckLedState), ...]. Composes every given deck into the one
        shared output report - the other deck keeps its last bytes - and pushes the whole
        report once, only if it changed. A failed write is retried on the next call (the
        report is not marked as sent) and must never take down the app."""
        if self._device is None:
            return
        with self._led_lock:
            for deck_slot, state in items:
                self._compose(deck_slot, state)
            payload = bytes(self._led_report)
            if payload == self._last_sent:          # ~25 Hz: only send changes
                return
            if self.send_led_report(payload):
                self._last_sent = payload

    def _compose(self, deck_slot: int, state: DeckLedState):
        report = self._led_report
        lit = lambda on: LED_ON if on else LED_DIM  # noqa: E731
        report[LED_BYTE_PLAY[deck_slot]] = lit(state.playing)
        report[LED_BYTE_CUE[deck_slot]] = lit(state.cue_lit)
        report[LED_BYTE_KEYLOCK[deck_slot]] = lit(state.keylock)
        report[LED_BYTE_SYNC[deck_slot]] = lit(state.synced)
        report[LED_BYTE_SHIFT[deck_slot]] = LED_DIM
        report[LED_BYTE_GRID[deck_slot]] = lit(state.grid_edit)
        # 5-segment channel meter: full segments + one partially lit, peak = clip
        level = max(0.0, min(1.0, state.vu)) * 5
        for i in range(5):
            seg = max(0.0, min(1.0, level - i))
            report[LED_VU_BASE[deck_slot] + i] = int(round(seg * LED_ON))
        report[LED_PEAK[deck_slot]] = LED_ON if state.clip else LED_OFF
        report[LED_BYTE_HOTCUES[deck_slot]] = lit(state.pad_mode is Action.PAD_MODE_HOTCUE)
        report[LED_BYTE_SAMPLES[deck_slot]] = lit(state.pad_mode is Action.PAD_MODE_LOOP)
        report[LED_BYTE_PFL[deck_slot]] = lit(state.pfl)
        if deck_slot == 0:
            report[LED_BYTE_QUANTIZE] = lit(state.quantize)
            for i, on in enumerate(state.fx or ()):
                if i < len(LED_BYTE_FX):
                    report[LED_BYTE_FX[i]] = lit(on)

        base = LED_PAD_BASE[deck_slot]
        for pad_index in range(8):
            pad = state.hot_cue_pads.get(pad_index)
            if pad and pad.lit:
                # palette byte: colour in the upper bits, brightness in the low 2 bits
                report[base + pad_index] = _nearest_palette_color(pad.color) | (PAD_BRIGHT if pad.bright else PAD_DIM)
            else:
                report[base + pad_index] = LED_OFF

    def send_led_report(self, payload: bytes) -> bool:
        try:
            with self._io_lock:             # never write while stop() closes the handle
                if not self._device:
                    return False
                self._device.write(payload)
            return True
        except Exception as exc:  # noqa: BLE001 - LED feedback must never take down the app
            self.led_write_failures += 1
            self._led_errors.error("S2 MK3 LED write", exc)
            return False
