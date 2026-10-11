import numpy as np

from moum_deck.audio.dsp import LevelMeter, SweepFilter, ThreeBandEQ, soft_limiter


def _tone(freq=440.0, sr=44100, n=4096):
    t = np.arange(n) / sr
    mono = (0.5 * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    return np.column_stack([mono, mono])


def test_eq_flat_is_near_identity():
    stereo = _tone()
    eq = ThreeBandEQ(samplerate=44100)
    eq.update()
    out = eq.process(stereo)
    assert out.shape == stereo.shape
    assert np.allclose(out, stereo, atol=1e-6)


def test_eq_low_cut_reduces_low_tone_more_than_high_tone():
    low_tone = _tone(freq=100.0)
    high_tone = _tone(freq=8000.0)
    eq = ThreeBandEQ(samplerate=44100, low_gain=-1.0)
    eq.update()
    low_out = eq.process(low_tone)
    high_out = eq.process(high_tone)
    low_ratio = np.max(np.abs(low_out)) / np.max(np.abs(low_tone))
    high_ratio = np.max(np.abs(high_out)) / np.max(np.abs(high_tone))
    assert low_ratio < high_ratio


def test_filter_bypass_at_center():
    stereo = _tone()
    f = SweepFilter(samplerate=44100, position=0.0)
    f.update()
    out = f.process(stereo)
    assert np.allclose(out, stereo)


def test_soft_limiter_keeps_output_bounded():
    loud = _tone() * 4.0
    limited = soft_limiter(loud, ceiling=0.98)
    assert np.max(np.abs(limited)) <= 0.99


def test_level_meter_reports_reasonable_db():
    meter = LevelMeter()
    meter.update(_tone(), 44100)
    assert -20 < meter.peak_db < 0
    assert meter.rms_db < meter.peak_db + 0.1
