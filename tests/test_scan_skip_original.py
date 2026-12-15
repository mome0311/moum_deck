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


def test_the_scan_result_lists_the_folders_it_left_out(tmp_path):
    root = tmp_path / "music"
    _wav(root / "song.wav")
    _wav(root / "_original" / "song.wav")
    _wav(root / "Album" / "_Original" / "track.wav")
    store = LibraryStore(tmp_path / "usb.db")
    result = scan_folder(store, root, store_root=root)
    assert sorted(p.relative_to(root).as_posix() for p in result.skipped_original) == ["Album/_Original", "_original"]
    store.close()


def test_in_original_folder():
    from moum_deck.library.scanner import in_original_folder
    assert in_original_folder("/m/_Original/a.wav") and in_original_folder("C:\\m\\_original\\x\\a.wav")
    assert not in_original_folder("/m/_original.wav") and not in_original_folder("/m/originals/a.wav")
    assert not in_original_folder("")


# ---- the main window ----------------------------------------------------------------------------
def _wait(qapp, cond, timeout=30.0):
    import time
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        qapp.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


def _close(w):
    w.close()
    w.controller_manager.stop()
    w.usb_watcher.stop()
    w.audio_engine.close()
    w.library.close_all()


def _scan(qapp, w, folder):
    assert w._on_scan_folder(str(folder))
    assert _wait(qapp, lambda: w._job_kind is None)


def test_scan_says_it_skipped_and_asks_once_about_listed_tracks(qapp, tmp_path, monkeypatch):
    """A library from before: a track was listed from an _original folder. After the next scan,
    the status bar says how many folders were left out and moum deck asks once (default keep)."""
    from PySide6.QtWidgets import QMessageBox
    from moum_deck.library.models import Track
    from moum_deck.ui.main_window import MainWindow

    root = tmp_path / "music"
    _wav(root / "song.wav")
    _wav(root / "_original" / "song.wav")
    asked = []
    w = MainWindow()
    try:
        store = w.library.stores["local"][0]
        store.upsert_track(Track(id=None, rel_path=str(root / "_original" / "song.wav"), title="old copy"))
        monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a) or QMessageBox.No)
        _scan(qapp, w, root)
        assert "_original" in w.statusBar().currentMessage()
        assert len(asked) == 1 and w.settings.original_cleanup_asked
        assert any(t.title == "old copy" for t in store.all_tracks())     # No: kept
        _scan(qapp, w, root)
        assert len(asked) == 1                                              # only once
    finally:
        _close(w)


def test_yes_takes_the_listed_tracks_out(qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from moum_deck.library.models import Track
    from moum_deck.ui.main_window import MainWindow

    root = tmp_path / "music"
    _wav(root / "song.wav")
    w = MainWindow()
    try:
        store = w.library.stores["local"][0]
        store.upsert_track(Track(id=None, rel_path=str(root / "_original" / "song.wav"), title="old copy"))
        monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
        _scan(qapp, w, root)
        assert [t.rel_path for t in store.all_tracks()] == [str(root / "song.wav")]
        assert "_original" in w.statusBar().currentMessage()
    finally:
        _close(w)
