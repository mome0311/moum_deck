from moum_deck import pad_colors
from moum_deck.audio.decode import ENGINE_SAMPLERATE, LoadedTrack
from moum_deck.audio.deck import Deck
from moum_deck.controllers.actions import Action
from moum_deck.controllers.led_state import compute_deck_led_state
import numpy as np


def _deck_with_track():
    sr = ENGINE_SAMPLERATE
    sig = np.zeros(sr, dtype=np.float32)
    track = LoadedTrack(samples=np.column_stack([sig, sig]), samplerate=sr, duration_sec=1.0, path="x")
    deck = Deck("A")
    deck.load(track)
    return deck


def test_unloaded_deck_has_no_led_states_lit():
    state = compute_deck_led_state(Deck("A"), Action.PAD_MODE_HOTCUE)
    assert state.loaded is False
    assert state.cue_lit is False
    assert state.playing is False


def test_loaded_playing_deck_lights_play_and_cue():
    deck = _deck_with_track()
    deck.play()
    state = compute_deck_led_state(deck, Action.PAD_MODE_HOTCUE)
    assert state.playing is True
    assert state.cue_lit is True


def test_hotcue_pads_lit_only_in_hotcue_pad_mode():
    deck = _deck_with_track()
    deck.set_hot_cue(1, color="#ff0000")
    state_hotcue_mode = compute_deck_led_state(deck, Action.PAD_MODE_HOTCUE)
    assert state_hotcue_mode.hot_cue_pads[0].lit is True
    assert state_hotcue_mode.hot_cue_pads[0].color == pad_colors.DEFAULT_COLORS["hotcue"]   # one colour per mode

    state_loop_mode = compute_deck_led_state(deck, Action.PAD_MODE_LOOP)
    assert all(pad.color == pad_colors.DEFAULT_COLORS["loop"] for pad in state_loop_mode.hot_cue_pads.values())   # the loop colour, not the hot cue one


def test_keylock_reflected_in_led_state():
    deck = _deck_with_track()
    deck.set_keylock(True)
    state = compute_deck_led_state(deck, Action.PAD_MODE_HOTCUE)
    assert state.keylock is True
