"""HID controller mapping + learn-by-moving calibration (the HID counterpart of
midi_mapping.py).

HID has no shared message format: every controller packs its buttons, knobs and faders
into raw input reports in its own vendor-specific layout. Instead of hardcoding one
device's byte offsets, the user calibrates each physical control once from the
Controller Setup screen: pick a control on the 2D layout, then press/move it. HidLearner
diffs the incoming reports to find which bit (button) or byte/byte-pair (knob, fader,
jog) that control lives in; the result is stored as a HidBinding keyed by the same
target strings MIDI uses ("0:PLAY_PAUSE", "G:CROSSFADER", "1:PAD_PRESS:3", ...).

Everything here is pure Python with no hid/Qt dependency, so the detection logic is
unit-tested by feeding synthetic reports (tests/test_hid_mapping.py).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields

from .actions import Action
from .midi_mapping import ACTION_CC_MODE, CC_MODE_BIPOLAR, is_valid_target, parse_target

KIND_BUTTON = "button"      # one bit; fires on the 0->1 edge (JOG_TOUCH: both edges)
KIND_ABSOLUTE = "absolute"  # fader/knob: raw value normalized against the learned min..max
KIND_ENCODER = "encoder"    # jog wheel: relative, delta between successive raw values

# Seconds of scratch/pitch-bend travel per full jog revolution - roughly a 33rpm record
# (1.8s/rev). The per-report delta is scaled so one revolution lands on this regardless
# of the encoder's native resolution (8-bit, 12-bit, 16-bit...).
JOG_SECONDS_PER_REV = 1.8

# Minimum sustained 0->1 reports before a candidate bit is accepted as a button press.
# Free-running counter bytes (the S2 MK3 has one in its button report) flip their low
# bits on almost every report; a held button keeps its bit set.
_BUTTON_HOLD_REPORTS = 3


# endless detented encoders whose value is a number of clicks (not a jog speed)
STEP_ACTIONS = (Action.BROWSE, Action.LOOP_SIZE, Action.MOVE)


def kind_for_action(action: Action) -> str:
    if action is Action.JOG_MOVE or action in STEP_ACTIONS:
        return KIND_ENCODER
    if action in ACTION_CC_MODE and ACTION_CC_MODE[action] != "trigger":
        return KIND_ABSOLUTE
    return KIND_BUTTON


def kind_for_target(target: str) -> str:
    _slot, action, _payload = parse_target(target)
    return kind_for_action(action)


@dataclass
class HidBinding:
    report_id: int | None     # report[0] when the device uses numbered reports, else None
    byte_offset: int          # button: byte holding the bit; analog: first byte of the value
    kind: str
    bit: int | None = None    # button only
    width: int = 1            # analog only: 1 or 2 bytes
    big_endian: bool = False  # analog 2-byte only
    raw_min: int = 0          # absolute only: learned travel range
    raw_max: int = 255
    wrap: int = 256           # encoder only: counter modulus
    # 1-byte values only: which bits of the byte hold the value. Some controllers pack a
    # 4-bit encoder counter (e.g. a browse knob) into half a byte next to other bits.
    mask: int = 0xFF
    shift: int = 0

    def raw_value(self, report: bytes) -> int | None:
        end = self.byte_offset + (self.width if self.kind != KIND_BUTTON else 1)
        if end > len(report):
            return None
        if self.kind == KIND_BUTTON:
            return (report[self.byte_offset] >> self.bit) & 1
        if self.width == 1:
            return (report[self.byte_offset] & self.mask) >> self.shift
        lo, hi = report[self.byte_offset], report[self.byte_offset + 1]
        return (lo << 8 | hi) if self.big_endian else (hi << 8 | lo)

    def matches(self, report: bytes) -> bool:
        return self.report_id is None or (len(report) > 0 and report[0] == self.report_id)

    def describe(self) -> str:
        rid = f"r{self.report_id:02X} " if self.report_id is not None else ""
        if self.kind == KIND_BUTTON:
            return f"{rid}byte {self.byte_offset} bit {self.bit}"
        span = f"byte {self.byte_offset}" if self.width == 1 else f"bytes {self.byte_offset}-{self.byte_offset + 1}"
        return f"{rid}{span}" + (f" ({self.raw_min}-{self.raw_max})" if self.kind == KIND_ABSOLUTE else " (jog)")


def normalize_absolute(binding: HidBinding, raw: int, action: Action) -> float:
    span = max(1, binding.raw_max - binding.raw_min)
    n = min(1.0, max(0.0, (raw - binding.raw_min) / span))
    return n * 2 - 1 if ACTION_CC_MODE.get(action) == CC_MODE_BIPOLAR else n


def encoder_steps(binding: HidBinding, prev: int, raw: int) -> int:
    """Wrap-aware signed counter delta in raw ticks."""
    delta = raw - prev
    half = binding.wrap // 2
    if delta > half:
        delta -= binding.wrap
    elif delta < -half:
        delta += binding.wrap
    return delta


def encoder_delta(binding: HidBinding, prev: int, raw: int) -> float:
    """Wrap-aware counter delta, scaled to seconds of travel (see JOG_SECONDS_PER_REV)."""
    return encoder_steps(binding, prev, raw) / binding.wrap * JOG_SECONDS_PER_REV


def jitter_threshold(binding: HidBinding) -> int:
    """Smallest raw change an absolute control must make to count as a move. Hi-res
    (10-16 bit) faders flicker by a few counts while untouched; without this, a
    resting tempo fader kept nudging the BPM. ~0.17% of travel, never under 1 count."""
    return max(1, (binding.raw_max - binding.raw_min) // 600)


@dataclass
class HidMapping:
    name: str
    bindings: dict[str, HidBinding] = field(default_factory=dict)
    # Enough to find the same physical interface again after a reconnect: the OS device
    # path embeds a per-plug instance id, so it is not stable across reconnects.
    vendor_id: int = 0
    product_id: int = 0
    interface_number: int = -1
    usage_page: int = 0
    # target -> calibration dict (controllers/calibration.py), from Controller Setup's
    # step-by-step capture. Absent = use the binding's learned raw_min..raw_max as is.
    calibrations: dict[str, dict] = field(default_factory=dict)

    def binding_for_target(self, target: str) -> HidBinding | None:
        return self.bindings.get(target)

    def set_binding(self, target: str, binding: HidBinding):
        # One physical control drives one target: drop any other target that learned
        # the exact same bit/bytes, same as MIDI Learn re-binding a note elsewhere.
        for other, b in list(self.bindings.items()):
            if other != target and (b.report_id, b.byte_offset, b.bit) == (binding.report_id, binding.byte_offset, binding.bit):
                del self.bindings[other]
        self.bindings[target] = binding

    def remove_binding(self, target: str):
        self.bindings.pop(target, None)
        self.calibrations.pop(target, None)

    def to_dict(self) -> dict:
        return {
            "name": self.name, "vendor_id": self.vendor_id, "product_id": self.product_id,
            "interface_number": self.interface_number, "usage_page": self.usage_page,
            "bindings": {t: asdict(b) for t, b in self.bindings.items()},
            "calibrations": dict(self.calibrations),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "HidMapping":
        return cls(
            name=d.get("name", "HID Controller"),
            bindings={t: HidBinding(**{k: v for k, v in b.items() if k in _BINDING_FIELDS})
                      for t, b in d.get("bindings", {}).items() if is_valid_target(t)},
            vendor_id=d.get("vendor_id", 0), product_id=d.get("product_id", 0),
            interface_number=d.get("interface_number", -1), usage_page=d.get("usage_page", 0),
            calibrations=dict(d.get("calibrations", {})),
        )


_BINDING_FIELDS = frozenset(f.name for f in fields(HidBinding))


class NoiseProfile:
    """Bytes that change while nobody is touching the controller (counters, timestamps,
    sensor jitter) and must be ignored when learning. Built from a few seconds of idle
    reports at the start of calibration."""

    def __init__(self):
        self._first: dict[int | None, bytes] = {}
        self.last: dict[int, bytes] = {}   # most recent idle report per report id
        self.noisy: dict[int | None, set[int]] = {}
        self.report_ids_seen: set[int] = set()
        self.samples = 0

    def feed(self, report: bytes):
        if not report:
            return
        self.samples += 1
        self.report_ids_seen.add(report[0])
        key = report[0]
        self.last[key] = report
        first = self._first.setdefault(key, report)
        noisy = self.noisy.setdefault(key, set())
        for i in range(1, min(len(first), len(report))):
            if report[i] != first[i]:
                noisy.add(i)

    @property
    def numbered_reports(self) -> bool:
        # Numbered-report devices put a small fixed set of ids in byte 0; for unnumbered
        # ones byte 0 is ordinary data. A handful of distinct values means "ids".
        return 0 < len(self.report_ids_seen) <= 4

    def is_noisy(self, report_id: int, byte: int) -> bool:
        return byte in self.noisy.get(report_id, ())


class HidLearner:
    """Watches reports after the user picked a control and works out where it lives.

    Buttons complete automatically once a single bit has gone 0->1 and stayed set for a
    few reports. Knobs/faders/jogs are "move it through its full travel, then confirm":
    the busiest non-noise byte is the value, and a neighbouring byte that also moved
    (with only a few distinct values) is its high byte - that is how 10/12/14-bit
    controls show up in 8-bit reports."""

    _MAX_HISTORY = 20000  # reports kept per id while sweeping a knob/fader

    def __init__(self, target: str, noise: NoiseProfile, baseline: dict[int, bytes] | None = None,
                 latest: bytes | None = None):
        """`baseline`: the last report per report id seen *before* learning started
        (`latest`: the single most recent one, used for unnumbered-report devices).
        It must not be the first report after the user clicked the control - on a
        controller that only reports changes, that first report IS the press/move."""
        self.target = target
        self.kind = kind_for_target(target)
        self.noise = noise
        # Some controllers only send a report when something changes, so the idle step
        # may have seen nothing at all. Numbered reports are the norm for DJ HID gear
        # (the S2 MK3 is), so assume that rather than misreading every report-id byte
        # as a moving control.
        self.numbered = noise.numbered_reports if noise.samples else True
        if self.numbered:
            self._baseline: dict[int | None, bytes] = dict(baseline or noise.last)
        else:
            self._baseline = {None: latest} if latest is not None else {}
        self._adopted: set[int | None] = set()
        self._held: dict[tuple, int] = {}
        self._byte_values: dict[tuple, set[int]] = {}
        self._history: dict[int | None, list[bytes]] = {}
        self._stats: dict[tuple, list] = {}   # (report_id, byte) -> [distinct values, min, max]
        self.result: HidBinding | None = None

    def _key(self, report: bytes) -> int | None:
        return report[0] if self.numbered else None

    def _data_start(self) -> int:
        return 1 if self.numbered else 0

    def _base_for(self, key, report: bytes) -> bytes:
        # Nothing seen for this report id before learning started: adopt this first
        # report. On a change-only controller it may itself be the press - handled in
        # _feed_button by also accepting that bit being released.
        if key not in self._baseline:
            self._baseline[key] = report
            self._adopted.add(key)
        return self._baseline[key]

    def feed(self, report: bytes) -> bool:
        """Returns True once a button binding has been decided."""
        if not report or self.result is not None:
            return self.result is not None
        key = self._key(report)
        base = self._base_for(key, report)
        start = self._data_start()
        if self.kind == KIND_BUTTON:
            return self._feed_button(report, base, key, start)
        history = self._history.get(key)
        if history is None:
            history = self._history[key] = []
            self._update_stats(key, base, start)
        if len(history) < self._MAX_HISTORY:
            history.append(report)
        self._update_stats(key, report, start)
        return False

    def _update_stats(self, key, report: bytes, start: int):
        # Incremental per-byte distinct values / range, so the UI can poll progress
        # every 100ms without rescanning the whole history.
        for i in range(start, len(report)):
            if key is not None and self.noise.is_noisy(key, i):
                continue
            s = self._stats.get((key, i))
            if s is None:
                self._stats[(key, i)] = [{report[i]}, report[i], report[i]]
            else:
                s[0].add(report[i])
                s[1] = min(s[1], report[i])
                s[2] = max(s[2], report[i])

    def _feed_button(self, report: bytes, base: bytes, key, start: int) -> bool:
        for i in range(start, min(len(base), len(report))):
            if key is not None and self.noise.is_noisy(key, i):
                continue
            seen = self._byte_values.setdefault((key, i), {base[i]})
            seen.add(report[i])
            # A real button toggles exactly one bit and nothing else in its byte, and
            # the byte only ever shows two values (idle / pressed). A counter the idle
            # step missed shows a new value on nearly every report and never lands on
            # "baseline with exactly one bit changed" twice in a row - those two checks
            # are what keep it from being mistaken for a button.
            clean_toggle = len(seen) <= 2
            if key in self._adopted:
                # No report was seen before learning, so the adopted first one may
                # itself have been the press (change-only controllers); accept its
                # exact single-bit release.
                fell = base[i] & ~report[i]
                if clean_toggle and fell and fell & (fell - 1) == 0 and report[i] == base[i] & ~fell:
                    return self._accept_button(key, i, fell.bit_length() - 1)
            rose = report[i] & ~base[i]
            for bit in range(8):
                slot = (key, i, bit)
                if rose >> bit & 1:
                    self._held[slot] = self._held.get(slot, 0) + 1
                    # Held down across several reports (continuously-reporting devices).
                    if self._held[slot] >= _BUTTON_HOLD_REPORTS and clean_toggle:
                        return self._accept_button(key, i, bit)
                elif slot in self._held:
                    # Released: change-only controllers send a single report while the
                    # button is held, so a clean press+release back to idle counts too.
                    del self._held[slot]
                    if clean_toggle and report[i] == base[i]:
                        return self._accept_button(key, i, bit)
        return False

    def _accept_button(self, key, byte: int, bit: int) -> bool:
        self.result = HidBinding(report_id=key, byte_offset=byte, kind=KIND_BUTTON, bit=bit)
        return True

    def _locate(self) -> tuple[int | None, int, int, bool] | None:
        """(report_id, first byte, width, big_endian) of the control that moved most."""
        moving = {k: s for k, s in self._stats.items() if len(s[0]) > 1}
        if not moving:
            return None
        key, byte = max(moving, key=lambda k: (len(moving[k][0]), moving[k][2] - moving[k][1]))
        # A neighbouring byte that moved through only a few values is the high byte of
        # a 10-16 bit value (how most DJ controllers report faders, knobs and jogs).
        hi_le, hi_be = moving.get((key, byte + 1)), moving.get((key, byte - 1))
        if hi_le and len(hi_le[0]) <= 64:
            return key, byte, 2, False
        if hi_be and len(hi_be[0]) <= 64:
            return key, byte - 1, 2, True
        return key, byte, 1, False

    def finish(self) -> HidBinding | None:
        """For knobs/faders/jog: decide from everything seen so far."""
        if self.kind == KIND_BUTTON:
            return self.result
        located = self._locate()
        if located is None:
            return None
        key, offset, width, big_endian = located
        binding = HidBinding(report_id=key, byte_offset=offset, kind=self.kind, width=width, big_endian=big_endian)
        # Combined values read from whole reports, so a low byte is always paired with
        # the high byte from the same report.
        values = [binding.raw_value(r) for r in [self._baseline[key], *self._history[key]]]
        values = [v for v in values if v is not None]
        if self.kind == KIND_ABSOLUTE:
            binding.raw_min, binding.raw_max = min(values), max(values)
        elif width == 1 and parse_target(self.target)[1] in STEP_ACTIONS and self._nibble(values):
            # Browse knobs are usually a 4-bit counter sharing a byte with button bits
            # (Native Instruments gear does this) - only the moving nibble is the value.
            binding.mask, binding.shift = self._nibble(values)
            binding.wrap = 16
        else:
            binding.wrap = 256 if width == 1 else 1 << max(8, max(values).bit_length())
        self.result = binding
        return binding

    @staticmethod
    def _nibble(values: list[int]) -> tuple[int, int] | None:
        """(mask, shift) when only one half of the byte moved, else None."""
        lows, highs = {v & 0x0F for v in values}, {v >> 4 for v in values}
        if len(highs) == 1 and len(lows) > 1:
            return 0x0F, 0
        if len(lows) == 1 and len(highs) > 1:
            return 0xF0, 4
        return None

    def progress_text(self) -> str:
        if self.kind == KIND_BUTTON:
            return "Press the button on the controller"
        located = self._locate()
        if located is None:
            return "Move the control through its full range"
        key, offset, width, _ = located
        where = f"byte {offset}" if width == 1 else f"bytes {offset}-{offset + 1}"
        if self.kind == KIND_ENCODER:
            return f"Detected {where} - turn it a bit more, then Confirm"
        return f"Detected {where} - move it end to end, then Confirm"
