"""Hostile files and folders: what real users' disks throw at the scanner, the tag reader,
the decoder and the iTunes importer. None of these may raise out of the library layer."""
import os
import plistlib
import subprocess
import sys

import numpy as np
import pytest
import soundfile as sf

from moum_deck.audio import analysis
from moum_deck.audio.decode import DecodeError, load_audio
from moum_deck.library import analysis_pipeline as ap
from moum_deck.library.db import LibraryStore
from moum_deck.library.itunes_import import ITunesLibraryError, _file_url_to_path, parse_itunes_library
from moum_deck.library.models import Track
from moum_deck.library.scanner import scan_folder
from moum_deck.library.tags import int_prefix, read_tags


def _wav(path, secs=0.5, sr=44100):
    path.parent.mkdir(parents=True, exist_ok=True)
    t = np.arange(int(sr * secs)) / sr
    sf.write(str(path), np.column_stack([np.sin(2 * np.pi * 440 * t)] * 2).astype("float32"), sr)
    return path


@pytest.fixture
def store(tmp_path):
    s = LibraryStore(tmp_path / "lib.db")
    yield s
    s.close()


# ---- decode / analysis edge cases ------------------------------------------------------
def test_zero_length_wav_is_a_decode_error_not_a_crash(tmp_path):
    p = tmp_path / "empty.wav"
    sf.write(str(p), np.zeros((0, 2), dtype="float32"), 44100)
    with pytest.raises(DecodeError):
        load_audio(p)


def test_zero_length_wav_analysis_error(tmp_path, store):
    p = tmp_path / "empty.wav"
    sf.write(str(p), np.zeros((0, 2), dtype="float32"), 44100)
    tid = store.upsert_track(Track(id=None, rel_path=str(p), title="e"))
    with pytest.raises(ap.AnalysisError):
        ap.analyze_and_store(store, None, store.get_track(tid))


@pytest.mark.parametrize("n", [0, 1, 7, 31, 100, 255, 300, 5000])
def test_waveform_builders_survive_tiny_clips(n):
    x = (np.random.default_rng(1).standard_normal((n, 2)) * 0.1).astype(np.float32)
    w = analysis.compute_waveform(x, 44100)
    d = analysis.compute_waveform_detail(x, 44100)
    assert w.peaks.shape[0] >= 1 and w.peaks.shape[1] == 4
    assert d.shape[0] >= 1 and d.shape[1] == 6


def test_waveform_builders_survive_nan_inf():
    x = np.full((20000, 2), np.nan, dtype=np.float32)
    x[::3] = np.inf
    assert analysis.compute_waveform(x, 44100).peaks.dtype == np.uint8
    assert analysis.compute_waveform_detail(x, 44100).dtype == np.uint8


@pytest.mark.parametrize("sr,sub", [(8000, "PCM_16"), (22050, "PCM_U8"), (48000, "PCM_24"), (88200, "PCM_32"),
                                    (96000, "FLOAT"), (192000, "DOUBLE"), (44101, "PCM_16")])
def test_unusual_rates_and_bit_depths_load_and_analyse(tmp_path, sr, sub):
    p = tmp_path / "x.wav"
    t = np.arange(sr * 3) / sr
    sf.write(str(p), np.column_stack([0.5 * np.sin(2 * np.pi * 220 * t)] * 2), sr, subtype=sub)
    lt = load_audio(p)
    assert lt.samplerate == 44100 and lt.samples.shape[1] == 2
    assert abs(lt.duration_sec - 3.0) < 0.05
    analysis.detect_bpm_and_grid(lt.samples, lt.samplerate)
    analysis.compute_waveform(lt.samples, lt.samplerate)


def test_nan_inf_in_file_are_silenced(tmp_path):
    p = tmp_path / "nan.wav"
    x = np.zeros((44100, 2), dtype="float32")
    x[::100] = np.nan
    x[50::100] = np.inf
    sf.write(str(p), x, 44100, subtype="FLOAT")
    assert np.isfinite(load_audio(p).samples).all()


