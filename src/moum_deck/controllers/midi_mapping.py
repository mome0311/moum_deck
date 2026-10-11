"""Generic MIDI controller mapping (F-01/F-02, and the "don't assume it's a DDJ-400"
requirement): turns (channel, note/cc) pairs into app actions, keyed purely by the raw
numbers actually seen on the wire - not by any fixed per-device channel/note layout.

A real controller's layout is discovered one of two ways:
- **Known device**: a name substring in `KNOWN_DEVICE_MAPPINGS` (Pioneer DDJ-400 and
  DDJ-FLX4) ships a default mapping taken from the vendor's published MIDI message
  list (see `_pioneer_ddj_mapping()` for the sources and what still needs a check on
  real hardware).
- **Anything else**: starts with an empty mapping. The user fills it in via
  Controller Setup (`ui/controller_setup_dialog.py`) by clicking each control on the
  2D layout and pressing/moving it on the hardware - the only way to support a
  controller nobody has pre-mapped, since there is no universal MIDI layout standard
  across DJ hardware vendors.

Learned/edited mappings are persisted in AppSettings keyed by MIDI port name, so a
controller is auto-recognized (by name) and its mapping restored automatically the next
time it's plugged in.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field

from .actions import Action

# How a CC's 0-127 value becomes a ControllerEvent.value, per target action.
CC_MODE_BIPOLAR = "bipolar"        # 0..127 -> -1.0..+1.0 (EQ, filter, tempo fader, crossfader)
CC_MODE_UNIPOLAR = "unipolar"      # 0..127 -> 0.0..1.0 (volume, gain, headphone knobs)
CC_MODE_RELATIVE64 = "relative64"  # 0..127 -> -1.0..+1.0 centered at 64 (relative jog encoders)
CC_MODE_TRIGGER = "trigger"        # fires once when value > 0 (a button wired to a CC)

ACTION_CC_MODE: dict[Action, str] = {
    Action.TEMPO_FADER: CC_MODE_BIPOLAR,
    Action.EQ_HIGH: CC_MODE_BIPOLAR,
    Action.EQ_MID: CC_MODE_BIPOLAR,
    Action.EQ_LOW: CC_MODE_BIPOLAR,
    Action.FILTER: CC_MODE_BIPOLAR,
    Action.CROSSFADER: CC_MODE_BIPOLAR,
    Action.TRIM_GAIN: CC_MODE_UNIPOLAR,
    Action.CHANNEL_VOLUME: CC_MODE_UNIPOLAR,
    Action.HEADPHONE_VOLUME: CC_MODE_UNIPOLAR,
    Action.HEADPHONE_MIX: CC_MODE_UNIPOLAR,
    Action.MASTER_VOLUME: CC_MODE_UNIPOLAR,
    Action.JOG_MOVE: CC_MODE_RELATIVE64,
    Action.BROWSE: CC_MODE_RELATIVE64,
    Action.LOOP_SIZE: CC_MODE_RELATIVE64,
    Action.MOVE: CC_MODE_RELATIVE64,
    Action.LOOP_ACTIVATE: CC_MODE_TRIGGER,
    Action.RELOOP: CC_MODE_TRIGGER,
    Action.QUANTIZE_ALL: CC_MODE_TRIGGER,
    Action.PFL_TOGGLE: CC_MODE_TRIGGER,
    Action.BROWSE_PRESS: CC_MODE_TRIGGER,
    Action.LOAD: CC_MODE_TRIGGER,
    Action.ADD_TO_PLAYLIST: CC_MODE_TRIGGER,
}

GLOBAL_SLOT = "G"  # deck-independent targets (crossfader, headphone bus)

# (action name, fixed payload-or-None) learnable per deck slot (0 and 1)
PER_DECK_ACTIONS: list[tuple[str, int | None]] = [
    ("PLAY_PAUSE", None), ("CUE", None), ("SYNC", None), ("KEYLOCK_TOGGLE", None),
    ("QUANTIZE_TOGGLE", None), ("BPM_TAP", None),
    ("JOG_TOUCH", None), ("JOG_MOVE", None), ("TEMPO_FADER", None),
    ("EQ_HIGH", None), ("EQ_MID", None), ("EQ_LOW", None), ("FILTER", None),
    ("TRIM_GAIN", None), ("CHANNEL_VOLUME", None), ("PFL_TOGGLE", None),
    ("LOOP_IN", None), ("LOOP_OUT", None), ("PAD_MODE_HOTCUE", None),
    ("PAD_MODE_LOOP", None), ("PAD_MODE_BEATJUMP", None), ("LOAD", None), ("ADD_TO_PLAYLIST", None), ("SHIFT", None), ("GRID_MODE", None),
    ("BROWSE", None), ("LOOP_SIZE", None), ("LOOP_ACTIVATE", None), ("MOVE", None), ("RELOOP", None),
] + [("PAD_PRESS", i) for i in range(8)]

# deck-independent learnable targets (one controller, one crossfader/headphone bus)
GLOBAL_ACTIONS: list[tuple[str, int | None]] = [
    ("CROSSFADER", None), ("HEADPHONE_VOLUME", None), ("HEADPHONE_MIX", None),
    ("BROWSE", None), ("BROWSE_PRESS", None), ("QUANTIZE_ALL", None), ("MASTER_VOLUME", None),
] + [("FX_SELECT", i) for i in range(4)]


# Labelled relative to this one controller ("its 1st deck", "its 2nd deck") rather than
# a global A/B/C/D letter: a MIDI mapping is learned once and reused across reconnects,
# but which physical slot (and therefore which global deck letters) a controller lands
# in depends on connection order, so the mapping itself can't bake in a global letter.
_RELATIVE_DECK_LABELS = {"0": "1", "1": "2"}


def make_target(slot: str, action_name: str, payload: int | None) -> str:
    return f"{slot}:{action_name}:{payload}" if payload is not None else f"{slot}:{action_name}"


def all_targets() -> list[str]:
    targets = []
    for slot in (0, 1):
        for action_name, payload in PER_DECK_ACTIONS:
            targets.append(make_target(str(slot), action_name, payload))
    for action_name, payload in GLOBAL_ACTIONS:
        targets.append(make_target(GLOBAL_SLOT, action_name, payload))
    return targets


def target_label(target: str) -> str:
    slot, action_name, *rest = target.split(":")
    label = action_name.replace("_", " ").title()
    if rest:
        if action_name == "PAD_PRESS":
            label = f"Pad {int(rest[0]) + 1}"
        else:
            label = f"{label} {rest[0]}"
    if slot == GLOBAL_SLOT:
        return label
    return f"Deck {_RELATIVE_DECK_LABELS.get(slot, slot)}: {label}"


def parse_target(target: str) -> tuple[int, Action, float]:
    """'0:PAD_PRESS:3' -> (0, Action.PAD_PRESS, 3.0). 'G:CROSSFADER' -> (0, Action.CROSSFADER, 0.0)
    (global targets carry deck_slot=0, which ControllerSession ignores for that action)."""
    slot_str, action_name, *rest = target.split(":")
    slot = 0 if slot_str == GLOBAL_SLOT else int(slot_str)
    payload = float(rest[0]) if rest else 0.0
    return slot, Action[action_name], payload


def is_valid_target(target) -> bool:
    """False for a target whose action no longer exists (a mapping saved by another
    version) or that is otherwise unparseable - such entries are skipped on load."""
    try:
        parse_target(target)
    except (KeyError, ValueError, TypeError, AttributeError):
        return False
    return True


@dataclass
class MidiMapping:
    name: str
    # (channel, note) -> target string, (channel, cc) -> target string
    note_map: dict[tuple[int, int], str] = field(default_factory=dict)
    cc_map: dict[tuple[int, int], str] = field(default_factory=dict)
    # LED feedback notes, keyed the same way learned bindings would be found for these
    # three actions (channel, note); None means "no LED feedback configured".
    led_play: dict[int, tuple[int, int]] = field(default_factory=dict)   # deck_slot -> (channel, note)
    led_cue: dict[int, tuple[int, int]] = field(default_factory=dict)
    led_keylock: dict[int, tuple[int, int]] = field(default_factory=dict)
    led_pad_base: dict[int, tuple[int, int]] = field(default_factory=dict)  # deck_slot -> (channel, first_pad_note)
    # target -> calibration dict (controllers/calibration.py) from Controller Setup
    calibrations: dict[str, dict] = field(default_factory=dict)
    # ---- optional extras (built-in Pioneer mappings; empty for a learned mapping) ----
    led_sync: dict[int, tuple[int, int]] = field(default_factory=dict)   # deck_slot -> (channel, note)
    led_pfl: dict[int, tuple[int, int]] = field(default_factory=dict)    # headphone CUE button
    led_loop: dict[int, tuple[int, int]] = field(default_factory=dict)   # lit while a loop runs
    # deck_slot -> {pad mode action name: (channel, note)}: the pad mode buttons, the
    # active mode's button lit (the controller does not light them by itself)
    led_pad_mode: dict[int, dict[str, tuple[int, int]]] = field(default_factory=dict)
    # deck_slot -> {pad mode action name: [(channel, first_pad_note), ...]}: pad LEDs per
    # pad mode, one entry per layer (plain + SHIFT layer). Overrides led_pad_base.
    led_pad_layers: dict[int, dict[str, list[tuple[int, int]]]] = field(default_factory=dict)
    pad_dim_velocity: int = 0          # LED velocity for a dimmed pad (0 = dim pads stay dark)
    led_fx: dict[int, tuple[int, int]] = field(default_factory=dict)     # FX index -> (channel, note)
    vu_cc: dict[int, tuple[int, int]] = field(default_factory=dict)      # deck_slot -> (channel, cc), 0-127
    # 14-bit controls: (channel, LSB cc) -> (channel, MSB cc). The MSB is held until its
    # LSB arrives and the pair is applied as one 0..16383 value (see midi_driver).
    cc_lsb: dict[tuple[int, int], tuple[int, int]] = field(default_factory=dict)
    # (channel, note) of a pad -> the pad mode action name the controller is in when it
    # sends that note (its pads send a different note range per mode): the app's pad mode
    # follows the hardware's even if a mode button press was missed.
    pad_note_modes: dict[tuple[int, int], str] = field(default_factory=dict)
    init_sysex: list[int] = field(default_factory=list)   # sent once when the output opens

    def binding_for_target(self, target: str) -> tuple[int, int] | None:
        for key, t in self.note_map.items():
            if t == target:
                return key
        for key, t in self.cc_map.items():
            if t == target:
                return key
        return None

    def remove_binding(self, target: str):
        self.note_map = {k: v for k, v in self.note_map.items() if v != target}
        self.cc_map = {k: v for k, v in self.cc_map.items() if v != target}
        self.calibrations.pop(target, None)

    def set_note_binding(self, channel: int, note: int, target: str):
        key = (channel, note)
        self.note_map = {k: v for k, v in self.note_map.items() if v != target and k != key}
        self.cc_map = {k: v for k, v in self.cc_map.items() if v != target}
        self.note_map[key] = target

    def set_cc_binding(self, channel: int, control: int, target: str):
        key = (channel, control)
        self.cc_map = {k: v for k, v in self.cc_map.items() if v != target and k != key}
        self.note_map = {k: v for k, v in self.note_map.items() if v != target}
        self.cc_map[key] = target

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "note_map": {f"{c}:{n}": t for (c, n), t in self.note_map.items()},
            "cc_map": {f"{c}:{n}": t for (c, n), t in self.cc_map.items()},
            "led_play": {str(s): list(v) for s, v in self.led_play.items()},
            "led_cue": {str(s): list(v) for s, v in self.led_cue.items()},
            "led_keylock": {str(s): list(v) for s, v in self.led_keylock.items()},
            "led_pad_base": {str(s): list(v) for s, v in self.led_pad_base.items()},
            "calibrations": dict(self.calibrations),
            "led_sync": {str(s): list(v) for s, v in self.led_sync.items()},
            "led_pfl": {str(s): list(v) for s, v in self.led_pfl.items()},
            "led_loop": {str(s): list(v) for s, v in self.led_loop.items()},
            "led_pad_mode": {str(s): {m: list(v) for m, v in modes.items()} for s, modes in self.led_pad_mode.items()},
            "led_pad_layers": {str(s): {m: [list(b) for b in bases] for m, bases in modes.items()}
                               for s, modes in self.led_pad_layers.items()},
            "pad_dim_velocity": self.pad_dim_velocity,
            "led_fx": {str(i): list(v) for i, v in self.led_fx.items()},
            "vu_cc": {str(s): list(v) for s, v in self.vu_cc.items()},
            "cc_lsb": {f"{c}:{n}": list(v) for (c, n), v in self.cc_lsb.items()},
            "pad_note_modes": {f"{c}:{n}": m for (c, n), m in self.pad_note_modes.items()},
            "init_sysex": list(self.init_sysex),
        }

    def fill_missing_from(self, default: "MidiMapping"):
        """Take the LED / 14-bit / pad-mode extras of a built-in default for whatever this
        (saved, possibly older) mapping does not have yet - the bindings themselves are the
        user's and are left alone."""
        for name in ("led_play", "led_cue", "led_keylock", "led_pad_base", "led_sync", "led_pfl", "led_loop",
                     "led_pad_mode", "led_pad_layers", "led_fx", "vu_cc", "cc_lsb", "pad_note_modes", "init_sysex"):
            if not getattr(self, name):
                setattr(self, name, copy.deepcopy(getattr(default, name)))
        if not self.pad_dim_velocity:
            self.pad_dim_velocity = default.pad_dim_velocity

    @classmethod
    def from_dict(cls, d: dict) -> "MidiMapping":
        def parse_key(s: str) -> tuple[int, int]:
            a, b = s.split(":")
            return int(a), int(b)

        return cls(
            name=d.get("name", "MIDI Controller"),
            note_map={parse_key(k): v for k, v in d.get("note_map", {}).items() if is_valid_target(v)},
            cc_map={parse_key(k): v for k, v in d.get("cc_map", {}).items() if is_valid_target(v)},
            led_play={int(s): tuple(v) for s, v in d.get("led_play", {}).items()},
            led_cue={int(s): tuple(v) for s, v in d.get("led_cue", {}).items()},
            led_keylock={int(s): tuple(v) for s, v in d.get("led_keylock", {}).items()},
            led_pad_base={int(s): tuple(v) for s, v in d.get("led_pad_base", {}).items()},
            calibrations=dict(d.get("calibrations", {})),
            led_sync={int(s): tuple(v) for s, v in d.get("led_sync", {}).items()},
            led_pfl={int(s): tuple(v) for s, v in d.get("led_pfl", {}).items()},
            led_loop={int(s): tuple(v) for s, v in d.get("led_loop", {}).items()},
            led_pad_mode={int(s): {m: tuple(v) for m, v in modes.items()}
                          for s, modes in d.get("led_pad_mode", {}).items()},
            led_pad_layers={int(s): {m: [tuple(b) for b in bases] for m, bases in modes.items()}
                            for s, modes in d.get("led_pad_layers", {}).items()},
            pad_dim_velocity=int(d.get("pad_dim_velocity", 0) or 0),
            led_fx={int(i): tuple(v) for i, v in d.get("led_fx", {}).items()},
            vu_cc={int(s): tuple(v) for s, v in d.get("vu_cc", {}).items()},
            cc_lsb={parse_key(k): tuple(v) for k, v in d.get("cc_lsb", {}).items()},
            pad_note_modes={parse_key(k): m for k, m in d.get("pad_note_modes", {}).items()},
            init_sysex=[int(b) for b in d.get("init_sysex", [])],
        )


