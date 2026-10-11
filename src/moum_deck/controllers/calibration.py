"""Per-control manual calibration (Controller Setup, v4 handoff "パーツ種別ごとの手順").

Binding (which bit / bytes / MIDI CC a control lives on) and calibration (what range
that control actually travels over, and how its value should be shaped) are separate:
the binding comes from learn-by-moving (hid_mapping.HidLearner / MIDI Learn), the
calibration from the step-by-step capture in Controller Setup:

| part kind | steps                       | options                                   |
|-----------|-----------------------------|-------------------------------------------|
| fader     | min -> max (-> ctr)         | dead zone at ends, direction              |
| knob      | min -> ctr -> max           | centre detent                             |
| jog       | idle -> touch -> rev        | sensitivity, direction                    |
| button    | press                       | LED test                                  |

A calibration is a plain dict (JSON-friendly, stored inside the controller's mapping in
settings.json) so drivers can apply it without importing any UI code. Everything here is
pure Python and unit-tested (tests/test_calibration.py).
"""
from __future__ import annotations

from .actions import Action
from .midi_mapping import ACTION_CC_MODE, CC_MODE_BIPOLAR, parse_target

PART_FADER = "fader"
PART_FADER_CENTRE = "fader_centre"
PART_KNOB = "knob"
PART_JOG = "jog"
PART_BUTTON = "button"
PART_ENCODER = "encoder"   # endless detented knob (library browse)

# step key -> (instruction, hint). Wording from the handoff.
STEP_TEXT = {
    "min": {
        PART_FADER: ("Move the fader all the way down", "Hold it at the bottom until the value settles."),
        PART_KNOB: ("Turn fully left", "Hold it against the end stop."),
    },
    "max": {
        PART_FADER: ("Move it all the way up", "Push firmly to the end stop."),
        PART_KNOB: ("Turn fully right", "Hold it against the end stop."),
    },
    "ctr": {
        PART_FADER: ("Set it to the centre click", "Let it rest in the centre detent."),
        PART_KNOB: ("Set to the centre click", "Let it rest in the centre detent."),
    },
    "idle": ("Leave the jog untouched", "Keep your hands off the platter."),
    "touch": ("Rest your hand on the top plate", "Touch the top without turning it."),
    "rev": ("Turn one full revolution clockwise", "Use the registration mark; ticks are counted."),
    "press": ("Press and release the control", "Any press is enough."),
    "turn": ("Turn it a few clicks clockwise", "Slowly, one click at a time."),
    # "press" is shared with buttons: the browse knob is usually also a push button
}

STEPS = {
    PART_FADER: ["min", "max"],
    PART_FADER_CENTRE: ["min", "max", "ctr"],
    PART_KNOB: ["min", "ctr", "max"],
    PART_JOG: ["idle", "touch", "rev"],
    PART_BUTTON: ["press"],
    PART_ENCODER: ["turn", "press"],
}

# option key -> (label, [(value, text), ...], default)
OPTIONS = {
    PART_FADER: [("dead_zone", "Dead zone at ends", [(0.0, "0"), (0.01, "1%"), (0.02, "2%"), (0.04, "4%")], 0.01),
                 ("reversed", "Direction", [(False, "Normal"), (True, "Reversed")], False)],
    PART_KNOB: [("detent", "Centre detent", [(0.0, "Off"), (0.01, "±1%"), (0.02, "±2%"), (0.04, "±4%")], 0.02)],
    PART_JOG: [("sensitivity", "Sensitivity", [(0.5, "Low"), (1.0, "Normal"), (2.0, "High")], 1.0),
               ("reversed", "Direction", [(False, "Normal"), (True, "Reversed")], False)],
    PART_BUTTON: [("led_test", "LED test", [(False, "Off"), (True, "On")], False)],
}
# tempo / crossfader: also snap to the exact centre near the middle click
OPTIONS[PART_FADER_CENTRE] = OPTIONS[PART_FADER] + [
    ("detent", "Centre detent", [(0.0, "Off"), (0.01, "±1%"), (0.02, "±2%"), (0.04, "±4%")], 0.01)]
OPTIONS[PART_ENCODER] = [("reversed", "Direction", [(False, "Normal"), (True, "Reversed")], False)]

# fraction of the swept range min..max must cover, else the capture is rejected
MIN_RANGE_FRACTION = 0.5

KNOB_ACTIONS = {Action.TRIM_GAIN, Action.EQ_HIGH, Action.EQ_MID, Action.EQ_LOW, Action.FILTER,
                Action.HEADPHONE_VOLUME, Action.HEADPHONE_MIX, Action.MASTER_VOLUME}
CENTRED_FADERS = {Action.TEMPO_FADER, Action.CROSSFADER}


