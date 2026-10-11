"""Controller-agnostic action vocabulary. Both drivers (MIDI/DDJ-400, HID/S2 MK3)
translate their raw protocol into these actions; everything above this layer (deck
binding, session routing) is hardware-agnostic and unit-testable without hardware."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto


class Action(Enum):
    PLAY_PAUSE = auto()
    CUE = auto()
    SYNC = auto()
    KEYLOCK_TOGGLE = auto()
    QUANTIZE_TOGGLE = auto()
    PITCH_RANGE_CYCLE = auto()
    TEMPO_FADER = auto()          # value: -1.0..1.0
    JOG_TOUCH = auto()            # value: 1=touch, 0=release
    JOG_MOVE = auto()             # value: delta rotation (scratch if touched, else pitch-bend)
    BPM_TAP = auto()

    HOTCUE = auto()                # index in payload
    HOTCUE_DELETE = auto()
    LOOP_IN = auto()
    LOOP_OUT = auto()
    LOOP_TOGGLE = auto()
    LOOP_HALVE = auto()
    LOOP_DOUBLE = auto()
    LOOP_BEATS = auto()            # value: n_beats
    BEATJUMP = auto()              # value: signed n_beats

    EQ_LOW = auto()                 # value: -1.0..1.0
    EQ_MID = auto()
    EQ_HIGH = auto()
    FILTER = auto()                 # value: -1.0..1.0
    TRIM_GAIN = auto()              # value: 0.0..2.0
    CHANNEL_VOLUME = auto()         # value: 0.0..1.0
    CROSSFADER = auto()             # value: -1.0..1.0
    HEADPHONE_VOLUME = auto()       # value: 0.0..1.0
    HEADPHONE_MIX = auto()          # value: 0.0..1.0
    PFL_TOGGLE = auto()             # cue-select button on a channel

    PAD_MODE_HOTCUE = auto()
    PAD_MODE_LOOP = auto()
    PAD_MODE_BEATJUMP = auto()
    PAD_PRESS = auto()              # value: pad index 0-7

    # Library browsing from the controller (handled by the UI, not the mixer)
    BROWSE = auto()                 # value: signed number of rows to move (encoder)
    BROWSE_PRESS = auto()           # load the selected track onto this controller's free deck
    LOAD = auto()                   # load the selected track onto this deck
    ADD_TO_PLAYLIST = auto()        # add the track loaded on this deck to a playlist (Traktor's
                                    # "add to preparation list"); SHIFT + LOAD does it by default

    # Endless loop / move encoders (Traktor Kontrol S2 MK3 style)
    LOOP_SIZE = auto()              # value: signed clicks - double / halve the loop length
    LOOP_ACTIVATE = auto()          # loop of the current length on / off
    MOVE = auto()                   # value: signed clicks - beat jump by the loop length
    RELOOP = auto()                 # jump back into the last loop / leave it
    QUANTIZE_ALL = auto()           # one quantize button for both decks
    MASTER_VOLUME = auto()          # value: 0.0..1.0 (the controller's MAIN / MASTER knob)
    SHIFT = auto()                  # value: 1 held / 0 released (SHIFT + pad = delete hot cue)
    GRID_MODE = auto()              # GRID edit on/off: jog shifts the grid, SHIFT+jog sets BPM
    FX_SELECT = auto()              # payload: effect 0-3 (Echo, Reverb, Flanger, Crush) on/off


@dataclass
class ControllerEvent:
    deck_slot: int  # 0 or 1: which of this controller's two decks/channels this targets
    action: Action
    value: float = 0.0