# ---- Pioneer DDJ-400 / DDJ-FLX4 ---------------------------------------------------------
# Numbers from AlphaTheta's "DDJ-400 List of MIDI messages" (version 1.00,
# https://downloads.support.alphatheta.com/software_info/dj-controllers/DDJ-400/DDJ-400_MIDI_Message_List_E1.pdf).
# The DDJ-FLX4 is its successor with the same layout and the same MIDI scheme; its own
# list (https://www.pioneerdj.com/-/media/pioneerdj/software-info/controller/ddj-flx4/
# ddj-flx4_midi_message_list_j1.pdf) could not be downloaded when this was written, so
# the FLX4 numbers were cross-checked against the Mixxx DDJ-FLX4 mapping
# (res/controllers/Pioneer-DDJ-FLX4.midi.xml, GPL-2.0-or-later - only the numbers were
# compared, no code was taken) and the DDJ-FLX4 operating instructions. See README_ja.md
# "DDJ-400 / DDJ-FLX4".
#
# MIDI channels below are 0-indexed (status byte low nibble): deck 1 = 0, deck 2 = 1,
# BEAT FX = 4, browser / mixer = 6, deck 1 pads = 7 (with SHIFT 8), deck 2 pads = 9
# (with SHIFT 10). Buttons: note on, 0x7F pressed / 0x00 released; LEDs: the same note
# sent back (0x7F on, 0x00 off). Faders and knobs are 14-bit (MSB cc, LSB cc + 0x20).
# Jog: relative, 0x41.. clockwise / ..0x3F counter-clockwise. Browse: 1.. clockwise,
# 127.. counter-clockwise (two's complement).
_DDJ_DECK_CH = (0, 1)
_DDJ_FX_CH = 4
_DDJ_MIXER_CH = 6
_DDJ_PAD_CH = ((7, 8), (9, 10))       # per deck: (pads, pads with SHIFT held)
# first pad note of each pad mode the app has (the pads send another range per mode)
_DDJ_PAD_MODE_BASE = {"PAD_MODE_HOTCUE": 0x00, "PAD_MODE_LOOP": 0x60, "PAD_MODE_BEATJUMP": 0x20}
# the pad mode buttons (HOT CUE, BEAT LOOP, BEAT JUMP)
_DDJ_PAD_MODE_BUTTON = {"PAD_MODE_HOTCUE": 0x1B, "PAD_MODE_LOOP": 0x6D, "PAD_MODE_BEATJUMP": 0x20}
# DDJ-FLX4: asks the controller to report every fader / knob position (it is also the
# keep-alive rekordbox sends) - from the Mixxx DDJ-FLX4 script, noted there as reverse
# engineered; not in the vendor list.
_FLX4_INIT_SYSEX = [0xF0, 0x00, 0x40, 0x05, 0x00, 0x00, 0x04, 0x05, 0x00, 0x50, 0x02, 0xF7]


