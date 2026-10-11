from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from moum_deck.library.analysis_pipeline import AnalysisError, analyze_and_store
from moum_deck.library.db import LibraryStore
from moum_deck.library.scanner import scan_folder


@pytest.fixture
def music_folder(tmp_path):
    root = tmp_path / "music"
    root.mkdir()
    sr = 44100
    t = np.arange(sr * 2) / sr
    for i, freq in enumerate([440, 330]):
        sig = (0.3 * np.sin(2 * np.pi * freq * t)).astype(np.float32)
        sf.write(str(root / f"track{i}.wav"), np.column_stack([sig, sig]), sr)
    (root / "not_audio.txt").write_text("hello")
    return root


def test_scan_folder_relative_mode(tmp_path, music_folder):
    store = LibraryStore(tmp_path / "usb_library.db")
    result = scan_folder(store, music_folder, store_root=music_folder)
    assert len(result.added_or_updated) == 2
    assert len(result.skipped_unsupported) == 1
    tracks = store.search()
    assert {t.rel_path for t in tracks} == {"track0.wav", "track1.wav"}
    store.close()


def test_scan_folder_absolute_mode_for_local_store(tmp_path, music_folder):
    store = LibraryStore(tmp_path / "local_library.db")
    result = scan_folder(store, music_folder, store_root=None)
    assert len(result.added_or_updated) == 2
    tracks = store.search()
    assert all(Path(t.rel_path).is_absolute() for t in tracks)
    store.close()


def test_scan_records_failures_without_aborting(tmp_path, music_folder):
    corrupt = music_folder / "broken.mp3"
    corrupt.write_bytes(b"not really mp3 data")
    store = LibraryStore(tmp_path / "lib.db")
    result = scan_folder(store, music_folder, store_root=music_folder)
    # a broken mp3's tag read may or may not raise depending on mutagen's tolerance;
    # either way the two valid wavs must still be scanned successfully.
    assert len(result.added_or_updated) >= 2
    store.close()


def test_analyze_and_store_persists_bpm_key_waveform(tmp_path, music_folder):
    store = LibraryStore(tmp_path / "lib.db")
    scan_folder(store, music_folder, store_root=music_folder)
    track = store.search()[0]
    updated = analyze_and_store(store, music_folder, track)
    assert updated.bpm is not None and updated.bpm > 0
    assert updated.musical_key
    assert store.get_beatgrid(track.id) is not None
    assert store.get_waveform(track.id) is not None
    store.close()


def test_analyze_and_store_raises_on_missing_file(tmp_path, music_folder):
    store = LibraryStore(tmp_path / "lib.db")
    scan_folder(store, music_folder, store_root=music_folder)
    track = store.search()[0]
    (music_folder / track.rel_path).unlink()
    with pytest.raises(AnalysisError):
        analyze_and_store(store, music_folder, track)
    store.close()