@pytest.mark.parametrize("data", [b"", b"RIFF", b"RIFF\x00\x00\x00\x00WAVE", os.urandom(3000)])
def test_garbage_audio_files_raise_decode_error(tmp_path, data):
    for ext in (".wav", ".flac", ".aiff"):
        p = tmp_path / f"g{ext}"
        p.write_bytes(data)
        with pytest.raises(DecodeError):
            load_audio(p)
        read_tags(p)     # tags of a garbage file: file name as title, no exception


def test_wav_named_mp3_still_plays(tmp_path):
    p = _wav(tmp_path / "real.wav")
    q = tmp_path / "pretend.mp3"
    q.write_bytes(p.read_bytes())
    assert load_audio(q).duration_sec > 0.4


# ---- tags -------------------------------------------------------------------------------
def test_absurd_tag_values(tmp_path):
    from mutagen.flac import FLAC
    p = tmp_path / "a.flac"
    sf.write(str(p), np.zeros((4410, 2), dtype="float32"), 44100, format="FLAC")
    f = FLAC(p)
    f["title"] = "y" * 10000
    f["date"] = "0000"
    f["tracknumber"] = "9" * 400
    f["discnumber"] = "²"      # superscript two: str.isdigit() is True, int() fails
    f.save()
    t = read_tags(p)
    assert len(t.title) <= 1000
    assert t.year is None
    assert t.track_number is not None and t.track_number < 10**10
    assert t.disc_number is None


@pytest.mark.parametrize("raw,expected", [("²", None), ("٣/9", 3), ("x", None), ("", None), (None, None),
                                          ("12abc", 12), ([], None)])
def test_int_prefix_hostile(raw, expected):
    assert int_prefix(raw) == expected


# ---- scanner ----------------------------------------------------------------------------
def test_scan_skips_appledouble_recycle_bin_and_non_audio(tmp_path, store):
    root = tmp_path / "music"
    _wav(root / "a.wav")
    (root / "._a.wav").write_bytes(b"\x00\x05\x16\x07" + b"\x00" * 100)
    _wav(root / "$RECYCLE.BIN" / "deleted.wav")
    _wav(root / "System Volume Information" / "x.wav")
    (root / "notes.txt").write_text("hi")
    (root / "empty.mp3").write_bytes(b"")
    res = scan_folder(store, root, None)
    paths = sorted(os.path.basename(t.rel_path) for t in store.all_tracks())
    assert paths == ["a.wav", "empty.mp3"]          # a zero-byte mp3 is still listed (title = file name)
    assert res.failed == []


def test_scan_survives_junction_and_symlink_loops(tmp_path, store):
    root = tmp_path / "music"
    _wav(root / "a" / "t.wav")
    made = False
    if sys.platform == "win32":
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(root / "a" / "loop"), str(root)],
                           capture_output=True, text=True)
        made = r.returncode == 0
    else:
        try:
            os.symlink(root, root / "a" / "loop", target_is_directory=True)
            made = True
        except OSError:
            pass
    if not made:
        pytest.skip("cannot create a directory link here")
    try:
        res = scan_folder(store, root, None)       # must terminate, and must not see t.wav twice
        assert [os.path.basename(t.rel_path) for t in store.all_tracks()] == ["t.wav"]
        assert res.failed == []
    finally:
        if sys.platform == "win32":
            os.rmdir(root / "a" / "loop")           # removes only the junction


def test_scan_unreadable_or_missing_root_does_not_raise(tmp_path, store):
    res = scan_folder(store, tmp_path / "does" / "not" / "exist", None)
    assert res.added_or_updated == [] and not res.cancelled


