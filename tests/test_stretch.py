import numpy as np

from moum_deck.audio.stretch import VariableRateReader


def _sine(freq=440.0, sr=44100, dur=5.0):
    n = int(sr * dur)
    t = np.arange(n) / sr
    mono = (0.5 * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    return np.column_stack([mono, mono])


def _dominant_freq(signal, sr):
    spec = np.abs(np.fft.rfft(signal * np.hanning(len(signal))))
    freqs = np.fft.rfftfreq(len(signal), 1 / sr)
    return freqs[np.argmax(spec)]


def test_direct_read_rate_one_reproduces_source():
    sr = 44100
    source = _sine(sr=sr)
    reader = VariableRateReader(source, sr)
    reader.set_rate(1.0)
    out = reader.read_direct(1000)
    assert np.max(np.abs(out[:, 0] - source[:1000, 0])) < 1e-5


def test_direct_read_changes_pitch_with_rate():
    sr = 44100
    source = _sine(freq=440.0, sr=sr)
    reader = VariableRateReader(source, sr)
    reader.set_rate(2.0)
    out = reader.read(4096)
    assert abs(_dominant_freq(out[:, 0], sr) - 880.0) < 20.0


def test_wsola_keylock_preserves_pitch_at_half_speed():
    sr = 44100
    source = _sine(freq=440.0, sr=sr)
    reader = VariableRateReader(source, sr, frame_size=2048, hop_ratio=0.25, search_radius=64)
    reader.set_rate(0.5)
    reader.set_keylock(True)
    chunks = [reader.read(1024) for _ in range(20)]
    out = np.concatenate(chunks, axis=0)
    settled = out[4096:12288, 0]
    assert abs(_dominant_freq(settled, sr) - 440.0) < 15.0


def test_wsola_keylock_preserves_amplitude():
    sr = 44100
    source = _sine(freq=440.0, sr=sr)
    reader = VariableRateReader(source, sr)
    reader.set_rate(0.5)
    reader.set_keylock(True)
    chunks = [reader.read(1024) for _ in range(20)]
    out = np.concatenate(chunks, axis=0)
    settled = out[4096:12288, 0]
    source_rms = np.sqrt(np.mean(source[:8192, 0] ** 2))
    out_rms = np.sqrt(np.mean(settled ** 2))
    assert abs(out_rms - source_rms) / source_rms < 0.2


def test_seek_moves_position():
    sr = 44100
    source = _sine(sr=sr)
    reader = VariableRateReader(source, sr)
    reader.seek(5000)
    assert reader.position == 5000


def test_varispeed_is_band_limited_not_linear():
    """Linear interpolation smeared highs when the tempo moved; the sinc reader must
    reproduce a 12 kHz tone at +6% almost exactly."""
    import numpy as np

    from moum_deck.audio.stretch import VariableRateReader
    sr, f = 44100, 12000.0
    t = np.arange(sr) / sr
    src = np.column_stack([np.sin(2 * np.pi * f * t)] * 2).astype(np.float32)
    r = VariableRateReader(src, sr)
    r.seek(1000.5)
    r.set_rate(1.06)
    out = r.read(4000)[:, 0]
    ideal = np.sin(2 * np.pi * f * (1000.5 + np.arange(4000) * 1.06) / sr)
    assert np.sqrt(np.mean((out - ideal) ** 2)) < 0.01


def test_unity_rate_on_sample_boundaries_is_bit_exact():
    import numpy as np

    from moum_deck.audio.stretch import VariableRateReader
    src = np.random.default_rng(1).standard_normal((5000, 2)).astype(np.float32)
    r = VariableRateReader(src, 44100)
    r.seek(100)
    assert np.array_equal(r.read(512), src[100:612])
