"""Regression tests for state bugs found by the chaos / soak run (tests/test_chaos.py): each
one is the minimal deterministic version of a random interleaving that broke an invariant
(positions / loops / cues inside the track, no sync flags without a track, sync keeps the
synced tempo)."""
import numpy as np
import pytest

from moum_deck.audio.analysis import BeatGrid
from moum_deck.audio.deck import Deck, LoopRegion
from moum_deck.audio.decode import ENGINE_SAMPLERATE, LoadedTrack
from moum_deck.audio.engine import Mixer
from moum_deck.controllers.actions import Action, ControllerEvent
from moum_deck.controllers.session import ControllerSession

SR = ENGINE_SAMPLERATE


def _track(seconds=4.0) -> LoadedTrack:
    n = max(1, int(SR * seconds))
    sig = (0.3 * np.sin(2 * np.pi * 220 * np.arange(n) / SR)).astype("float32")
    return LoadedTrack(samples=np.column_stack([sig, sig]), samplerate=SR, duration_sec=n / SR, path="x")


def _grid(bpm=120.0, first=0.0) -> BeatGrid:
    return BeatGrid(bpm=bpm, first_beat_sec=first, beat_period_sec=60.0 / bpm)


def _deck(seconds=4.0, bpm=120.0, first=0.0) -> Deck:
    d = Deck("1")
    d.load(_track(seconds), beat_grid=_grid(bpm, first))
    return d


def _render(deck, seconds, block=512):
    for _ in range(int(seconds * SR / block)):
        out = deck.render(block)
        assert np.all(np.isfinite(out))


# ---- quantize must not leave the track ---------------------------------------------------
def test_quantised_hot_cue_at_the_start_is_not_negative():
    d = _deck(first=0.43)            # the beat nearest to 0 s lies at -0.07 s
    d.set_hot_cue(1)
    assert d.hot_cues[1].position_sec >= 0.0


def test_quantised_cue_near_the_end_stays_inside_the_track():
    d = _deck(seconds=2.0, first=0.0)
    d.reader.seek(d.duration_sec * SR - 10)
    d.set_hot_cue(2)
    assert 0.0 <= d.hot_cues[2].position_sec <= d.duration_sec


# ---- loops stay inside the track ---------------------------------------------------------
@pytest.mark.parametrize("beats", [32, 64, 128])
def test_loop_longer_than_the_track_is_fitted_and_wraps(beats):
    d = _deck(seconds=3.0, bpm=60.0)
    d.play()
    d.set_loop_beats(beats)
    assert d.loop.start_sec >= 0.0 and d.loop.end_sec <= d.duration_sec + 1e-9
    _render(d, 8.0)                  # longer than the track: it must keep looping, not run off the end
    assert d.playing and d.position_sec <= d.duration_sec


def test_loop_in_near_the_end_is_inside_the_track():
    d = _deck(seconds=2.0)
    d.reader.seek((d.duration_sec - 0.2) * SR)
    d.loop_in()
    assert d.loop.end_sec <= d.duration_sec + 1e-9 and d.loop.start_sec < d.loop.end_sec


def test_loop_out_cannot_pass_the_end():
    d = _deck(seconds=2.0)
    d.loop_in()
    d.reader.seek(d.duration_sec * SR)
    d.loop_out()
    assert d.loop.end_sec <= d.duration_sec + 1e-9 and d.loop.start_sec < d.loop.end_sec


def test_halve_and_double_on_a_tiny_track_stay_inside():
    d = _deck(seconds=0.05)
    d.set_loop_beats(1)
    for _ in range(3):
        d.loop_double()
        d.loop_halve()
        assert 0.0 <= d.loop.start_sec < d.loop.end_sec <= d.duration_sec + 1e-9


def test_loaded_loop_beyond_the_end_is_fitted_and_plays_on():
    d = Deck("1")
    d.load(_track(2.0), beat_grid=_grid(), loop=LoopRegion(1.5, 9.0))
    assert d.loop.end_sec <= d.duration_sec + 1e-9
    d.loop_toggle()
    d.play()
    _render(d, 5.0)
    assert d.playing and d.position_sec <= d.duration_sec


def test_a_stored_loop_past_the_end_cannot_run_the_deck_off_the_track():
    """Even if a bad region gets in some other way (older library data), the render path clamps it."""
    d = _deck(seconds=2.0)
    d.loop = LoopRegion(1.0, 50.0)
    d.loop_active = True
    d.play()
    _render(d, 6.0)
    assert d.playing and d.position_sec <= d.duration_sec