def test_file_deleted_between_listing_and_reading(tmp_path, store, monkeypatch):
    root = tmp_path / "music"
    a, b = _wav(root / "a.wav"), _wav(root / "b.wav")
    import moum_deck.library.scanner as sc
    real = sc._read_tags

    def vanish(path):
        if path.name == "a.wav":
            os.remove(b)           # b disappears before it is read
        return real(path)
    monkeypatch.setattr(sc, "_read_tags", vanish)
    res = scan_folder(store, root, None)
    assert [p.name for p, _ in res.failed] == ["b.wav"]
    assert [os.path.basename(t.rel_path) for t in store.all_tracks()] == ["a.wav"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows sharing violations")
def test_locked_file_is_retried_by_the_next_scan(tmp_path, store):
    import ctypes
    from ctypes import wintypes
    root = tmp_path / "music"
    p = _wav(root / "locked.wav")
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    h = k32.CreateFileW(str(p), 0x80000000, 0, None, 3, 0x80, None)     # GENERIC_READ, share none, OPEN_EXISTING
    assert h not in (None, wintypes.HANDLE(-1).value)
    try:
        res = scan_folder(store, root, None)
        assert len(res.failed) == 1 and store.track_count() == 0
        with pytest.raises(DecodeError):
            load_audio(p)
    finally:
        k32.CloseHandle(h)
    res = scan_folder(store, root, None)
    assert store.track_count() == 1 and res.failed == []


def test_many_non_audio_files_scan_fast(tmp_path, store):
    import time
    root = tmp_path / "junk"
    for d in range(10):
        (root / f"d{d}").mkdir(parents=True)
        for i in range(400):
            (root / f"d{d}" / f"f{i}.dat").write_bytes(b"")
    t0 = time.time()
    res = scan_folder(store, root, None)
    assert len(res.skipped_unsupported) == 4000 and store.track_count() == 0
    assert time.time() - t0 < 20


def test_scan_unicode_emoji_and_long_paths(tmp_path, store):
    root = tmp_path / "音楽"
    _wav(root / "日本語のファイル名 🎧.wav")
    deep = root
    for _ in range(10):
        deep = deep / ("d" * 30)
    _wav(deep / ("f" * 80 + ".wav"))                 # > 260 characters in total
    res = scan_folder(store, root, None)
    assert res.failed == [] and store.track_count() == 2
    t = [t for t in store.all_tracks() if "日本語" in t.rel_path][0]
    assert t.title.startswith("日本語")
    assert load_audio(t.rel_path).duration_sec > 0.4


# ---- iTunes XML -------------------------------------------------------------------------
def _xml(tmp_path, data, fmt=plistlib.FMT_XML, name="Library.xml"):
    p = tmp_path / name
    p.write_bytes(plistlib.dumps(data, fmt=fmt))
    return p


def test_itunes_percent_escapes_and_odd_locations(tmp_path):
    f = _wav(tmp_path / "My Song #1 (100% real) 日本語.wav")
    from urllib.parse import quote
    url = "file://localhost/" + quote(f.as_posix(), safe="/:")
    data = {"Tracks": {"1": {"Name": "ok", "Location": url},
                       "2": {"Name": "raw", "Location": "file://" + "/" + f.as_posix()},        # not escaped at all
                       "3": {"Name": "no", "Location": "http://example.com/x.mp3"},
                       "4": {"Name": "doc", "Location": f.with_suffix(".pdf").as_uri()}}}
    f.with_suffix(".pdf").write_bytes(b"%PDF")
    tracks = parse_itunes_library(_xml(tmp_path, data))
    assert [t.title for t in tracks] == ["ok", "raw"] and tracks[0].path == f


def test_itunes_hostile_value_types(tmp_path):
    f = _wav(tmp_path / "s.wav")
    data = {"Tracks": {
        "1": {"Name": 5, "Artist": ["x"], "Year": "abc", "BPM": "fast", "Total Time": "3:00", "Rating": "high",
              "Location": f.as_uri(), "Date Added": "yesterday"},
        "2": "not a dict", "3": [1], "4": {"Location": ""}, "5": {"Location": 7},
        "6": {"Location": f.as_uri(), "Year": 99999, "BPM": 9999, "Total Time": -5, "Rating": 100000},
        "7": {"Location": f.as_uri(), "BPM": 0, "Year": 0, "Name": "zero"},
    }}
    tracks = parse_itunes_library(_xml(tmp_path, data))
    assert len(tracks) == 3
    for t in tracks:
        assert isinstance(t.title, str) and isinstance(t.artist, str)
        assert t.year is None and t.bpm is None
        assert t.duration_sec >= 0 and 0 <= t.rating <= 5


@pytest.mark.parametrize("data", [[], "str", {"Tracks": []}, {}, {"Tracks": "x"}])
def test_itunes_wrong_shapes_raise_library_error(tmp_path, data):
    p = tmp_path / "raw.xml"
    p.write_bytes(plistlib.dumps(data, fmt=plistlib.FMT_BINARY))
    with pytest.raises(ITunesLibraryError):
        parse_itunes_library(p)


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_itunes_xml_encodings(tmp_path, encoding):
    f = _wav(tmp_path / "enc.wav")
    body = plistlib.dumps({"Tracks": {"1": {"Name": "日本語", "Location": f.as_uri()}}}).decode("utf-8")
    p = tmp_path / "L.xml"
    if encoding == "utf-16":
        body = body.replace('<?xml version="1.0" encoding="UTF-8"?>', '<?xml version="1.0" encoding="UTF-16"?>')
    p.write_bytes(body.encode(encoding))
    try:
        tracks = parse_itunes_library(p)
    except ITunesLibraryError:
        pytest.fail(f"{encoding} export should be readable")
    assert tracks[0].title == "日本語"


def test_itunes_truncated_and_bom_xml(tmp_path):
    f = _wav(tmp_path / "s.wav")
    xml = plistlib.dumps({"Tracks": {"1": {"Name": "a", "Location": f.as_uri()}}})
    (tmp_path / "t.xml").write_bytes(xml[: len(xml) // 2])
    with pytest.raises(ITunesLibraryError):
        parse_itunes_library(tmp_path / "t.xml")
    (tmp_path / "bom.xml").write_bytes(b"\xef\xbb\xbf" + xml)
    assert len(parse_itunes_library(tmp_path / "bom.xml")) == 1
    (tmp_path / "empty.xml").write_bytes(b"")
    with pytest.raises(ITunesLibraryError):
        parse_itunes_library(tmp_path / "empty.xml")


def test_file_url_unc_host():
    p = _file_url_to_path("file://server/share/a%20b.mp3")
    if sys.platform == "win32":
        assert str(p) == "\\\\server\\share\\a b.mp3"


@pytest.mark.parametrize("exc", [subprocess.TimeoutExpired("ffmpeg", 1), PermissionError("denied"),
                                 subprocess.CalledProcessError(1, "ffmpeg", stderr=b"x" * 100000)])
def test_ffmpeg_failures_become_decode_errors(tmp_path, monkeypatch, exc):
    from moum_deck.audio import decode
    monkeypatch.setattr(decode, "ffmpeg_available", lambda: True)

    def boom(*a, **k):
        raise exc
    monkeypatch.setattr(decode.subprocess, "run", boom)
    p = tmp_path / "drm.m4a"
    p.write_bytes(os.urandom(500))
    with pytest.raises(DecodeError) as info:
        load_audio(p)
    assert len(str(info.value)) < 1000


def test_out_of_memory_is_a_decode_error(tmp_path, monkeypatch):
    from moum_deck.audio import decode
    p = _wav(tmp_path / "x.wav")

    def oom(*a, **k):
        raise MemoryError
    monkeypatch.setattr(decode, "_to_stereo", oom)
    with pytest.raises(DecodeError):
        load_audio(p)