def _pioneer_ddj_mapping(model: str) -> MidiMapping:
    """Built-in default for the Pioneer DDJ-400 ("DDJ-400") or DDJ-FLX4 ("DDJ-FLX4"), so
    either works out of the box without MIDI Learn. Both use the same MIDI scheme; the
    differences are noted inline."""
    flx4 = model == "DDJ-FLX4"
    m = MidiMapping(name=f"{model} (built-in default)")

    def note(ch, num, slot, action, payload=None):
        m.note_map[(ch, num)] = make_target(str(slot), action, payload)

    def cc(ch, num, slot, action, lsb=None):
        m.cc_map[(ch, num)] = make_target(str(slot), action, None)
        if lsb is not None:
            m.cc_lsb[(ch, lsb)] = (ch, num)

    for slot, ch in enumerate(_DDJ_DECK_CH):
        note(ch, 0x0B, slot, "PLAY_PAUSE")
        note(ch, 0x0C, slot, "CUE")
        note(ch, 0x58, slot, "SYNC")
        note(ch, 0x60, slot, "PITCH_RANGE_CYCLE")      # SHIFT + BEAT SYNC: tempo range
        note(ch, 0x3F, slot, "SHIFT")
        note(ch, 0x36, slot, "JOG_TOUCH")              # jog top touched
        note(ch, 0x67, slot, "JOG_TOUCH")              # ... with SHIFT held
        note(ch, 0x10, slot, "LOOP_IN")
        note(ch, 0x11, slot, "LOOP_OUT")
        note(ch, 0x4C, slot, "LOOP_HALVE")             # SHIFT + LOOP IN
        note(ch, 0x4E, slot, "LOOP_DOUBLE")            # SHIFT + LOOP OUT
        note(ch, 0x51, slot, "LOOP_HALVE")             # CUE/LOOP CALL <  (halves a running loop)
        note(ch, 0x53, slot, "LOOP_DOUBLE")            # CUE/LOOP CALL >  (doubles it)
        if flx4:
            note(ch, 0x4D, slot, "LOOP_ACTIVATE")      # 4 BEAT/EXIT: 4-beat loop / leave it
        else:
            note(ch, 0x4D, slot, "RELOOP")             # RELOOP/EXIT
            note(ch, 0x14, slot, "LOOP_ACTIVATE")      # LOOP IN long press = 4BEAT
        note(ch, 0x54, slot, "PFL_TOGGLE")             # headphones CUE (channel)
        note(ch, 0x68, slot, "BPM_TAP")                # SHIFT + headphones CUE = tap tempo
        for mode, button in _DDJ_PAD_MODE_BUTTON.items():
            note(ch, button, slot, mode)

        cc(ch, 0x00, slot, "TEMPO_FADER", lsb=0x20)
        cc(ch, 0x13, slot, "CHANNEL_VOLUME", lsb=0x33)
        cc(ch, 0x04, slot, "TRIM_GAIN", lsb=0x24)
        cc(ch, 0x07, slot, "EQ_HIGH", lsb=0x27)
        cc(ch, 0x0B, slot, "EQ_MID", lsb=0x2B)
        cc(ch, 0x0F, slot, "EQ_LOW", lsb=0x2F)
        cc(ch, 0x21, slot, "JOG_MOVE")                 # jog side (outer ring)
        cc(ch, 0x22, slot, "JOG_MOVE")                 # jog top, vinyl mode on
        cc(ch, 0x23, slot, "JOG_MOVE")                 # jog top, vinyl mode off
        cc(ch, 0x29, slot, "JOG_MOVE")                 # SHIFT + jog top (fast search)

        pad_ch, shift_pad_ch = _DDJ_PAD_CH[slot]
        for mode, base in _DDJ_PAD_MODE_BASE.items():
            for layer_ch in (pad_ch, shift_pad_ch):    # SHIFT + pad lands on its own channel
                for pad in range(8):
                    note(layer_ch, base + pad, slot, "PAD_PRESS", pad)
                    m.pad_note_modes[(layer_ch, base + pad)] = mode

        m.led_play[slot] = (ch, 0x0B)
        m.led_cue[slot] = (ch, 0x0C)
        m.led_sync[slot] = (ch, 0x58)
        m.led_pfl[slot] = (ch, 0x54)
        m.led_loop[slot] = (ch, 0x4D)
        m.led_pad_mode[slot] = {mode: (ch, button) for mode, button in _DDJ_PAD_MODE_BUTTON.items()}
        m.led_pad_base[slot] = (pad_ch, 0x00)
        m.led_pad_layers[slot] = {mode: [(pad_ch, base), (shift_pad_ch, base)]
                                  for mode, base in _DDJ_PAD_MODE_BASE.items()}
        m.vu_cc[slot] = (ch, 0x02)                     # channel level meter (MIDI out only)

    mx = _DDJ_MIXER_CH
    cc(mx, 0x17, 0, "FILTER", lsb=0x37)                # CFX / FILTER knob, channel 1
    cc(mx, 0x18, 1, "FILTER", lsb=0x38)                # ... channel 2
    cc(mx, 0x1F, GLOBAL_SLOT, "CROSSFADER", lsb=0x3F)
    cc(mx, 0x0C, GLOBAL_SLOT, "HEADPHONE_MIX", lsb=0x2C)
    cc(mx, 0x40, GLOBAL_SLOT, "BROWSE")                # rotary selector turn
    note(mx, 0x41, GLOBAL_SLOT, "BROWSE_PRESS")        # rotary selector press
    note(mx, 0x42, GLOBAL_SLOT, "BROWSE_PRESS")        # ... with SHIFT (session: add to playlist)
    note(mx, 0x46, 0, "LOAD")
    note(mx, 0x47, 1, "LOAD")
    note(mx, 0x68, 0, "ADD_TO_PLAYLIST")               # SHIFT + LOAD (deck 1)
    note(mx, 0x7A, 1, "ADD_TO_PLAYLIST")               # SHIFT + LOAD (deck 2)
    # MASTER LEVEL (cc 0x08) and HEADPHONES LEVEL (cc 0x0D) are left unbound on purpose:
    # they already set the controller's own analog output level, so applying them again
    # in software would attenuate twice. They can still be learned in Controller Setup.

    # BEAT FX ON/OFF -> the first master effect (Echo) on / off; the app has no
    # beat-FX selection, so SELECT / LEVEL/DEPTH / CH SELECT stay unbound.
    note(_DDJ_FX_CH, 0x47, GLOBAL_SLOT, "FX_SELECT", 0)
    if flx4:
        note(_DDJ_FX_CH + 1, 0x47, GLOBAL_SLOT, "FX_SELECT", 0)   # FLX4: sent on ch 5 with CH2 selected
        m.pad_dim_velocity = 0x20          # FLX4 pads light dimly at a low velocity
        m.init_sysex = list(_FLX4_INIT_SYSEX)
    m.led_fx[0] = (_DDJ_FX_CH, 0x47)
    return m