def part_kind(target: str) -> str:
    _slot, action, _payload = parse_target(target)
    if action in (Action.JOG_MOVE, Action.JOG_TOUCH):
        return PART_JOG
    if action in (Action.BROWSE, Action.LOOP_SIZE, Action.MOVE):
        return PART_ENCODER
    if action in KNOB_ACTIONS:
        return PART_KNOB
    if action in CENTRED_FADERS:
        return PART_FADER_CENTRE
    if action is Action.CHANNEL_VOLUME:
        return PART_FADER
    return PART_BUTTON


def default_options(kind: str) -> dict:
    return {key: default for key, _label, _choices, default in OPTIONS.get(kind, [])}


class CalibrationError(ValueError):
    """A calibration that cannot be built. `template` / `params` let the UI show the message
    in its own language (the str() of the error stays the English text)."""

    def __init__(self, template: str, **params):
        super().__init__(template.format(**params) if params else template)
        self.template = template
        self.params = params


def build_calibration(kind: str, captures: dict, options: dict, full_range: tuple[int, int] | None = None) -> dict:
    """Turn captured raw values into a stored calibration. Raises CalibrationError when
    the captured end points are too close together (README: ask for a re-capture)."""
    cal = {"kind": kind, **default_options(kind), **(options or {})}
    if kind in (PART_FADER, PART_FADER_CENTRE, PART_KNOB):
        lo, hi = captures.get("min"), captures.get("max")
        if lo is None or hi is None:
            raise CalibrationError("Both end points are needed.")
        span = abs(hi - lo)
        if full_range is not None:
            ref = abs(full_range[1] - full_range[0])
            if ref > 0 and span < ref * MIN_RANGE_FRACTION:
                raise CalibrationError(
                    "The two end points are too close ({lo} and {hi}). Move the control all the way "
                    "to each end and capture again.", lo=lo, hi=hi)
        if span == 0:
            raise CalibrationError("Minimum and maximum are the same value - the control did not move.")
        cal["raw_min"], cal["raw_max"] = int(lo), int(hi)
        ctr = captures.get("ctr")
        if ctr is not None:
            if not (min(lo, hi) < ctr < max(lo, hi)):
                raise CalibrationError("The centre value is outside the captured range - capture it again.")
            cal["raw_center"] = int(ctr)
    elif kind == PART_ENCODER:
        clicks = captures.get("turn")
        if clicks is not None and clicks < 0 and not cal.get("reversed"):
            cal["reversed"] = True   # turned clockwise but counted down
    elif kind == PART_JOG:
        ticks = captures.get("rev")
        if ticks is not None:
            if abs(ticks) < 8:
                raise CalibrationError("Too few ticks counted - turn one full revolution and capture again.")
            cal["ticks_per_rev"] = int(abs(ticks))
            if ticks < 0 and not options.get("reversed"):
                # turned clockwise but the counter went down: remember the native sign
                cal["native_negative"] = True
    return cal


def calibrated_unit(cal: dict, raw: float) -> float:
    """raw -> 0..1 using the captured end points (and centre), then dead zone, direction
    and centre detent."""
    lo, hi = cal["raw_min"], cal["raw_max"]
    ctr = cal.get("raw_center")
    if ctr is not None:
        if (raw - ctr) * (lo - ctr) >= 0:   # between lo and centre
            n = 0.5 * (1 - (raw - ctr) / (lo - ctr)) if lo != ctr else 0.5
        else:
            n = 0.5 + 0.5 * (raw - ctr) / (hi - ctr) if hi != ctr else 0.5
    else:
        n = (raw - lo) / (hi - lo) if hi != lo else 0.0
    n = min(1.0, max(0.0, n))
    dz = float(cal.get("dead_zone", 0.0) or 0.0)
    if dz > 0:
        n = min(1.0, max(0.0, (n - dz) / (1 - 2 * dz)))
    if cal.get("reversed"):
        n = 1.0 - n
    detent = float(cal.get("detent", 0.0) or 0.0)
    if detent > 0 and abs(n - 0.5) <= detent:
        n = 0.5
    return n


def calibrated_value(cal: dict, raw: float, action: Action) -> float:
    n = calibrated_unit(cal, raw)
    return n * 2 - 1 if ACTION_CC_MODE.get(action) == CC_MODE_BIPOLAR else n


def shape_relative(cal: dict | None, delta: float) -> float:
    """Jog sensitivity / direction applied to an already-scaled relative delta."""
    if not cal:
        return delta
    delta *= float(cal.get("sensitivity", 1.0) or 1.0)
    if bool(cal.get("reversed")) != bool(cal.get("native_negative")):
        delta = -delta
    return delta
