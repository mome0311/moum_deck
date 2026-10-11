import numpy as np
import pytest

from moum_deck.audio.decode import ENGINE_SAMPLERATE, LoadedTrack
from moum_deck.audio.engine import Mixer, XfaderAssign
from moum_deck.controllers.session import ControllerSession
from moum_deck.controllers.actions import Action, ControllerEvent


def _tone_track(freq, sr=ENGINE_SAMPLERATE, dur=2.0):
    t = np.arange(int(sr * dur)) / sr
    sig = (0.5 * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    return LoadedTrack(samples=np.column_stack([sig, sig]), samplerate=sr, duration_sec=dur, path="x")


@pytest.fixture
def mixer_with_two_playing_decks():
    mixer = Mixer(["1", "2", "3", "4"])
    mixer.master_gain = 1.0
    mixer.limiter_enabled = False
    mixer.decks["1"].load(_tone_track(440))
    mixer.decks["1"].play()
    mixer.channels["1"].volume = 1.0
    mixer.channels["1"].xfader_assign = XfaderAssign.A
    mixer.decks["2"].load(_tone_track(220))
    mixer.decks["2"].play()
    mixer.channels["2"].volume = 1.0
    mixer.channels["2"].xfader_assign = XfaderAssign.B
    mixer.crossfader_positions["default"] = 0.0
    return mixer


def test_crossfader_full_a_isolates_channel_a(mixer_with_two_playing_decks):
    mixer = mixer_with_two_playing_decks
    mixer.crossfader_positions["default"] = -1.0
    mixer.channels["1"].pair_id = "default"
    mixer.channels["2"].pair_id = "default"
    master, _ = mixer.tick(1024)
    ref_a = np.sin(2 * np.pi * 440 * np.arange(1024) / ENGINE_SAMPLERATE)
    corr = np.corrcoef(master[:, 0], ref_a)[0, 1]
    assert corr > 0.99


def test_crossfader_full_b_isolates_channel_b(mixer_with_two_playing_decks):
    mixer = mixer_with_two_playing_decks
    mixer.crossfader_positions["default"] = 1.0
    mixer.channels["1"].pair_id = "default"
    mixer.channels["2"].pair_id = "default"
    master, _ = mixer.tick(1024)
    ref_a = np.sin(2 * np.pi * 440 * np.arange(1024) / ENGINE_SAMPLERATE)
    corr = np.corrcoef(master[:, 0], ref_a)[0, 1]
    assert corr < 0.1


def test_pfl_cue_bus_isolates_only_cued_channel(mixer_with_two_playing_decks):
    mixer = mixer_with_two_playing_decks
    bus = mixer.add_cue_bus("ctrl_A")
    bus.mix = 0.0  # cue-only
    mixer.channels["1"].cue_controllers.add("ctrl_A")
    master, cues = mixer.tick(1024)
    ref_a = np.sin(2 * np.pi * 440 * np.arange(1024) / ENGINE_SAMPLERATE)
    corr = np.corrcoef(cues["ctrl_A"][:, 0], ref_a)[0, 1]
    assert corr > 0.99


def test_two_controllers_crossfaders_are_independent():
    """F-03: each controller's crossfader only affects its own 2 decks."""
    mixer = Mixer(["1", "2", "3", "4"])
    mixer.master_gain = 1.0
    mixer.limiter_enabled = False
    for deck_id, freq in zip(["1", "2", "3", "4"], [440, 220, 880, 440]):
        mixer.decks[deck_id].load(_tone_track(freq))
        mixer.decks[deck_id].play()
        mixer.channels[deck_id].volume = 1.0

    sess1 = ControllerSession("ctrl1", mixer, ("1", "2"))
    sess2 = ControllerSession("ctrl2", mixer, ("3", "4"))
    sess1.handle(ControllerEvent(0, Action.CROSSFADER, value=-1.0))  # ctrl1 full A -> deck1 only
    sess2.handle(ControllerEvent(0, Action.CROSSFADER, value=1.0))   # ctrl2 full B -> deck4 only

    master, _ = mixer.tick(1024)
    ref_b = np.sin(2 * np.pi * 220 * np.arange(1024) / ENGINE_SAMPLERATE)  # deck2, should be faded out
    ref_c = np.sin(2 * np.pi * 880 * np.arange(1024) / ENGINE_SAMPLERATE)  # deck3, should be faded out
    assert abs(np.corrcoef(master[:, 0], ref_b)[0, 1]) < 0.1
    assert abs(np.corrcoef(master[:, 0], ref_c)[0, 1]) < 0.1


def test_four_deck_sum_does_not_crash_and_stays_bounded():
    mixer = Mixer(["1", "2", "3", "4"])
    for deck_id, freq in zip(["1", "2", "3", "4"], [440, 220, 330, 110]):
        mixer.decks[deck_id].load(_tone_track(freq))
        mixer.decks[deck_id].play()
    master, _ = mixer.tick(512)
    assert master.shape == (512, 2)
    assert np.max(np.abs(master)) <= 1.0


def test_monitor_pair_defaults_to_phones_on_four_channel_devices():
    from moum_deck.audio.engine import monitor_pair
    assert monitor_pair(None, 4) == (2, 3)      # S2 MK3: rear master 1/2, phones 3/4
    assert monitor_pair(None, 2) == (0, 1)
    assert monitor_pair((0, 1), 4) == (0, 1)    # explicit choice wins
    assert monitor_pair((2, 3), 2) == (0, 1)    # impossible choice falls back


def test_monitor_callback_writes_cue_to_the_chosen_pair():
    import numpy as np

    from moum_deck.audio.engine import AudioEngine, RingBuffer
    engine = AudioEngine(["1", "2"])
    ring = RingBuffer(capacity_frames=1024)
    ring.write(np.full((64, 2), 0.5, dtype=np.float32))
    out = np.zeros((64, 4), dtype=np.float32)
    engine._make_monitor_callback(ring, (2, 3))(out, 64, None, None)
    assert np.all(out[:, :2] == 0) and np.allclose(out[:, 2:], 0.5)
