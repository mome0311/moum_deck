"""Binds one physical controller (2 decks + its own headphone cue bus) to the shared
Mixer, and turns hardware-agnostic ControllerEvents into deck/mixer calls. Pure Python,
no hardware I/O - fully unit-testable without any controller attached."""
from __future__ import annotations

import logging
import math
import time

from ..audio.engine import Mixer, XfaderAssign
from .actions import Action, ControllerEvent

logger = logging.getLogger(__name__)

# pad index -> loop length in beats, when a controller is in LOOP pad mode
LOOP_BEAT_PRESETS = [0.25, 0.5, 1, 2, 4, 8, 16, 32]
# pad index -> beatjump size in beats (first half = back, second half = forward), BEATJUMP pad mode
BEATJUMP_PRESETS = [-16, -8, -4, -1, 1, 4, 8, 16]


class ControllerSession:
    # Soft takeover: once the tempo was changed by something other than this fader
    # (SYNC, the on-screen fader, the keyboard...), the hardware fader is ignored until
    # it is brought back to that tempo - otherwise the slightest fader jitter would snap
    # the synced tempo straight back to wherever the physical fader happens to sit.
    TEMPO_PICKUP_WINDOW = 0.02

    def __init__(self, controller_id: str, mixer: Mixer, deck_ids: tuple[str, str], on_ui_action=None):
        self.controller_id = controller_id
        self.mixer = mixer
        self.deck_ids = deck_ids
        # (action name, deck_id, value) -> None; library browse/load (runs in the UI)
        self.on_ui_action = on_ui_action
        # starts at the deck default (0) so a SYNC before the fader is first touched
        # also needs a pickup
        self._tempo_applied: dict[int, float | None] = {0: 0.0, 1: 0.0}
        self._tempo_hw_last: dict[int, float | None] = {0: None, 1: None}
        # LOOP encoder: loop length (beats) per deck, also the MOVE jump size
        self.loop_size: dict[int, float] = {0: 4.0, 1: 4.0}
        if controller_id not in mixer.cue_buses:
            mixer.add_cue_bus(controller_id)
        self.pad_mode: dict[int, Action] = {0: Action.PAD_MODE_HOTCUE, 1: Action.PAD_MODE_HOTCUE}
        self._jog_touched = {0: False, 1: False}
        # what this session started and has not yet ended, so release_all() can undo it
        # when the controller disappears mid-gesture (unplugged while touching the jog /
        # holding CUE / holding a pad)
        self._scratch_held = {0: False, 1: False}
        self._cue_held = {0: False, 1: False}
        self._pad_held: dict[int, int | None] = {0: None, 1: None}
        self.shift = {0: False, 1: False}

        # This controller's crossfader only ever affects its own 2 decks (F-03): tag
        # both channels with this controller as their crossfader pair and assign the
        # conventional left-channel=A / right-channel=B sides.
        mixer.crossfader_positions.setdefault(controller_id, 0.0)
        for slot, deck_id in enumerate(deck_ids):
            channel = mixer.channels[deck_id]
            channel.pair_id = controller_id
            channel.xfader_assign = XfaderAssign.A if slot == 0 else XfaderAssign.B

    def handle(self, event: ControllerEvent):
        if not math.isfinite(event.value):
            # a NaN / inf (a degenerate calibration, a bad driver) must never reach the DSP:
            # one NaN EQ gain poisons the filter state and silences the deck until restart
            logger.debug("ignored a non-finite controller value: %s", event)
            return
        deck_id = self.deck_ids[event.deck_slot]
        if deck_id in self.mixer.suspended and not (event.action is Action.CUE and event.value < 0):
            return          # a deck hidden behind the partner's: nothing moves it (a CUE release still lets go)
        deck = self.mixer.decks[deck_id]
        channel = self.mixer.channels[deck_id]
        a = event.action

        if a is Action.PLAY_PAUSE:
            deck.play_pause_toggle()
        elif a is Action.CUE:
            if event.value < 0:
                self._cue_held[event.deck_slot] = False
                deck.cue_button_release()
            else:
                self._cue_held[event.deck_slot] = True
                deck.cue_button_press()
        elif a is Action.SYNC:
            self._sync(deck)
        elif a is Action.KEYLOCK_TOGGLE:
            deck.set_keylock(not deck.keylock)
        elif a is Action.QUANTIZE_TOGGLE:
            deck.set_quantize(not deck.quantize)
        elif a is Action.PITCH_RANGE_CYCLE:
            deck.cycle_pitch_range()
        elif a is Action.TEMPO_FADER:
            self._tempo_fader(deck, event.deck_slot, event.value)
        elif a is Action.JOG_TOUCH:
            touched = bool(event.value)
            self._jog_touched[event.deck_slot] = touched
            if touched:
                # GRID mode: the jog slides the grid, so the deck must keep playing
                # (a scratch target that never moves would silence it)
                if not deck.grid_edit:
                    self._scratch_held[event.deck_slot] = True
                    deck.scratch_start()
            elif self._scratch_held[event.deck_slot]:
                self._scratch_held[event.deck_slot] = False
                deck.scratch_stop()
        elif a is Action.JOG_MOVE:
            shift = self.shift.get(event.deck_slot) or self.shift.get(1 - event.deck_slot)
            if deck.grid_edit:
                # GRID mode: jog slides the grid, SHIFT + jog fine-tunes its BPM
                if shift:
                    deck.adjust_bpm(event.value / 1.8 * self.GRID_BPM_PER_TURN)
                else:
                    deck.nudge_grid(event.value * self.GRID_SEC_PER_SEC)
            elif self._jog_touched[event.deck_slot]:
                deck.scratch_move(event.value)
            elif shift:
                deck.search(event.value, self.FAST_SEARCH)    # SHIFT + jog: fast search
            elif not deck.playing:
                deck.search(event.value)                      # stopped: rewind / wind on
            else:
                deck.jog_bend(event.value)                    # playing: pitch bend
        elif a is Action.BPM_TAP:
            deck.record_tap(time.monotonic())
        elif a is Action.HOTCUE:
            self._trigger_or_set_hotcue(deck, int(event.value))
        elif a is Action.HOTCUE_DELETE:
            deck.delete_hot_cue(int(event.value))
        elif a is Action.LOOP_IN:
            deck.loop_in()
        elif a is Action.LOOP_OUT:
            deck.loop_out()
        elif a is Action.LOOP_TOGGLE:
            deck.loop_toggle()
        elif a is Action.LOOP_HALVE:
            deck.loop_halve()
        elif a is Action.LOOP_DOUBLE:
            deck.loop_double()
        elif a is Action.LOOP_BEATS:
            deck.set_loop_beats(event.value)
        elif a is Action.BEATJUMP:
            deck.beatjump(event.value)
        elif a is Action.EQ_LOW:
            deck.eq.low_gain = event.value
            deck.eq.update()
        elif a is Action.EQ_MID:
            deck.eq.mid_gain = event.value
            deck.eq.update()
        elif a is Action.EQ_HIGH:
            deck.eq.high_gain = event.value
            deck.eq.update()
        elif a is Action.FILTER:
            deck.filter.position = event.value
            deck.filter.update()
        elif a is Action.TRIM_GAIN:
            # knob 0..1 -> gain 0..2 with the centre (0.5) at unity - the same scale as
            # the on-screen GAIN knob (it used to be 0..1, so a centred hardware knob
            # played the channel at half volume)
            deck.trim_gain = event.value * 2.0
        elif a is Action.CHANNEL_VOLUME:
            channel.volume = event.value
        elif a is Action.CROSSFADER:
            self.mixer.crossfader_positions[self.controller_id] = event.value
        elif a is Action.MASTER_VOLUME:
            self.mixer.master_gain = max(0.0, min(1.0, event.value))
        elif a is Action.HEADPHONE_VOLUME:
            self.mixer.cue_buses[self.controller_id].volume = event.value
        elif a is Action.HEADPHONE_MIX:
            self.mixer.cue_buses[self.controller_id].mix = event.value
        elif a is Action.PFL_TOGGLE:
            cue_set = channel.cue_controllers
            if self.controller_id in cue_set:
                cue_set.discard(self.controller_id)
            else:
                cue_set.add(self.controller_id)
        elif a is Action.PAD_MODE_HOTCUE:
            self.pad_mode[event.deck_slot] = Action.PAD_MODE_HOTCUE
        elif a is Action.PAD_MODE_LOOP:
            self.pad_mode[event.deck_slot] = Action.PAD_MODE_LOOP
        elif a is Action.PAD_MODE_BEATJUMP:
            self.pad_mode[event.deck_slot] = Action.PAD_MODE_BEATJUMP
        elif a is Action.PAD_PRESS:
            if event.value < 0:                       # released: -(pad index + 1)
                pad_index = int(-event.value) - 1
                held = self._pad_held[event.deck_slot]
                self._pad_held[event.deck_slot] = None
                # released a hot cue pad - even if the pad mode was switched while held
                if held == pad_index + 1 or self.pad_mode.get(event.deck_slot, Action.PAD_MODE_HOTCUE) is Action.PAD_MODE_HOTCUE:
                    deck.hot_cue_release(pad_index + 1)
            else:
                self._handle_pad(deck, event.deck_slot, int(event.value))
        elif a is Action.SHIFT:
            self.shift[event.deck_slot] = bool(event.value)
        elif a is Action.GRID_MODE:
            deck.grid_edit = not deck.grid_edit
            if deck.grid_edit and self._scratch_held[event.deck_slot]:
                self._scratch_held[event.deck_slot] = False   # the jog now moves the grid
                deck.scratch_stop()
        elif a is Action.FX_SELECT:
            self.mixer.fx.toggle(int(event.value))
        elif a is Action.LOOP_SIZE:
            self._loop_size(deck, event.deck_slot, int(event.value))
        elif a is Action.LOOP_ACTIVATE:
            if deck.loop_active:
                deck.loop_toggle()
            else:
                deck.set_loop_beats(self.loop_size[event.deck_slot])
        elif a is Action.MOVE:
            deck.beatjump(int(event.value) * self.loop_size[event.deck_slot])
        elif a is Action.RELOOP:
            deck.loop_toggle()
        elif a is Action.QUANTIZE_ALL:
            on = not self.mixer.decks[self.deck_ids[0]].quantize
            for d in self.deck_ids:
                self.mixer.decks[d].set_quantize(on)
        elif a in (Action.BROWSE, Action.BROWSE_PRESS, Action.LOAD, Action.ADD_TO_PLAYLIST):
            if self.on_ui_action is not None:
                target_deck = deck_id
                if a in (Action.LOAD, Action.BROWSE_PRESS) and event.value >= 0 and (
                        self.shift.get(event.deck_slot) or self.shift.get(1 - event.deck_slot)):
                    # SHIFT + LOAD / browse push: add this deck's track to the playlist
                    # instead of loading (the factory way to reach ADD_TO_PLAYLIST on
                    # controllers with no spare button, e.g. the S2 MK3)
                    a = Action.ADD_TO_PLAYLIST
                elif a is Action.BROWSE_PRESS:
                    # the first of this controller's decks that is not playing
                    target_deck = next((d for d in self.deck_ids if not self.mixer.decks[d].playing), deck_id)
                self.on_ui_action(a.name, target_deck, float(event.value))

    def release_all(self):
        """Undo any gesture still held (jog touch, CUE, hot-cue pad) - called when the
        controller is unplugged, so the deck is not left scratching / previewing."""
        for slot, deck_id in enumerate(self.deck_ids):
            deck = self.mixer.decks[deck_id]
            steps = []
            if self._scratch_held[slot]:
                steps.append(deck.scratch_stop)
            if self._cue_held[slot]:
                steps.append(deck.cue_button_release)
            if self._pad_held[slot] is not None:
                steps.append(lambda d=deck, n=self._pad_held[slot]: d.hot_cue_release(n))
            for step in steps:
                try:
                    step()
                except Exception:  # noqa: BLE001 - teardown must not fail
                    logger.debug("teardown step failed", exc_info=True)
            self._scratch_held[slot] = self._cue_held[slot] = False
            self._pad_held[slot] = None
            self._jog_touched[slot] = False
            self.shift[slot] = False

    FAST_SEARCH = 4.0       # SHIFT + jog moves this many times further than a plain turn
    GRID_BPM_PER_TURN = 0.2  # GRID mode: SHIFT + one jog turn changes the BPM by this
    GRID_SEC_PER_SEC = 0.03  # GRID mode: one jog turn (1.8 s) slides the grid ~54 ms

    LOOP_SIZES = [1 / 32, 1 / 16, 1 / 8, 1 / 4, 1 / 2, 1, 2, 4, 8, 16, 32]

    def _loop_size(self, deck, slot: int, clicks: int):
        """LOOP encoder turn: next / previous loop length; resizes a running loop."""
        if clicks == 0:
            return
        sizes = self.LOOP_SIZES
        current = self.loop_size[slot]
        i = min(range(len(sizes)), key=lambda k: abs(sizes[k] - current))
        i = max(0, min(len(sizes) - 1, i + (1 if clicks > 0 else -1)))
        self.loop_size[slot] = sizes[i]
        if deck.loop_active and deck.loop and deck.beat_grid and deck.beat_grid.beat_period_sec > 0:
            # resize the running loop from its own start (not from the playhead)
            start = deck.loop.start_sec
            deck.loop = deck.fit_loop(start, start + sizes[i] * deck.beat_grid.beat_period_sec)

    def _tempo_fader(self, deck, slot: int, value: float):
        applied = self._tempo_applied[slot]
        last_hw = self._tempo_hw_last[slot]
        self._tempo_hw_last[slot] = value
        current = deck.tempo_percent
        if applied is not None and abs(current - applied) > 1e-6:
            # tempo moved since this fader last set it -> wait for pickup
            near = abs(value - current) <= self.TEMPO_PICKUP_WINDOW
            crossed = last_hw is not None and (last_hw - current) * (value - current) <= 0
            if not (near or crossed):
                return
        deck.set_tempo_percent(value)
        self._tempo_applied[slot] = deck.tempo_percent

    def _trigger_or_set_hotcue(self, deck, idx: int):
        if idx in deck.hot_cues:
            deck.trigger_hot_cue(idx)
        else:
            deck.set_hot_cue(idx)

    def _handle_pad(self, deck, slot: int, pad_index: int):
        mode = self.pad_mode.get(slot, Action.PAD_MODE_HOTCUE)
        if mode is Action.PAD_MODE_HOTCUE:
            # hot cues are numbered 1-8 everywhere (UI, LEDs, library); pads are 0-7.
            # This used to pass the 0-based pad index, so a cue set from the controller
            # was stored as "cue 0": the playhead jumped but no pad showed or lit.
            number = pad_index + 1
            self._pad_held[slot] = number
            if self.shift.get(slot) or self.shift.get(1 - slot):
                deck.delete_hot_cue(number)               # SHIFT + pad: delete
            else:
                self._trigger_or_set_hotcue(deck, number)
        elif mode is Action.PAD_MODE_LOOP:
            if 0 <= pad_index < len(LOOP_BEAT_PRESETS):
                deck.set_loop_beats(LOOP_BEAT_PRESETS[pad_index])
        elif mode is Action.PAD_MODE_BEATJUMP:
            if 0 <= pad_index < len(BEATJUMP_PRESETS):
                deck.beatjump(BEATJUMP_PRESETS[pad_index])

    def _sync(self, deck):
        """Follow the sync master (the deck that has been playing the longest, else the
        first loaded one): tempo, and beat phase if both decks are playing (F-05)."""
        deck_id = next(d for d, dk in self.mixer.decks.items() if dk is deck)
        self.mixer.toggle_sync(deck_id)
