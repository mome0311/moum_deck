import numpy as np
import pytest

from moum_deck.audio.analysis import BeatGrid
from moum_deck.audio.decode import ENGINE_SAMPLERATE, LoadedTrack
from moum_deck.audio.deck import Deck


@pytest.fixture
def loaded_deck():
    sr = ENGINE_SAMPLERATE
    dur = 4.0
    t = np.arange(int(sr * dur)) / sr
    sig = (0.4 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    track = LoadedTrack(samples=np.column_stack([sig, sig]), samplerate=sr, duration_sec=dur, path="dummy.wav")
    deck = Deck("A")
    deck.load(track, beat_grid=BeatGrid(bpm=120.0, first_beat_sec=0.0, beat_period_sec=0.5), track_title="Test")
    return deck


def test_render_silence_when_not_playing(loaded_deck):
    out = loaded_deck.render(512)
    assert out.shape == (512, 2)
    assert np.all(out == 0)


def test_play_advances_position(loaded_deck):
    loaded_deck.play()
    loaded_deck.render(512)
    assert loaded_deck.position_sec > 0


def test_hot_cue_set_and_trigger(loaded_deck):
    loaded_deck.play()
    loaded_deck.render(4410)  # ~0.1s in
    loaded_deck.set_hot_cue(1, name="drop")
    assert 1 in loaded_deck.hot_cues
    loaded_deck.pause()
    loaded_deck._seek_sec(2.0)
    loaded_deck.trigger_hot_cue(1)
    assert loaded_deck.playing is True
    assert loaded_deck.position_sec < 0.2


def test_loop_stays_within_bounds(loaded_deck):
    loaded_deck.play()
    loaded_deck.set_loop_beats(4)  # 4 beats @ 120bpm = 2 seconds
    for _ in range(2000):
        loaded_deck.render(256)
    assert loaded_deck.position_sec <= loaded_deck.loop.end_sec + 0.01


def test_tempo_percent_changes_effective_bpm(loaded_deck):
    loaded_deck.set_tempo_percent(0.5)  # +50% of default +-8% range = +4%
    assert abs(loaded_deck.effective_bpm - 124.8) < 0.01


def test_keylock_preserves_bpm_display_but_changes_reader_rate(loaded_deck):
    loaded_deck.set_tempo_percent(0.5)
    loaded_deck.set_keylock(True)
    assert loaded_deck.reader.keylock is True
    assert loaded_deck.reader.rate == pytest.approx(1.04)


def test_playing_deck_stops_at_end_of_track():
    sr = ENGINE_SAMPLERATE
    dur = 0.05
    sig = np.zeros(int(sr * dur), dtype=np.float32)
    track = LoadedTrack(samples=np.column_stack([sig, sig]), samplerate=sr, duration_sec=dur, path="short.wav")
    deck = Deck("A")
    deck.load(track)
    deck.play()
    for _ in range(20):
        deck.render(256)
    assert deck.playing is False


def test_tap_tempo_computes_bpm(loaded_deck):
    bpm = None
    for i in range(4):
        bpm = loaded_deck.record_tap(now=i * 0.5)  # 0.5s interval = 120 bpm
    assert abs(bpm - 120.0) < 0.5


def test_manual_bpm_correction(loaded_deck):
    loaded_deck.set_manual_bpm(140.0)
    assert loaded_deck.beat_grid.bpm == 140.0
    assert loaded_deck.beat_grid.beat_period_sec == pytest.approx(60.0 / 140.0)
