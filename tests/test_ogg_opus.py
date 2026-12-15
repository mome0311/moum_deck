"""Ogg Vorbis / Opus files play, are scanned and keep their tags (moum player's D-6)."""
import base64

import numpy as np
import pytest
import soundfile as sf

from moum_deck.audio import decode
from moum_deck.audio.decode import DecodeError, load_audio
from moum_deck.library.db import LibraryStore
from moum_deck.library.scanner import scan_folder
from moum_deck.library.tags import read_tags


def _tone(seconds=1.5, sr=44100):
    t = np.arange(int(sr * seconds)) / sr
    x = (0.3 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    return np.column_stack([x, x])


def _write(path, subtype, sr):
    sf.write(str(path), _tone(sr=sr), sr, format="OGG", subtype=subtype)
    return path


@pytest.mark.parametrize("name,subtype,sr", [("a.ogg", "VORBIS", 44100), ("b.oga", "VORBIS", 44100),
                                             ("c.opus", "OPUS", 48000)])
def test_ogg_and_opus_decode_to_the_engine_rate(tmp_path, name, subtype, sr):
    path = _write(tmp_path / name, subtype, sr)
    loaded = load_audio(path, target_samplerate=44100)
    assert loaded.samplerate == 44100 and loaded.samples.shape[1] == 2
    assert abs(loaded.duration_sec - 1.5) < 0.05
    mid = loaded.samples[len(loaded.samples) // 2 - 2000:len(loaded.samples) // 2 + 2000, 0]
    assert 0.2 < np.abs(mid).max() < 0.4                      # the tone, not noise or silence


def test_the_scan_lists_ogg_and_opus_files(tmp_path):
    root = tmp_path / "music"
    root.mkdir()
    _write(root / "a.ogg", "VORBIS", 44100)
    _write(root / "c.opus", "OPUS", 48000)
    store = LibraryStore(tmp_path / "usb.db")
    scan_folder(store, root, store_root=root)
    assert sorted(t.rel_path for t in store.search()) == ["a.ogg", "c.opus"]
    store.close()


def test_ogg_tags_and_cover_art_are_read(tmp_path):
    from mutagen.flac import Picture
    from mutagen.oggvorbis import OggVorbis

    path = _write(tmp_path / "a.ogg", "VORBIS", 44100)
    f = OggVorbis(str(path))
    f["title"] = "Night Drive"
    f["artist"] = "Moum"
    pic = Picture()
    pic.type, pic.mime, pic.data = 3, "image/png", b"\x89PNG\r\n\x1a\n" + b"0" * 32
    f["metadata_block_picture"] = [base64.b64encode(pic.write()).decode("ascii")]
    f.save()
    track = read_tags(path)
    assert track.title == "Night Drive" and track.artist == "Moum"
    assert track.has_artwork
    plain = read_tags(_write(tmp_path / "b.ogg", "VORBIS", 44100))
    assert not plain.has_artwork


def test_a_file_libsndfile_cannot_read_falls_back_to_ffmpeg(tmp_path, monkeypatch):
    path = _write(tmp_path / "c.opus", "OPUS", 48000)

    def refuse(_path):
        raise DecodeError("libsndfile said no")

    monkeypatch.setattr(decode, "_decode_via_soundfile", refuse)
    used = []
    real = decode._decode_via_ffmpeg
    monkeypatch.setattr(decode, "_decode_via_ffmpeg", lambda p, r: used.append(p) or real(p, r))
    if not decode.ffmpeg_available():
        with pytest.raises(DecodeError, match="ffmpeg"):
            load_audio(path)
        return
    loaded = load_audio(path)
    assert used and abs(loaded.duration_sec - 1.5) < 0.05


def _chain(tmp_path, name, subtype, sr):
    a = _write(tmp_path / ("one" + name), subtype, sr)
    b = _write(tmp_path / ("two" + name), subtype, sr)
    out = tmp_path / ("chained" + name)
    out.write_bytes(a.read_bytes() + b.read_bytes())
    return out


@pytest.mark.parametrize("name,subtype,sr", [(".ogg", "VORBIS", 44100), (".opus", "OPUS", 48000)])
def test_a_chained_ogg_file_plays_to_the_end(tmp_path, name, subtype, sr):
    # libsndfile stops after the first of two joined recordings: ffmpeg reads them all
    path = _chain(tmp_path, name, subtype, sr)
    assert decode.ogg_has_several_streams(path)
    if not decode.ffmpeg_available():
        pytest.skip("ffmpeg not installed")
    loaded = load_audio(path, target_samplerate=44100)
    assert abs(loaded.duration_sec - 3.0) < 0.1


def test_a_single_stream_ogg_file_stays_with_libsndfile(tmp_path, monkeypatch):
    path = _write(tmp_path / "a.ogg", "VORBIS", 44100)
    assert not decode.ogg_has_several_streams(path)
    monkeypatch.setattr(decode, "_decode_via_ffmpeg", lambda p, r: pytest.fail("ffmpeg was used"))
    assert abs(load_audio(path).duration_sec - 1.5) < 0.05


def test_the_stream_check_survives_odd_files(tmp_path):
    junk = tmp_path / "junk.ogg"
    junk.write_bytes(b"not an ogg file at all" * 100)
    assert not decode.ogg_has_several_streams(junk)
    cut = tmp_path / "cut.ogg"
    cut.write_bytes(_write(tmp_path / "a.ogg", "VORBIS", 44100).read_bytes()[:5000])
    assert not decode.ogg_has_several_streams(cut)
    assert not decode.ogg_has_several_streams(tmp_path / "missing.ogg")


def test_a_broken_cover_comment_is_not_artwork(tmp_path):
    from mutagen.flac import Picture
    from mutagen.oggvorbis import OggVorbis

    broken = _write(tmp_path / "broken.ogg", "VORBIS", 44100)
    f = OggVorbis(str(broken))
    f["metadata_block_picture"] = ["this is not base64 picture data!!"]
    f.save()
    assert not read_tags(broken).has_artwork

    empty = _write(tmp_path / "empty.ogg", "VORBIS", 44100)
    f = OggVorbis(str(empty))
    pic = Picture()
    pic.type, pic.mime, pic.data = 3, "image/png", b""
    f["metadata_block_picture"] = [base64.b64encode(pic.write()).decode("ascii")]
    f.save()
    assert not read_tags(empty).has_artwork
