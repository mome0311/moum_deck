"""Hardware-agnostic LED state, computed from Deck/session state (not from any
protocol). Each driver (midi_driver.py, s2mk3.py) turns this into its own wire format;
keeping the computation here means it is testable without any MIDI/HID library."""
from __future__ import annotations

from dataclasses import dataclass, field

from .. import pad_colors
from ..audio.deck import Deck
from .actions import Action
from .session import BEATJUMP_PRESETS, LOOP_BEAT_PRESETS

MAX_PADS = 8


@dataclass
class HotCueLed:
    """One pad LED (not only hot cues: in LOOP / BEAT JUMP mode it carries that mode's
    colour). `bright` False = the same colour dimmed (an inactive loop size)."""
    lit: bool
    color: str = "#3B82F6"
    bright: bool = True


@dataclass
class DeckLedState:
    loaded: bool
    playing: bool
    cue_lit: bool           # CUE button backlight: on whenever a track is loaded
    keylock: bool
    quantize: bool
    loop_active: bool
    pad_mode: Action
    hot_cue_pads: dict[int, HotCueLed] = field(default_factory=dict)  # pad index 0-7
    pfl: bool = False             # channel CUE (headphone monitoring) on
    synced: bool = False          # tempo matched with SYNC (and not moved since)
    vu: float = 0.0               # channel level 0..1 (controller level meter)
    clip: bool = False
    fx: tuple = ()                # master effects on/off (FX select 1-4)
    grid_edit: bool = False


def test_led_state(target: str | None, slot_index: int, blink_on: bool = True) -> DeckLedState:
    """LED test pattern. target None = Identify: every LED blinks together. Otherwise
    only the LED belonging to that control target ("0:PLAY_PAUSE", "1:PAD_PRESS:3", ...)
    is lit, on the deck it belongs to (Controller Setup's "LED test" option)."""
    on = blink_on
    if target is None:
        pads = {i: HotCueLed(lit=on, color="#FFFFFF") for i in range(MAX_PADS)}
        return DeckLedState(loaded=on, playing=on, cue_lit=on, keylock=on, quantize=on,
                            loop_active=on, pad_mode=Action.PAD_MODE_HOTCUE, hot_cue_pads=pads,
                            synced=on, pfl=on)
    slot, action, *rest = target.split(":")
    mine = slot == str(slot_index)
    pads = {i: HotCueLed(lit=mine and action == "PAD_PRESS" and rest and int(rest[0]) == i, color="#FFFFFF")
            for i in range(MAX_PADS)}
    return DeckLedState(
        loaded=False, playing=mine and action == "PLAY_PAUSE", cue_lit=mine and action == "CUE",
        keylock=mine and action == "KEYLOCK_TOGGLE", quantize=mine and action == "QUANTIZE_TOGGLE",
        loop_active=mine and action in ("LOOP_IN", "LOOP_OUT"), pad_mode=Action.PAD_MODE_HOTCUE,
        hot_cue_pads=pads, synced=mine and action == "SYNC", pfl=mine and action == "PFL_TOGGLE",
    )


def _loop_pad_beats(deck: Deck) -> float | None:
    """Length in beats of the deck's active loop (None = no active loop)."""
    loop, grid = deck.loop, deck.beat_grid
    if not deck.loop_active or loop is None or not grid or grid.beat_period_sec <= 0:
        return None
    return (loop.end_sec - loop.start_sec) / grid.beat_period_sec


def _hot_cues_copy(deck: Deck) -> dict:
    for _ in range(3):   # another thread may edit the dict while it is copied
        try:
            return dict(deck.hot_cues)
        except RuntimeError:
            continue
    return {}


def compute_pad_leds(deck: Deck, pad_mode: Action, scheme: "pad_colors.PadColorScheme | None" = None
                     ) -> dict[int, HotCueLed]:
    """The 8 pad LEDs for `pad_mode`, coloured by the pad colour scheme. HOT CUE: set cues
    lit (the hot-cue colour, or each cue's own in per-cue mode), empty pads off. LOOP: every
    pad in the loop colour, the size of the active loop bright, the rest dim. BEAT JUMP: every
    pad in the jump colour."""
    scheme = scheme or pad_colors.current()
    pads = {i: HotCueLed(lit=False) for i in range(MAX_PADS)}
    if pad_mode is Action.PAD_MODE_HOTCUE:
        for idx, cue in sorted(_hot_cues_copy(deck).items()):
            pad_index = idx - 1  # hot cue indices are 1-based, pads are 0-based
            if 0 <= pad_index < MAX_PADS:
                pads[pad_index] = HotCueLed(lit=True, color=scheme.hotcue_color(cue.color))
    elif pad_mode is Action.PAD_MODE_LOOP:
        color = scheme.color(pad_colors.MODE_LOOP)
        active = _loop_pad_beats(deck)
        for i, beats in enumerate(LOOP_BEAT_PRESETS[:MAX_PADS]):
            on = active is not None and abs(active - beats) <= max(1e-3, beats * 0.02)
            pads[i] = HotCueLed(lit=True, color=color, bright=on)
    elif pad_mode is Action.PAD_MODE_BEATJUMP:
        color = scheme.color(pad_colors.MODE_BEATJUMP)
        for i in range(min(MAX_PADS, len(BEATJUMP_PRESETS))):
            pads[i] = HotCueLed(lit=True, color=color)
    return pads


def compute_deck_led_state(deck: Deck, pad_mode: Action, scheme=None) -> DeckLedState:
    pads = compute_pad_leds(deck, pad_mode, scheme)
    return DeckLedState(
        loaded=deck.track is not None,
        playing=deck.playing,
        cue_lit=deck.track is not None,
        keylock=deck.keylock,
        quantize=deck.quantize,
        loop_active=deck.loop_active,
        pad_mode=pad_mode,
        hot_cue_pads=pads,
        synced=getattr(deck, "synced", False),
        grid_edit=getattr(deck, "grid_edit", False),
        vu=max(0.0, min(1.0, (deck.meter.rms_db + 36.0) / 36.0)),
        clip=deck.meter.peak_db > -0.5,
    )


class LedMeter:
    """Display ballistics for one channel meter on a controller. The raw level (a fresh
    value every audio block) moved the VU segments - brightness is continuous - on every LED
    tick and flickered at the segment boundaries. Here the level rises at once but falls at a
    fixed rate, is quantised to STEPS_PER_SEGMENT brightness steps per segment, and only moves
    by a full step once the smoothed level has left the shown one (hysteresis); the clip lamp
    is held for CLIP_HOLD_SEC so a one-block peak does not just blip."""
    SEGMENTS = 5
    STEPS_PER_SEGMENT = 4
    RELEASE_PER_SEC = 1.5        # full scale per second (falling)
    CLIP_HOLD_SEC = 0.4

    def __init__(self):
        self._float = 0.0        # smoothed level in steps
        self._shown = 0          # displayed level in steps (integer)
        self._clip_until = 0.0
        self._t: float | None = None

    def update(self, level: float, clip: bool, now: float) -> tuple[float, bool]:
        steps = self.SEGMENTS * self.STEPS_PER_SEGMENT
        raw = max(0.0, min(1.0, level)) * steps
        dt = 0.0 if self._t is None else max(0.0, now - self._t)
        self._t = now
        self._float = max(raw, self._float - self.RELEASE_PER_SEC * steps * dt)
        if self._float <= 0.0 or abs(self._float - self._shown) >= 1.0:
            self._shown = int(round(self._float))
        if clip:
            self._clip_until = now + self.CLIP_HOLD_SEC
        return self._shown / steps, now < self._clip_until
