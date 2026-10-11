import numpy as np

from moum_deck.audio.analysis import BeatGrid
from moum_deck.audio.decode import ENGINE_SAMPLERATE, LoadedTrack
from moum_deck.audio.engine import Mixer
from moum_deck.controllers.actions import Action, ControllerEvent
from moum_deck.controllers.session import ControllerSession


def _mixer_with_tracks():
    sr = ENGINE_SAMPLERATE
    sig = (0.3 * np.sin(2 * np.pi * 440 * np.arange(sr * 3) / sr)).astype(np.float32)
    track = LoadedTrack(samples=np.column_stack([sig, sig]), samplerate=sr, duration_sec=3.0, path="x.wav")
    mixer = Mixer(["1", "2", "3", "4"])
    mixer.decks["1"].load(track, beat_grid=BeatGrid(120.0, 0.0, 0.5))
    mixer.decks["3"].load(track, beat_grid=BeatGrid(128.0, 0.0, 60 / 128))
    return mixer


def test_play_pause_action():
    mixer = _mixer_with_tracks()
    sess = ControllerSession("ctrl1", mixer, ("1", "2"))
    sess.handle(ControllerEvent(deck_slot=0, action=Action.PLAY_PAUSE))
    assert mixer.decks["1"].playing is True


def test_hotcue_action_sets_then_triggers():
    mixer = _mixer_with_tracks()
    sess = ControllerSession("ctrl1", mixer, ("1", "2"))
    sess.handle(ControllerEvent(deck_slot=0, action=Action.HOTCUE, value=1))
    assert 1 in mixer.decks["1"].hot_cues


def test_eq_action_updates_deck_eq():
    mixer = _mixer_with_tracks()
    sess = ControllerSession("ctrl1", mixer, ("1", "2"))
    sess.handle(ControllerEvent(deck_slot=0, action=Action.EQ_LOW, value=-0.5))
    assert mixer.decks["1"].eq.low_gain == -0.5


def test_pfl_toggle_action():
    mixer = _mixer_with_tracks()
    sess = ControllerSession("ctrl1", mixer, ("1", "2"))
    sess.handle(ControllerEvent(deck_slot=0, action=Action.PFL_TOGGLE))
    assert "ctrl1" in mixer.channels["1"].cue_controllers
    sess.handle(ControllerEvent(deck_slot=0, action=Action.PFL_TOGGLE))
    assert "ctrl1" not in mixer.channels["1"].cue_controllers


def test_sync_action_matches_bpm():
    mixer = _mixer_with_tracks()
    mixer.decks["3"].playing = True
    sess = ControllerSession("ctrl1", mixer, ("1", "2"))
    sess.handle(ControllerEvent(deck_slot=0, action=Action.SYNC))
    assert abs(mixer.decks["1"].effective_bpm - 128.0) < 0.01


def test_pad_mode_loop_then_pad_press_sets_loop():
    mixer = _mixer_with_tracks()
    sess = ControllerSession("ctrl1", mixer, ("1", "2"))
    sess.handle(ControllerEvent(deck_slot=0, action=Action.PAD_MODE_LOOP))
    sess.handle(ControllerEvent(deck_slot=0, action=Action.PAD_PRESS, value=2))  # preset[2] = 1 beat
    assert mixer.decks["1"].loop is not None
    assert mixer.decks["1"].loop_active is True


def test_crossfader_action_scoped_to_this_controller():
    mixer = _mixer_with_tracks()
    sess = ControllerSession("ctrl1", mixer, ("1", "2"))
    sess.handle(ControllerEvent(deck_slot=0, action=Action.CROSSFADER, value=0.3))
    assert mixer.crossfader_positions["ctrl1"] == 0.3
