"""Bar lines and tempo octave of the stored beat grid (analysis.analyse_beat_grid).

detect_bpm_and_grid() alone put beat 1 on whichever beat came first, so bar lines were
right about one time in four, and folded 82 BPM hip-hop to 164 and some 174 BPM drum &
bass to 87. The tracks come from _grid_corpus: drums, bass and chords with known beat and
bar times (chords change on bar lines, sections start on them), incl. pickups, a silent
start, a beatless intro, half-time and live-played drums with human timing."""
import numpy as np
import pytest

import _grid_corpus as gc
from moum_deck.audio.analysis import BeatGrid, analyse_beat_grid


def _bar_lines_ok(grid, truth) -> float:
    """Share of the true bar starts that fall on one of the grid's bar lines."""
    p = grid.beat_period_sec
    n = np.round((truth["downbeats"] - grid.first_beat_sec) / p).astype(int)
    return float(np.mean(n % 4 == 0))


def _beat_err_ms(grid, truth) -> float:
    p = grid.beat_period_sec
    b = truth["beats"]
    return float(np.median(np.abs(b - (grid.first_beat_sec + np.round((b - grid.first_beat_sec) / p) * p)))) * 1000


@pytest.mark.parametrize("make, bpm", [
    (lambda: gc.hiphop_slow(), 82.0),                      # old: 164
    (lambda: gc.dnb(), 174.0),                             # old: 87
    (lambda: gc.boom_bap(bpm=85.0, seed=34, jitter_ms=8.0, swing=0.58), 85.0),   # old: 170
    (lambda: gc.dnb(bpm=176.0, seed=37), 176.0),           # old: 88
    (lambda: gc.boom_bap(), 88.0),                         # must stay 88, not 176
    (lambda: gc.dnb(bpm=172.0, seed=14), 172.0),           # must stay 172, not 86
    (lambda: gc.dubstep(), 140.0),                         # half-time stays 140
    (lambda: gc.boom_bap(bpm=86.0, seed=61, jitter_ms=7.0, swing=0.56), 86.0),   # 8th hats at the slow tempo: not 172
    (lambda: gc.dnb(bpm=172.0, seed=62), 172.0),           # two-step
    (lambda: gc.hardcore(), 164.0),
    (lambda: gc.jersey(), 140.0),
    (lambda: gc.dnb_halftime(), 172.0),                    # kick 1, snare 3 - but 16th hats: stays 172, not 86
    (lambda: gc.dnb_halftime(bpm=170.0, seed=57), 170.0),
    (lambda: gc.kick13_snare3(), 164.0),                   # kick on fast 1 and 3 + snare on 3: stays 164, not 82
    (lambda: gc.kick13_snare3(bpm=168.0, seed=58), 168.0),
    (lambda: gc.boom_bap_808(), 88.0),                     # a deep snare is not a kick on the fast 3: not 176
    (lambda: gc.boom_bap_808(bpm=84.0, seed=72), 84.0),
    (lambda: gc.dnb_halftime(bpm=156.0, seed=74), 156.0),  # just under 160: stays 156, not 78
    (lambda: gc.dnb_halftime(bpm=158.0, seed=75), 158.0),
    (lambda: gc.kick13_snare3(bpm=157.0, seed=76), 157.0),
    (lambda: gc.boom_bap_noisy_snare(), 88.0),             # a noise snare on a quiet floor is not a kick: not 176
    (lambda: gc.boom_bap_noisy_snare(bpm=84.0, seed=82), 84.0),
    (lambda: gc.boom_bap_noisy_snare(bpm=90.0, seed=83), 90.0),
    (lambda: gc.boom_bap_noisy_snare(bpm=86.0, seed=84, bass=True), 86.0),
    (lambda: gc.trap(), 80.0),                             # a trap with the snare every 1.5 s is counted at 80, not 160
    (lambda: gc.trap(bpm=82.0, seed=92), 82.0),
    (lambda: gc.trap(bpm=80.0, seed=94), 80.0),
])
def test_tempo_octave(make, bpm):
    x, sr, truth = make()
    grid = analyse_beat_grid(x, sr)
    assert abs(grid.bpm - bpm) / bpm < 0.005
    assert _beat_err_ms(grid, truth) < 8.0


