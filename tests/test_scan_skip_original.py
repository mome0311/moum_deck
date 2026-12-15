"""moum player's "_original" folders (its spare copies, request S1 / D-7) are not scanned."""
import numpy as np
import soundfile as sf

from moum_deck.library.db import LibraryStore
from moum_deck.library.scanner import iter_files, scan_folder


def _wav(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    sig = (0.2 * np.sin(2 * np.pi * 440 * np.arange(4410) / 44100)).astype(np.float32)
    sf.write(str(path), np.column_stack([sig, sig]), 44100)


def test_original_folders_are_left_out_at_any_depth_and_in_any_case(tmp_path):
    root = tmp_path / "music"
    _wav(root / "song.wav")
    _wav(root / "_original" / "song.wav")
    _wav(root / "Album" / "track.wav")
    _wav(root / "Album" / "_Original" / "track.wav")
    _wav(root / "Album" / "_ORIGINAL" / "deeper" / "x.wav")
    store = LibraryStore(tmp_path / "usb.db")
    scan_folder(store, root, store_root=root)
    assert sorted(t.rel_path.replace("\\", "/") for t in store.search()) == ["Album/track.wav", "song.wav"]
    store.close()


def test_folders_that_only_look_alike_are_still_scanned(tmp_path):
    root = tmp_path / "music"
    for name in ("original", "_originals", "my_original", "Original Mix"):
        _wav(root / name / "a.wav")
    found = sorted(p.parent.name for p in iter_files(root))
    assert found == sorted(["original", "_originals", "my_original", "Original Mix"])


def test_a_folder_added_by_its_own_name_is_still_read(tmp_path):
    """Only folders found inside a scanned folder are skipped: choosing an "_original"
    folder itself in Add Folder still reads it."""
    root = tmp_path / "_original"
    _wav(root / "a.wav")
    assert [p.name for p in iter_files(root)] == ["a.wav"]
