"""● Rec saves straight into the folder chosen in Settings > Recording (no save dialog)."""
from pathlib import Path

from moum_deck.config import AppSettings, default_recording_dir


def _close(w):
    w.close()
    w.controller_manager.stop()
    w.usb_watcher.stop()
    w.audio_engine.close()
    w.library.close_all()


def test_recording_dir_default_and_round_trip(tmp_path):
    s = AppSettings()
    assert s.effective_recording_dir() == default_recording_dir()
    s.recording_dir = str(tmp_path / "recs")
    s.save()
    assert AppSettings.load().effective_recording_dir() == tmp_path / "recs"


def test_rec_saves_into_the_configured_folder_without_a_dialog(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    from moum_deck.ui.main_window import MainWindow
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        staticmethod(lambda *a, **k: (_ for _ in ()).throw(AssertionError("no dialog expected"))))
    w = MainWindow()
    try:
        w.settings.recording_dir = str(tmp_path / "my recs")
        started = []
        monkeypatch.setattr(w.audio_engine, "start_recording", lambda path: started.append(path))
        w._toggle_recording()
        assert len(started) == 1
        p = Path(started[0])
        assert p.parent == tmp_path / "my recs" and p.parent.is_dir()
        assert p.name.startswith("moum_deck_") and p.suffix == ".wav"
    finally:
        _close(w)


def test_unusable_folder_falls_back_to_asking(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    from moum_deck.ui.main_window import MainWindow
    blocker = tmp_path / "a_file"
    blocker.write_text("x")
    asked = []
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        staticmethod(lambda *a, **k: (asked.append(1) or str(tmp_path / "chosen.wav"), "")))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a: None))
    w = MainWindow()
    try:
        w.settings.recording_dir = str(blocker / "sub")          # cannot be created: a file is in the way
        started = []
        monkeypatch.setattr(w.audio_engine, "start_recording", lambda path: started.append(path))
        w._toggle_recording()
        assert asked and started == [str(tmp_path / "chosen.wav")]
    finally:
        _close(w)


def test_settings_page_choose_and_reset(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    from moum_deck.ui.settings_dialog import SettingsPage
    s = AppSettings()
    page = SettingsPage(s)
    qtbot.addWidget(page)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: str(tmp_path)))
    page._choose_recording_dir()
    assert s.recording_dir == str(tmp_path) and page.recording_dir_label.text() == str(tmp_path)
    page._set_recording_dir("")
    assert s.effective_recording_dir() == default_recording_dir()
