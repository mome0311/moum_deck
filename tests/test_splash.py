"""Start-up splash: placeholder until artwork exists, artwork swapped by dropping files."""
import json

from PySide6.QtGui import QColor, QImage

from moum_deck.ui import splash as sp


def test_placeholder_without_artwork(qapp, tmp_path):
    s = sp.Splash(folder=tmp_path)
    assert not s.uses_artwork
    pm = s.pixmap()
    assert (pm.width() / pm.devicePixelRatio(), pm.height() / pm.devicePixelRatio()) == sp.PLACEHOLDER_SIZE
    s.set_status("Loading library...")
    assert s._status == "Loading library..."
    s.close()


def test_dropping_a_png_replaces_the_artwork(qapp, tmp_path):
    img = QImage(400, 250, QImage.Format_ARGB32)
    img.fill(QColor("#336699"))
    img.save(str(tmp_path / "splash.png"))
    s = sp.Splash(folder=tmp_path)
    assert s.uses_artwork and s.pixmap().width() == 400 and s.pixmap().height() == 250
    s.close()


def test_splash_json_overrides_and_bad_json_is_ignored(qapp, tmp_path):
    (tmp_path / "splash.json").write_text(json.dumps(
        {"show_status": False, "text_color": "#000000", "status_pos": [10, 20], "bogus": 1}), encoding="utf-8")
    cfg = sp.load_config(tmp_path)
    assert cfg["show_status"] is False and cfg["status_pos"] == [10, 20] and "bogus" not in cfg
    (tmp_path / "splash.json").write_text("{not json", encoding="utf-8")
    assert sp.load_config(tmp_path) == sp.DEFAULTS


def test_finish_closes_after_the_window_is_up(qapp, tmp_path, qtbot):
    from PySide6.QtWidgets import QWidget
    (tmp_path / "splash.json").write_text(json.dumps({"min_seconds": 0}), encoding="utf-8")
    s = sp.Splash(folder=tmp_path)
    s.show()
    w = QWidget()
    qtbot.addWidget(w)
    w.show()
    s.finish_after_min_time(w)
    qtbot.waitUntil(lambda: not s.isVisible(), timeout=2000)


def test_startup_warnings_wait_until_the_window_is_up(qtbot, monkeypatch):
    """An audio-device error during start-up must not pop up behind the splash (looked like
    a hang): it is queued and shown by finish_startup()."""
    from PySide6.QtWidgets import QMessageBox
    from moum_deck.ui.main_window import MainWindow
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda parent, title, text, *a: shown.append(title)))
    w = MainWindow(defer_warnings=True)
    try:
        w._warn("Audio output", "Could not open the output device")
        w._warn("Audio output", "Could not open the output device")      # duplicates collapse
        assert shown == []
        monkeypatch.setattr(w, "start_onboarding_if_needed", lambda: shown.append("guide"))
        w.finish_startup()
        assert shown == ["Audio output", "guide"]                          # warning first, then the guide
        w._warn("Load error", "x")                                         # after start-up: immediate
        assert shown[-1] == "Load error"
    finally:
        w.close()
        w.controller_manager.stop()
        w.usb_watcher.stop()
        w.audio_engine.close()
        w.library.close_all()


def test_shipped_artwork_and_text_layout(qapp):
    """The bundled splash (_design/splash_v01): both sizes present, rounded corners transparent,
    the app's two lines placed where the design has them, the status line in its own colour."""
    folder = sp.SPLASH_DIR
    one, two = QImage(str(folder / "splash.png")), QImage(str(folder / "splash@2x.png"))
    assert (one.width(), one.height()) == (720, 420) and (two.width(), two.height()) == (1440, 840)
    assert one.pixelColor(0, 0).alpha() == 0 and one.pixelColor(360, 210).alpha() == 255
    cfg = sp.load_config(folder)
    assert cfg["version_pos"] == [40, 327.9] and cfg["status_pos"] == [40, 350.7]
    assert cfg["text_color"] == "#ffffff" and cfg["status_color"] == "#e7e7e7"
    s = sp.Splash()
    assert s.uses_artwork and s.testAttribute(sp.Qt.WA_TranslucentBackground)


def test_status_color_defaults_to_the_text_color(qapp, tmp_path):
    assert sp.load_config(tmp_path)["status_color"] is None
    (tmp_path / "splash.json").write_text(json.dumps({"status_color": "#123456"}), encoding="utf-8")
    assert sp.load_config(tmp_path)["status_color"] == "#123456"


def test_the_splash_lingers_after_loading_finished(qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QWidget
    (tmp_path / "splash.json").write_text(json.dumps({"min_seconds": 0, "linger_seconds": 0.4}), encoding="utf-8")
    s = sp.Splash(folder=tmp_path)
    s.show()
    finished = []
    monkeypatch.setattr(s, "finish", lambda w: finished.append(sp.time.monotonic()))
    t0 = sp.time.monotonic()
    s.finish_after_min_time(QWidget())
    assert finished and finished[0] - t0 >= 0.39               # loading done, still shown 0.4 s
    assert sp.DEFAULTS["min_seconds"] >= 3.0 and sp.DEFAULTS["linger_seconds"] > 0
    assert sp.load_config(sp.SPLASH_DIR)["linger_seconds"] > 0
