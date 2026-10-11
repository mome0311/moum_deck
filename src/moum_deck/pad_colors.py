"""Pad colour scheme: one colour per pad mode (HOT CUE / LOOP / BEAT JUMP), shared by the
on-screen pads (ui/deck_widget.py) and the controller pad LEDs (controllers/led_state.py ->
s2mk3.py / midi_driver.py), so screen and hardware always match. Pure Python (no Qt, no
HID/MIDI): the settings page edits AppSettings.pad_colors and calls `apply_settings`; the
LED thread and the paint code just read `current()` - the scheme object is immutable and
swapped atomically, so no locking is needed.

Hot cues can optionally keep their classic per-cue colours (`per_cue`)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

MODE_HOTCUE, MODE_LOOP, MODE_BEATJUMP = "hotcue", "loop", "beatjump"
MODES = (MODE_HOTCUE, MODE_LOOP, MODE_BEATJUMP)

# Hardware-facing defaults (theme independent). Chosen so that each one lands on a
# different entry of the S2 MK3's fixed pad palette (red / green / blue): hot cue red,
# loop green (= the LOOP theme token), beat jump violet (-> the palette's blue).
DEFAULT_COLORS = {MODE_HOTCUE: "#e8453c", MODE_LOOP: "#17a34a", MODE_BEATJUMP: "#8a5cf6"}
# On-screen defaults for the dark palette (the light ones are DEFAULT_COLORS): the same
# hues, tuned like theme.DARK / DARK_CUE.
DEFAULT_COLORS_DARK = {MODE_HOTCUE: "#ff5a4f", MODE_LOOP: "#2fcf75", MODE_BEATJUMP: "#9b72ff"}

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def normalize_hex(value) -> str | None:
    """'#RRGGBB' lower-cased, or None when `value` is not a 6-digit hex colour."""
    if isinstance(value, str) and _HEX.match(value.strip()):
        return value.strip().lower()
    return None


def sanitize(colors) -> dict[str, str]:
    """Only known modes with a valid hex colour (a hand-edited / old settings file)."""
    if not isinstance(colors, dict):
        return {}
    out = {}
    for mode in MODES:
        hex_ = normalize_hex(colors.get(mode))
        if hex_:
            out[mode] = hex_
    return out


def contrast_text(hex_color: str) -> str:
    """Text colour readable on a `hex_color` fill."""
    h = normalize_hex(hex_color) or "#808080"
    r, g, b = (int(h[i:i + 2], 16) for i in (1, 3, 5))
    return "#141312" if (0.299 * r + 0.587 * g + 0.114 * b) > 150 else "#ffffff"


def blend(base: str, over: str, amount: float) -> str:
    """`over` mixed into `base` by `amount` (0..1), as '#rrggbb'."""
    a, b = normalize_hex(base) or "#000000", normalize_hex(over) or "#000000"
    mix = [round(int(a[i:i + 2], 16) * (1 - amount) + int(b[i:i + 2], 16) * amount) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(mix)


@dataclass(frozen=True)
class PadColorScheme:
    overrides: dict[str, str] = field(default_factory=dict)   # mode -> '#rrggbb' chosen by the user
    per_cue: bool = False   # hot cue pads keep each cue's own colour instead of the single hot-cue colour

    def is_custom(self, mode: str) -> bool:
        return mode in self.overrides

    def color(self, mode: str, dark: bool = False) -> str:
        """The mode's colour: the user's choice, else the default (the dark-tuned one when
        `dark`; only the on-screen pads pass it - the hardware always uses the light one)."""
        if mode in self.overrides:
            return self.overrides[mode]
        return (DEFAULT_COLORS_DARK if dark else DEFAULT_COLORS).get(mode, "#808080")

    def hotcue_color(self, cue_color: str | None, dark: bool = False) -> str:
        """Colour of a set hot cue: its own colour in per-cue mode, else the hot-cue colour."""
        if self.per_cue and normalize_hex(cue_color):
            return normalize_hex(cue_color)
        return self.color(MODE_HOTCUE, dark)


_current = PadColorScheme()


def current() -> PadColorScheme:
    return _current


def set_current(scheme: PadColorScheme) -> PadColorScheme:
    global _current
    _current = scheme
    return scheme


def from_settings(settings) -> PadColorScheme:
    return PadColorScheme(overrides=sanitize(getattr(settings, "pad_colors", {})),
                          per_cue=bool(getattr(settings, "hotcue_per_cue_colors", False)))


def apply_settings(settings) -> PadColorScheme:
    """Make the scheme stored in `settings` the live one (screen + controllers)."""
    return set_current(from_settings(settings))
