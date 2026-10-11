"""Detailed zoom waveform: fine peak+RMS data, body/outline layers, close zoom, HiDPI chunks."""
import numpy as np
from PySide6.QtGui import QColor

from moum_deck.audio.analysis import DETAIL_BUCKET, compute_waveform_detail
from moum_deck.ui import theme
from moum_deck.ui.main_window import MainWindow
from moum_deck.ui.waveform_widget import (
    CHUNK_PX, WaveformWidget, _reduce_columns, _render_body, _zoom_bands)

SR = 44100


def _kicks(seconds=4.0):
    t = np.arange(int(SR * seconds)) / SR
    x = np.zeros_like(t)
    for k in range(int(seconds * 2)):                     # 2 kicks per second, decaying 60 Hz bursts
        s = int(k * 0.5 * SR)
        n = int(0.15 * SR)
        x[s:s + n] += np.sin(2 * np.pi * 60 * t[:n]) * np.exp(-t[:n] * 25)
    return np.stack([x, x], axis=1).astype(np.float32)


def test_detail_shape_and_kick_lives_in_low_band():
    d = compute_waveform_detail(_kicks(), SR)
    assert d.dtype == np.uint8 and d.shape == (len(_kicks()) // DETAIL_BUCKET, 6)
    assert d[:, 0].max() > 200 and d[:, 3].max() > 150        # low peak + low RMS
    assert d[:, 2].mean() < 10                                   # no highs
    # transient detail: right after a kick onset the envelope is high, 0.3 s later silent
    onset = int(0.5 * SR) // DETAIL_BUCKET
    assert d[onset:onset + 20, 0].max() > 150 and d[onset + int(0.3 * SR) // DETAIL_BUCKET, 0] < 20


def test_rms_body_is_inside_peak_outline():
    d = compute_waveform_detail(_kicks(), SR)
    peak, body = _zoom_bands(np.zeros((4, 4), np.uint8), 0.003, d, DETAIL_BUCKET / SR, 0, 600, 300.0)
    assert (body <= peak + 1e-6).all() and body.max() > 0.1


def test_reduce_columns_interpolates_when_buckets_are_wider_than_pixels():
    cols = np.array([[0], [100], [200], [100], [0]], dtype=np.uint8)
    pk, mean = _reduce_columns(cols, 1.0, 0, 4, 1.0 * 1.0 / 1.0 * 3.0)   # 3 px per bucket
    assert pk.shape == (1, 4)
    v = _reduce_columns(cols, 1.0, 0, 12, 3.0)[0][0]
    assert np.all(np.diff(v[1:6]) > 0)          # smooth ramp, not repeated blocks


def test_render_body_two_layers_symmetric_and_antialiased():
    h = 41
    peak = np.zeros((3, 4), np.float32); body = np.zeros((3, 4), np.float32)
    peak[1] = 0.9; body[1] = 0.4
    img = _render_body(peak, body, h)
    col = [QColor.fromRgba(img.pixel(1, y)) for y in range(h)]
    assert [c.alpha() for c in col] == [c.alpha() for c in col[::-1]]            # mirror
    assert col[h // 2].name() == theme.WAVE_MID and col[h // 2].alpha() == 255   # solid body
    alphas = [c.alpha() for c in col[:h // 2]]
    assert any(0 < a < 255 for a in alphas)                                      # translucent outline
    assert QColor.fromRgba(img.pixel(1, 0)).alpha() == 0                         # nothing past the peak
    # sheen: the body lightens from the centre line towards its edge
    solid = [c for c in col[:h // 2] if c.alpha() == 255]
    assert solid[0].lightness() > solid[-1].lightness()


def test_widget_with_detail_and_close_zoom(qapp):
    d = compute_waveform_detail(_kicks(8.0), SR)
    for zoom in (1, 2, 16, 128):
        w = WaveformWidget(zoomed=True)
        w.resize(500, 80)
        w.zoom_beats = zoom
        w.set_waveform(np.full((3000, 4), 128, np.uint8), 0.0029, 8.0)
        w.set_waveform_detail(d, DETAIL_BUCKET / SR)
        w.set_playback_state(3.0, [i * 0.5 for i in range(16)], [])
        assert not w.grab().isNull()


def test_chunks_use_physical_pixels(qapp):
    w = WaveformWidget(zoomed=True)
    w.set_waveform(np.full((3000, 4), 128, np.uint8), 0.0029, 8.0)
    pm = w._chunk(0, 200.0 * 2, 160, 2.0)
    assert pm.width() == CHUNK_PX and pm.height() == 160 and pm.devicePixelRatio() == 2.0


def test_zoom_range_and_default(qapp):
    assert MainWindow.ZOOM_STEPS[0] == 1 and MainWindow.ZOOM_STEPS[-1] == 128
    from moum_deck.config import AppSettings
    assert AppSettings().waveform_zoom_beats == 16


def test_finer_grid_between_beats(qapp):
    """A finer grid sits between the beats: quarters when a beat is wide, halves when there
    is room, none when beats are packed (and none in GRID mode, which draws its own grid)."""
    from moum_deck.ui.waveform_widget import WaveformWidget as W
    assert W.sub_beat_division(120) == 4 and W.sub_beat_division(30) == 2 and W.sub_beat_division(10) == 1
    w = W(zoomed=True)
    w.resize(800, 80)
    w.set_waveform(np.full((3000, 4), 128, np.uint8), 0.0029, 8.0)
    beats = np.array([i * 0.5 for i in range(16)])
    calls = []
    real = w._sub_dash_pixmap
    w._sub_dash_pixmap = lambda h: calls.append(h) or real(h)
    g = w._build_grid(beats, 0, 800, 200.0, 1.0, 80)        # 100 px per beat -> quarters
    assert calls and not g.pm.isNull()
    calls.clear()
    w._build_grid(beats, 0, 800, 20.0, 1.0, 80)             # 10 px per beat -> none
    assert not calls
    w.grid_edit = True
    w._build_grid(beats, 0, 800, 200.0, 1.0, 80)
    assert not calls
