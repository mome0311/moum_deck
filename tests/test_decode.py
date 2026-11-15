import numpy as np
import pytest
import soundfile as sf

from moum_deck.audio.decode import (
    ENGINE_SAMPLERATE, UnsupportedFormatError, load_audio, ffmpeg_available,
)


def test_load_wav_resamples_to_engine_rate(tmp_path):
    sr = 22050
    t = np.arange(int(sr * 1.0)) / sr
    sig = (0.4 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    path = tmp_path / "tone.wav"
    sf.write(str(path), np.column_stack([sig, sig]), sr)

    track = load_audio(path)
    assert track.samplerate == ENGINE_SAMPLERATE
    assert track.samples.shape[1] == 2
    assert abs(track.duration_sec - 1.0) < 0.01


def test_load_mono_wav_becomes_stereo(tmp_path):
    sr = ENGINE_SAMPLERATE
    sig = (0.4 * np.sin(2 * np.pi * 440 * np.arange(sr) / sr)).astype(np.float32)
    path = tmp_path / "mono.wav"
    sf.write(str(path), sig, sr)

    track = load_audio(path)
    assert track.samples.shape[1] == 2


def test_unsupported_extension_raises(tmp_path):
    path = tmp_path / "not_audio.txt"
    path.write_text("hello")
    with pytest.raises(UnsupportedFormatError):
        load_audio(path)


def test_ffmpeg_path_available_when_ffmpeg_present():
    if not ffmpeg_available():     # decided while the test runs: the lookup includes moum deck's own app-data folder
        pytest.skip("ffmpeg not installed on this machine")
    # Presence check only; a real mp3/m4a decode round-trip needs a real sample file
    # and is exercised manually per README_ja.md's real-machine checklist.
    assert ffmpeg_available()


def test_sample_rate_conversion_is_band_limited(tmp_path):
    import numpy as np
    import soundfile as sf

    from moum_deck.audio.decode import load_audio
    sr = 44100
    t = np.arange(sr) / sr
    tone = (0.5 * np.sin(2 * np.pi * 15000 * t)).astype("float32")
    path = tmp_path / "hf.wav"
    sf.write(str(path), np.column_stack([tone, tone]), sr)
    out = load_audio(path, target_samplerate=48000).samples[:, 0]
    spec = np.abs(np.fft.rfft(out[4800:4800 + 38400] * np.hanning(38400)))
    f = np.fft.rfftfreq(38400, 1 / 48000)
    main = spec[np.abs(f - 15000) < 20].max()
    alias = spec[(np.abs(f - 15000) > 200) & (f > 1000)].max()
    assert 20 * np.log10(alias / main) < -60      # linear interpolation left images ~-30 dB


def test_mp3_decodes_without_ffmpeg(tmp_path, monkeypatch):
    import numpy as np
    import soundfile as sf
    from moum_deck.audio import decode
    if "MP3" not in sf.available_formats():
        pytest.skip("libsndfile without mp3 support")
    sr = 44100
    sig = (0.2 * np.sin(2 * np.pi * 440 * np.arange(sr) / sr)).astype("float32")
    path = tmp_path / "tone.mp3"
    sf.write(str(path), np.column_stack([sig, sig]), sr, format="MP3")
    monkeypatch.setattr(decode, "ffmpeg_available", lambda: False)
    track = decode.load_audio(path)
    assert track.samples.shape[1] == 2 and abs(track.duration_sec - 1.0) < 0.1


def test_m4a_is_hidden_from_the_library_without_ffmpeg(tmp_path, monkeypatch):
    """m4a / ALAC can't be decoded without ffmpeg: listed tracks that fail on load were
    confusing, so they are left out of the list (kept in the DB for when ffmpeg is added)."""
    from moum_deck.audio import decode
    from moum_deck.library.manager import LibraryManager
    from moum_deck.library.models import Track

    monkeypatch.setattr(decode, "_ffmpeg_cached", None)
    monkeypatch.setattr(decode, "ffmpeg_available", lambda: False)
    assert decode.playable_here("a/b/song.mp3") and decode.playable_here("x.WAV")
    assert not decode.playable_here("a/b/song.m4a") and not decode.playable_here("c.ALAC")

    lib = LibraryManager()
    store = lib.stores["local"][0]
    for name in ("one.mp3", "two.m4a", "three.flac"):
        store.upsert_track(Track(id=None, rel_path=f"music/{name}", title=name))
    titles = sorted(r.track.title for r in lib.search_all())
    assert titles == ["one.mp3", "three.flac"]
    assert len(lib.search_all(playable_only=False)) == 3              # still in the library
    monkeypatch.setattr(decode, "_ffmpeg_cached", True)                # ffmpeg installed
    assert len(lib.search_all()) == 3
    lib.close_all()