def test_loop_size_encoder_keeps_the_loop_in_the_track():
    mixer = Mixer(["1", "2", "3", "4"])
    mixer.decks["1"].load(_track(3.0), beat_grid=_grid(60.0))
    session = ControllerSession("ctl", mixer, ("1", "2"))
    session.handle(ControllerEvent(0, Action.LOOP_ACTIVATE))
    for _ in range(12):
        session.handle(ControllerEvent(0, Action.LOOP_SIZE, 1))
    loop = mixer.decks["1"].loop
    assert loop.end_sec <= mixer.decks["1"].duration_sec + 1e-9 and loop.start_sec < loop.end_sec


# ---- an empty deck has no state to edit ----------------------------------------------------
def test_empty_deck_ignores_cue_loop_and_grid_edits():
    d = Deck("1")
    d.set_hot_cue(1)
    d.loop_in()
    d.loop_out()
    d.set_loop_beats(4)
    d.set_manual_bpm(128.0)
    d.set_manual_first_beat(1.0)
    d.apply_analysed_grid(_grid())
    assert d.hot_cues == {} and d.loop is None and not d.loop_active and d.beat_grid is None


def test_hot_cue_index_outside_1_to_8_is_ignored():
    d = _deck()
    for bad in (0, 9, -1, 1000):
        d.set_hot_cue(bad)
    assert d.hot_cues == {}


def test_loop_of_zero_or_negative_beats_is_ignored():
    d = _deck()
    for beats in (0, -4):
        d.set_loop_beats(beats)
    assert d.loop is None


# ---- sync state belongs to a track ----------------------------------------------------------
def _synced_pair():
    m = Mixer(["1", "2", "3", "4"])
    m.decks["1"].load(_track(20.0), beat_grid=_grid(120.0))
    m.decks["2"].load(_track(20.0), beat_grid=_grid(128.0))
    m.decks["1"].play()
    m.decks["2"].play()
    assert m.sync_deck("2")
    m.tick(512)
    return m


def test_unload_clears_sync():
    m = _synced_pair()
    m.decks["2"].unload()
    assert not m.decks["2"].synced and m.decks["2"].sync_master is None
    m.tick(512)
    assert not m.snapshot("1").is_sync_master


def test_loading_a_new_track_drops_the_old_sync():
    m = _synced_pair()
    m.decks["2"].load(_track(20.0), beat_grid=_grid(100.0))
    assert not m.decks["2"].synced and m.decks["2"].sync_master is None
    assert m.decks["2"]._sync_bend == 1.0


def test_pitch_range_change_keeps_a_synced_deck_at_the_master_tempo():
    m = _synced_pair()
    follower, master = m.decks["2"], m.decks["1"]
    assert follower.effective_bpm == pytest.approx(master.effective_bpm, abs=0.01)
    follower.set_pitch_range(0.50)
    m.tick(512)
    assert follower.synced
    assert follower.effective_bpm == pytest.approx(master.effective_bpm, abs=0.01)


def test_manual_bpm_on_a_synced_deck_is_followed_by_a_resync():
    m = _synced_pair()
    follower, master = m.decks["2"], m.decks["1"]
    follower.set_manual_bpm(140.0)
    m.tick(512)
    assert follower.effective_bpm == pytest.approx(master.effective_bpm, abs=0.01)


# ---- controller values must be finite --------------------------------------------------------
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize("action", [Action.EQ_LOW, Action.FILTER, Action.TRIM_GAIN, Action.CROSSFADER,
                                    Action.TEMPO_FADER, Action.JOG_MOVE, Action.HEADPHONE_MIX, Action.CHANNEL_VOLUME])
def test_session_ignores_non_finite_values(action, bad):
    mixer = Mixer(["1", "2", "3", "4"])
    mixer.decks["1"].load(_track(3.0), beat_grid=_grid())
    mixer.decks["1"].play()
    session = ControllerSession("ctl", mixer, ("1", "2"))
    session.handle(ControllerEvent(0, action, bad))
    for _ in range(4):
        master, cues = mixer.tick(512)
        assert np.all(np.isfinite(master)) and all(np.all(np.isfinite(c)) for c in cues.values())
    assert np.isfinite(mixer.decks["1"].tempo_percent) and np.isfinite(mixer.crossfader_positions["ctl"])


# ---- recorder: a block left over from the previous recording ---------------------------------
def test_new_recording_does_not_start_with_a_leftover_block_of_the_previous_one(tmp_path):
    import soundfile as sf

    from moum_deck.audio.recorder import Recorder

    rec = Recorder()
    rec.start(tmp_path / "a.wav", SR)
    first = rec._job
    rec.stop()
    rec.push(np.ones((256, 2), dtype=np.float32))        # not recording: ignored ...
    first.queue.put(np.ones((256, 2), dtype=np.float32))  # ... and a push that raced stop() stays in that recording's queue
    rec.start(tmp_path / "b.wav", SR)
    path = rec.stop()
    assert sf.info(str(path)).frames == 0