def _ddj400_mapping() -> MidiMapping:
    return _pioneer_ddj_mapping("DDJ-400")


def _ddjflx4_mapping() -> MidiMapping:
    return _pioneer_ddj_mapping("DDJ-FLX4")


# Port-name substrings (case-insensitive) -> built-in default. Windows names the FLX4
# "DDJ-FLX4" (rtmidi adds " 0", " 1"...), macOS "DDJ-FLX4", Linux "DDJ-FLX4 MIDI 1" /
# "DDJ-FLX4:DDJ-FLX4 MIDI 1 20:0".
KNOWN_DEVICE_MAPPINGS: dict[str, MidiMapping] = {
    "DDJ-400": _ddj400_mapping(),
    "DDJ400": _ddj400_mapping(),
    "DDJ-FLX4": _ddjflx4_mapping(),
    "DDJFLX4": _ddjflx4_mapping(),
    "DDJ FLX4": _ddjflx4_mapping(),
}


def is_known_device(port_name: str) -> bool:
    low = (port_name or "").lower()
    return any(needle.lower() in low for needle in KNOWN_DEVICE_MAPPINGS)


def known_default_for_port(port_name: str) -> MidiMapping | None:
    """The built-in default for this port name, or None for an unknown device.

    A copy, not the shared module-level singleton: the caller (manager.py) hands this
    straight to a GenericMidiDriver, whose MIDI Learn mutates mapping.note_map/cc_map in
    place. Returning the singleton directly would let learning on ANY DDJ-400 permanently
    corrupt the built-in default for every future connection (see DEC-21)."""
    low = (port_name or "").lower()
    for needle, mapping in KNOWN_DEVICE_MAPPINGS.items():
        if needle.lower() in low:
            return copy.deepcopy(mapping)
    return None


def default_mapping_for_port(port_name: str) -> MidiMapping:
    return known_default_for_port(port_name) or MidiMapping(name=port_name)
