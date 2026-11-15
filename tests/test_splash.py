"""Start-up splash: placeholder until artwork exists, artwork swapped by dropping files."""
import json

import pytest
from PySide6.QtGui import QColor, QImage

from moum_deck.ui import splash as sp


def test_placeholder_without_artwork(qapp, tmp_path):
    s = sp.Splash(folder=tmp_path)
    assert not s.uses_artwork
    assert s.panel_size == sp.PLACEHOLDER_SIZE
    s.set_status("Loading library...")
    assert s._status == "Loading library..."
    s.close()


def test_dropping_a_png_replaces_the_artwork(qapp, tmp_path):
    img = QImage(400, 250, QImage.Format_ARGB32)
    img.fill(QColor("#336699"))
    img.save(str(tmp_path / "splash.png"))
    s = sp.Splash(folder=tmp_path)
    assert s.uses_artwork and s.panel_size == (400, 250)
    assert (s.width(), s.height()) == (400 + 2 * sp.SHADOW_MARGIN, 250 + 2 * sp.SHADOW_MARGIN)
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
    """The bundled splash (_design/splash_v02): both sizes present, opaque, and the shipped
    splash.json holds the design's positions."""
    folder = sp.SPLASH_DIR
    one, two = QImage(str(folder / "splash.png")), QImage(str(folder / "splash@2x.png"))
    assert (one.width(), one.height()) == (560, 340) and (two.width(), two.height()) == (1120, 680)
    assert one.pixelColor(0, 0).alpha() == 255 and one.pixelColor(280, 170).alpha() == 255
    cfg = sp.load_config(folder)
    assert cfg["bar_rect"] == [40, 241, 480, 5] and cfg["status_pos"] == [40, 270]
    assert cfg["percent_pos"] == [520, 270] and cfg["version_pos"] == [520, 307]
    assert cfg["db_dot"] == [43.5, 303, 3.5] and cfg["db_text_pos"] == [55, 307]
    assert cfg["live_opacity"] == 0.9
    assert cfg["db_colors"] == {"connecting": "#57514b", "connected": "#3cc4b8", "offline": "#ff6b5e"}
    s = sp.Splash()
    assert s.uses_artwork
    s.close()


def test_status_color_defaults_to_the_text_color(qapp, tmp_path):
    assert sp.load_config(tmp_path)["status_color"] is None
    (tmp_path / "splash.json").write_text(json.dumps({"status_color": "#123456"}), encoding="utf-8")
    assert sp.load_config(tmp_path)["status_color"] == "#123456"


def test_progress_and_library_state_draw_without_error(qapp, tmp_path):
    for folder in (tmp_path, sp.SPLASH_DIR):                      # placeholder and artwork
        s = sp.Splash(folder=folder)
        s.show()
        s.set_status("Opening library...")
        for value in (-1, 0, 0.2, 0.62, 1, 5):
            s.set_progress(value)
            assert 0.0 <= s._progress <= 1.0
            assert not s.grab().isNull()
        s.set_progress(0.62)
        assert s.percent_text() == "62%"
        for state in ("connecting", "connected", "offline"):
            s.set_library_state(state)
            assert s._library_state == state
            assert not s.grab().isNull()
        with pytest.raises(ValueError):
            s.set_library_state("bogus")
        s.close()


def test_live_part_is_drawn_over_the_artwork(qapp):
    s = sp.Splash()
    s.show()
    s.set_progress(0.62)
    s.set_library_state("connected")
    img = s.grab().toImage()
    ratio = img.width() / s.width()
    m = sp.SHADOW_MARGIN
    def at(x, y):                                      # panel coordinates (inside the margin)
        return img.pixelColor(int((x + m) * ratio), int((y + m) * ratio))
    assert at(100, 243.5).red() > 150                  # filled part of the bar (light)
    assert at(500, 243.5).red() < 120                  # unfilled part (dark)
    assert at(43.5, 303).green() > at(43.5, 303).red() # teal dot
    s.set_library_state("offline")
    img = s.grab().toImage()
    assert at(43.5, 303).red() > at(43.5, 303).green() # red dot
    s.close()


def test_default_dot_colours_are_the_player_dark_palette():
    assert sp.DEFAULTS["db_colors"] == {"connecting": "#57514b", "connected": "#3cc4b8", "offline": "#ff6b5e"}
    assert {k: v[0] for k, v in sp.LIBRARY_STATES.items()} == sp.DEFAULTS["db_colors"]


@pytest.mark.parametrize("use_artwork", [True, False])
def test_window_is_panel_plus_margin_with_rounded_corners_and_shadow(qapp, tmp_path, use_artwork):
    s = sp.Splash(folder=sp.SPLASH_DIR if use_artwork else tmp_path)
    s.show()
    m = sp.SHADOW_MARGIN
    assert (sp.PANEL_RADIUS, m) == (24, 56)
    assert (s.width(), s.height()) == (560 + 2 * m, 340 + 2 * m)
    img = s.grab().toImage()
    k = img.width() / s.width()
    def at(x, y):
        return img.pixelColor(int(x * k), int(y * k))
    shadow_max = int(round(sp.SHADOW_SPEC[2][3] * 255)) + 2
    # window corner and the panel's bounding-box corners (outside the rounded corner): transparent or shadow
    for x, y in ((0, 0), (m + 2, m + 2), (m + 558, m + 2), (m + 2, m + 338), (m + 558, m + 338)):
        assert at(x, y).alpha() <= shadow_max, (x, y)
    assert at(m + 280, m + 170).alpha() == 255                                # panel centre is opaque
    assert at(m + 280, m + 3).alpha() == 255                                  # straight edge, not cut off
    s.close()


def test_wrong_typed_config_values_fall_back_to_the_defaults(qapp, tmp_path):
    bad = {"bar_rect": [1, 2, 3], "db_colors": "red", "font_size": "big", "live_opacity": "x",
           "show_db": "yes", "text_color": 5, "muted_color": "notacolor", "status_pos": [1, "a"],
           "min_seconds": True, "bar_radius": 1}                    # the last one is fine
    (tmp_path / "splash.json").write_text(json.dumps(bad), encoding="utf-8")
    cfg = sp.load_config(tmp_path)
    for key in bad:
        if key != "bar_radius":
            assert cfg[key] == sp.DEFAULTS[key], key
    assert cfg["bar_radius"] == 1
    s = sp.Splash(folder=tmp_path)
    s.show()
    assert not s.grab().isNull()                                    # draws without error
    s.close()


def test_version_text_comes_from_the_package_version(qapp):
    from moum_deck import __version__
    assert sp.Splash.version_text() == f"v{__version__}"


def test_render_script_removes_only_the_live_group():
    import importlib.util
    path = sp.Path(__file__).resolve().parent.parent / "tools" / "render_splash.py"
    spec = importlib.util.spec_from_file_location("render_splash", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    svg = ('<svg><g id="artwork"><g><rect/></g></g><g id="live" opacity="0.9"><g><text style="font-family:'
           "'InterTight-SemiBold', 'Inter Tight'" '">x</text></g><path/></g><g id="tail"/></svg>')
    out = mod.prepare_svg(svg)
    assert "live" not in out and "<path/>" not in out and 'id="tail"' in out and 'id="artwork"' in out
    assert "InterTight" not in out
    for bad in ("<svg><g id=\"live\"><g></g></svg>", "<svg></svg>"):
        with pytest.raises(SystemExit):
            mod.prepare_svg(bad)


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