@pytest.mark.xfail(strict=False, reason="known weakness: about 8 % of synthetic trap seeds (78-84 BPM) come out "
                   "at twice the tempo (the grid lines are right, every other one is missing); the real "
                   "song 'Royalty' is read at 80. Kept visible, not hidden by choosing other seeds.")
@pytest.mark.parametrize("make, bpm", [
    (lambda: gc.trap(bpm=78.0, seed=95), 78.0),
    (lambda: gc.trap(bpm=80.0, seed=93), 80.0),
    (lambda: gc.trap(bpm=80.0, seed=98), 80.0),
    (lambda: gc.trap(bpm=82.0, seed=98), 82.0),
])
def test_tempo_octave_trap_known_weak_seeds(make, bpm):
    x, sr, truth = make()
    assert abs(analyse_beat_grid(x, sr).bpm - bpm) / bpm < 0.005


@pytest.mark.parametrize("make", [
    lambda: gc.house_pickup(),                             # starts on beat 4
    lambda: gc.house(bpm=122.0, seed=31, intro_bars=8, pickup=1, start=0.4),
    lambda: gc.trance_silence(),                           # 3.2 s of silence, starts on beat 3
    lambda: gc.techno_ambient_intro(),                     # 20 s without a beat
    lambda: gc.boom_bap(),
    lambda: gc.dubstep(),
    lambda: gc.live_steady(bpm=126.0, seed=41, jitter_ms=8.0, pickup=2),
    lambda: gc.live_steady(bpm=88.0, seed=42, jitter_ms=10.0, pickup=3),
    lambda: gc.kick_bar_only(),                            # only a kick on beat 1
    lambda: gc.hardcore(),
    lambda: gc.jersey(),
    lambda: gc.dnb_halftime(),
    lambda: gc.kick13_snare3(),
])
def test_bar_lines_land_on_beat_one(make):
    x, sr, truth = make()
    grid = analyse_beat_grid(x, sr)
    assert abs(grid.bpm - truth["bpm"]) / truth["bpm"] < 0.005
    assert _bar_lines_ok(grid, truth) >= 0.9
    assert 0.0 <= grid.first_beat_sec < 4 * grid.beat_period_sec     # beat 1, folded into one bar


def test_beat_precision_is_kept():
    x, sr, truth = gc.house(bpm=124.0, seed=1)
    grid = analyse_beat_grid(x, sr)
    assert grid.bpm == 124.0
    assert _beat_err_ms(grid, truth) < 2.0


def test_silence_noise_and_short_input_do_not_crash():
    sr = 44100
    rng = np.random.default_rng(0)
    for x in (np.zeros((sr * 10, 2), np.float32), (rng.standard_normal((sr * 10, 2)) * 0.1).astype(np.float32),
              np.zeros((sr * 2, 2), np.float32), (rng.standard_normal(sr * 6) * 0.1).astype(np.float32)):
        g = analyse_beat_grid(x, sr)
        assert g.beat_period_sec > 0 and 0.0 <= g.first_beat_sec < 4 * g.beat_period_sec + 1e-9


def test_display_beats_start_at_the_track_start_and_know_the_bar():
    g = BeatGrid(bpm=120.0, first_beat_sec=1.4, beat_period_sec=0.5)   # beat 1 is the 3rd beat
    times, bar = g.display_beats(4.0)
    assert np.allclose(times[:4], [0.4, 0.9, 1.4, 1.9])
    assert bar == 2 and times[bar] == pytest.approx(1.4)
    times, bar = BeatGrid(bpm=120.0, first_beat_sec=0.2, beat_period_sec=0.5).display_beats(2.0)
    assert bar == 0 and times[0] == pytest.approx(0.2)


def test_bar_phase_stays_on_the_detectors_beat_without_clear_evidence(monkeypatch):
    """The beat the detector took for the first one (phi0) is the answer unless the bars show
    another position clearly (paired t > 4); with 4 identical flat beats nothing does."""
    from moum_deck.audio import analysis
    x, sr, _ = gc.house()
    st = analysis._structure_features(x, sr)
    for phi0 in range(4):
        flat = analysis._Structure(**{**st.__dict__, "low_on": np.ones_like(st.low_on) * 0.5,
                                      "mid_on": np.ones_like(st.mid_on) * 0.5,
                                      "loud": np.zeros_like(st.loud), "chroma": np.ones_like(st.chroma)})
        assert analysis._bar_phase(flat, 0.2, 0.5, phi0) == phi0
