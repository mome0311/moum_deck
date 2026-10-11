"""3-band waveform colouring: bands map to distinct layers, edges and low_tint fallback."""
import numpy as np
from PySide6.QtGui import QColor

from moum_deck.ui import theme
from moum_deck.ui.waveform_widget import WaveformWidget, _column_envelopes, _render


def _px(img, x, y):
    c = QColor(img.pixel(x, y))
    return c.name()


def _peaks(low, mid, high, n=2000):
    p = np.zeros((n, 4), dtype=np.uint8)
    p[:, 0] = max(low, mid, high)
    p[:, 1], p[:, 2], p[:, 3] = low, mid, high
    return p


def test_column_envelopes_shape_and_bands():
    bands = _column_envelopes(_peaks(255, 128, 0), 0.01, 0, 50, 100.0)
    assert bands.shape == (3, 50)
    assert np.allclose(bands[0], 1.0) and abs(bands[1][0] - 128 / 255) < 1e-3 and bands[2].max() == 0
    assert _column_envelopes(_peaks(255, 255, 255, 10), 0.01, 500, 520, 100.0).max() == 0  # past the end


def test_bass_only_is_blue_and_hats_are_cream():
    h = 40
    img = _render(_column_envelopes(_peaks(255, 0, 0), 0.01, 0, 10, 100.0), h)
    assert _px(img, 5, h // 2) == theme.WAVE_LOW
    img = _render(_column_envelopes(_peaks(0, 0, 255), 0.01, 0, 10, 100.0), h)
    assert _px(img, 5, h // 2) == theme.WAVE_HIGH


def test_layering_low_outside_mid_outside_high():
    h = 100
    img = _render(_column_envelopes(_peaks(255, 255, 255), 0.01, 0, 4, 100.0), h)
    cols = [_px(img, 2, y) for y in range(h // 2, h) if QColor.fromRgba(img.pixel(2, y)).alpha()]
    # centre -> edge: high (cream core), then mid (terracotta), then low (navy, widest)
    assert cols[0] == theme.WAVE_HIGH
    assert cols[-1] == theme.WAVE_LOW
    assert cols.index(theme.WAVE_MID) < cols.index(theme.WAVE_LOW)


def test_silence_is_transparent():
    img = _render(np.zeros((3, 4), dtype=np.float32), 30)
    assert QColor.fromRgba(img.pixel(1, 2)).alpha() == 0


def test_low_tint_false_is_monochrome_ink(qtbot=None):
    img = _render(_column_envelopes(_peaks(255, 255, 255), 0.01, 0, 4, 100.0), 40, three_band=False)
    assert _px(img, 2, 20) == theme.INK


def test_widget_renders_both_modes(qapp):
    for tint in (True, False):
        for zoomed in (False, True):
            w = WaveformWidget(zoomed=zoomed)
            w.resize(400, 60)
            w.low_tint = tint
            w.set_waveform(_peaks(200, 100, 50, 3000), 0.01, 30.0)
            w.set_playback_state(10.0, [i * 0.5 for i in range(60)], [(5.0, "#ff6a1a")])
            assert not w.grab().isNull()
