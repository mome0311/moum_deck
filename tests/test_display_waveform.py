"""Display waveform (v7): one shared scale across the three bands, peak hold per band,
lighter smoothing - so hits stand out of a busy mix and bass notes read as envelopes."""
import numpy as np

from moum_deck.audio.analysis import (
    DETAIL_BUCKET, WAVEFORM_BUCKET, compute_display_waveform, compute_waveform_detail)
from moum_deck.ui.waveform_widget import _smooth

SR = 44100


def _stereo(x):
    return np.stack([x, x], axis=1).astype(np.float32)


def _kicks_over_a_pad(seconds=8.0):
    """Loud 60 Hz kicks twice a second over a quiet, steady pad chord (mid band)."""
    t = np.arange(int(SR * seconds)) / SR
    x = 0.04 * sum(np.sin(2 * np.pi * f * t) for f in (440.0, 554.4, 659.3))
    for k in range(int(seconds * 2)):
        s = int(k * 0.5 * SR)
        n = int(0.15 * SR)
        x[s:s + n] += 0.9 * np.sin(2 * np.pi * 60 * t[:n]) * np.exp(-t[:n] * 25)
    return _stereo(x)


def test_a_quiet_pad_stays_small_next_to_the_kicks():
    x = _kicks_over_a_pad()
    _overview, d = compute_display_waveform(x, SR)
    kick = int(np.percentile(d[:, 0], 99.5))                 # low band peak at the kicks
    between = int(0.35 * SR) // DETAIL_BUCKET                 # between two kicks: only the pad
    pad = int(d[between:between + 50, 1].max())
    assert kick > 200
    assert pad < 0.4 * kick
    # the old per-band scaling blew the pad up to (almost) full height
    old = compute_waveform_detail(x, SR)
    assert old[between:between + 50, 1].max() > 0.8 * kick


def test_a_held_bass_note_is_one_envelope_not_single_waves():
    t = np.arange(int(SR * 2.0)) / SR
    x = _stereo(0.5 * np.sin(2 * np.pi * 55 * t))
    _overview, d = compute_display_waveform(x, SR)
    held = d[int(0.5 * SR) // DETAIL_BUCKET:int(1.5 * SR) // DETAIL_BUCKET, 0].astype(float)
    assert held.min() > 0.9 * held.max()
    old = compute_waveform_detail(x, SR)[int(0.5 * SR) // DETAIL_BUCKET:int(1.5 * SR) // DETAIL_BUCKET, 0]
    assert old.min() < 0.5 * old.max()                        # the old lane drew every cycle


def test_the_hold_keeps_a_hit_where_it_starts():
    x = np.zeros(SR, np.float32)
    onset = int(0.5 * SR)
    n = int(0.1 * SR)
    x[onset:onset + n] = 0.9 * np.sin(2 * np.pi * 60 * np.arange(n) / SR) * np.exp(-np.arange(n) / SR * 20)
    _overview, d = compute_display_waveform(_stereo(x), SR)
    b = onset // DETAIL_BUCKET
    assert d[:b - 30, 0].max() < 10                            # nothing drawn ahead of the hit
    assert d[b:b + 40, 0].max() > 150


def test_overview_has_the_stored_layout_and_matches_the_detail():
    x = _kicks_over_a_pad(4.0)
    overview, d = compute_display_waveform(x, SR)
    factor = WAVEFORM_BUCKET // DETAIL_BUCKET
    assert overview.dtype == np.uint8 and overview.shape == (len(d) // factor, 4)
    assert np.array_equal(overview[:, 1:], d[:len(overview) * factor, :3].reshape(-1, factor, 3).max(axis=1))
    assert np.array_equal(overview[:, 0], overview[:, 1:].max(axis=1))
    assert (d[:, 3:] <= 255).all() and d.shape[1] == 6


def test_silence_and_tiny_clips_do_not_fail():
    for n in (0, 5, DETAIL_BUCKET * 3):
        overview, d = compute_display_waveform(np.zeros((n, 2), np.float32), SR)
        assert overview.shape[0] >= 1 and d.shape[0] >= 1 and not d.any()
    bad = _kicks_over_a_pad(1.0)
    bad[100:200] = np.nan
    overview, d = compute_display_waveform(bad, SR)
    assert d.any()


def test_smoothing_keeps_a_single_hit_column():
    x = np.zeros((3, 9), np.float32)
    x[:, 4] = 1.0
    y = _smooth(x)
    assert y[0, 4] >= 0.5 and y[0, 2] == 0.0                   # 3 px wide, not 5 px of blur


def test_a_loaded_track_gets_the_display_waveform(qtbot, tmp_path, monkeypatch):
    import soundfile as sf

    from moum_deck.audio import analysis
    from moum_deck.ui.main_window import MainWindow

    window = MainWindow()
    qtbot.addWidget(window)
    x = _kicks_over_a_pad(3.0)
    path = tmp_path / "t.wav"
    sf.write(str(path), x, SR)
    window._on_scan_folder(str(tmp_path))
    qtbot.waitUntil(lambda: window._job_kind is None, timeout=20000)
    calls = []
    real = analysis.compute_display_waveform
    monkeypatch.setattr(analysis, "compute_display_waveform", lambda *a, **k: calls.append(1) or real(*a, **k))
    resolved = window._resolved_by_row[0]
    window._load_track_worker(resolved, "1")
    qtbot.waitUntil(lambda: getattr(window.audio_engine.mixer.decks["1"], "_resolved_track", None) is not None,
                    timeout=10000)
    assert calls
    loaded = window.audio_engine.mixer.decks["1"].track
    expected, fine = real(loaded.samples, loaded.samplerate)
    dw = window.deck_widgets["1"]
    assert np.array_equal(dw.overview_waveform.peaks, expected)
    assert np.array_equal(dw.zoom_waveform.detail, fine)
    window.close()
    window.controller_manager.stop()
    window.usb_watcher.stop()
    window.audio_engine.close()
    window.library.close_all()
