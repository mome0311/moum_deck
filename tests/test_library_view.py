"""Resizable library (splitter, remembered per layout), library view (decks hidden, library
fills the window) and the bigger album-art disc of the on-screen jog wheel (DEC-82)."""
import json

import numpy as np
import pytest
import soundfile as sf
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QImage, QKeySequence
from PySide6.QtTest import QTest

from moum_deck.config import AppSettings, settings_path
from moum_deck.library.scanner import scan_folder
from moum_deck.ui import jog_wheel, theme
from moum_deck.ui.jog_wheel import JogWheel
from moum_deck.ui.main_window import MainWindow
from moum_deck.ui.theme_apply import switch_theme


def _close(w):
    w.close()
    w.controller_manager.stop()
    w.usb_watcher.stop()
    w.audio_engine.close()
    w.library.close_all()


@pytest.fixture
def window(qtbot, tmp_path):
    root = tmp_path / "music"
    root.mkdir()
    sr = 22050
    t = np.arange(sr * 2) / sr
    for i, f in enumerate([440, 330, 550]):
        sig = (0.3 * np.sin(2 * np.pi * f * t)).astype(np.float32)
        sf.write(str(root / f"track{i}.wav"), np.column_stack([sig, sig]), sr)
    w = MainWindow()
    qtbot.addWidget(w)
    store, _ = w.library.stores["local"]
    scan_folder(store, root, store_root=None)
    w._refresh_library_view()
    w.show()
    qtbot.waitExposed(w)
    qtbot.wait(50)
    yield w
    _close(w)


def _handle(w):
    return w.library_splitter.handle(1)


def _drag_handle(qtbot, w, dy):
    h = _handle(w)
    c = h.rect().center()
    QTest.mousePress(h, Qt.LeftButton, Qt.NoModifier, c)
    QTest.mouseMove(h, c + QPoint(0, dy))
    QTest.mouseRelease(h, Qt.LeftButton, Qt.NoModifier, c + QPoint(0, dy))
    qtbot.wait(30)


def _wait_loaded(qtbot, w, deck_id="1"):
    deck = w.audio_engine.mixer.decks[deck_id]
    qtbot.waitUntil(lambda: deck.track is not None, timeout=15000)
    return deck


# ---- the splitter ------------------------------------------------------------------------------
def test_library_sits_below_a_handle_and_has_a_sensible_default(window):
    sp = window.library_splitter
    assert sp.count() == 2 and sp.widget(1) is window.library_widget
    assert window.library_widget.height() >= window.library_widget.minimumHeight()
    assert window.settings.library_heights == {}                    # nothing remembered until dragged


def test_dragging_the_handle_up_makes_the_library_taller_and_is_saved(qtbot, window):
    before = window.library_widget.height()
    _drag_handle(qtbot, window, -120)
    after = window.library_widget.height()
    assert after > before + 80
    assert window.settings.library_heights == {"columns2": after}
    saved = json.loads(settings_path().read_text(encoding="utf-8"))
    assert saved["library_heights"]["columns2"] == after


def test_window_resize_keeps_the_library_height_and_gives_the_rest_to_the_decks(qtbot, window):
    _drag_handle(qtbot, window, -100)
    h = window.library_widget.height()
    top = window._top.height()
    h0 = window.height()
    window.resize(window.width(), h0 + 30)
    qtbot.wait(60)
    assert abs(window.library_widget.height() - h) <= 1
    grown = window.height() - h0
    assert grown >= 25 and abs((window._top.height() - top) - grown) <= 2


def test_decks_keep_their_minimum_and_the_library_its_minimum(qtbot, window):
    _drag_handle(qtbot, window, -2000)               # as far up as it goes
    top_min = max(window._top.minimumHeight(), window._top.minimumSizeHint().height())
    assert window._top.height() >= top_min - 1
    _drag_handle(qtbot, window, +4000)               # and as far down
    assert window.library_widget.height() >= window.library_widget.minimumHeight()


def test_double_click_on_the_handle_resets_to_the_default(qtbot, window):
    default = window.library_widget.height()
    _drag_handle(qtbot, window, -120)
    assert window.library_widget.height() != default
    h = _handle(window)
    QTest.mouseDClick(h, Qt.LeftButton, Qt.NoModifier, h.rect().center())
    qtbot.wait(30)
    assert abs(window.library_widget.height() - default) <= 1
    assert window.settings.library_heights == {}
    assert "columns2" not in json.loads(settings_path().read_text(encoding="utf-8")).get("library_heights", {})


def test_height_is_remembered_per_layout_and_restored_after_switching(qtbot, window):
    _drag_handle(qtbot, window, -100)
    tall = window.library_widget.height()
    window._set_ui_layout("rows")
    qtbot.wait(60)
    assert window.library_widget.height() != tall                    # rows has its own (default) height
    rows_default = window.library_widget.height()
    window._set_deck_count(4)
    qtbot.wait(60)
    window._set_deck_count(2)
    window._set_ui_layout("columns")
    qtbot.wait(80)
    assert abs(window.library_widget.height() - tall) <= 1
    assert "columns2" in window.settings.library_heights and "rows2" not in window.settings.library_heights
    assert rows_default > 0


def test_height_is_restored_on_the_next_start(qtbot, window):
    _drag_handle(qtbot, window, -110)
    tall = window.library_widget.height()
    w2 = MainWindow()
    qtbot.addWidget(w2)
    try:
        assert w2.settings.library_heights == {"columns2": tall}
        w2.resize(window.size())
        w2.show()
        qtbot.waitExposed(w2)
        qtbot.wait(80)
        assert abs(w2.library_widget.height() - tall) <= 1
    finally:
        _close(w2)


def test_saved_heights_are_sanitised_on_load(tmp_path):
    path = settings_path()
    path.write_text(json.dumps({"library_heights": {"columns2": 300, "rows4": "x", "bogus": 200,
                                                    "rows2": 5, "columns4": True}}), encoding="utf-8")
    assert AppSettings.load().library_heights == {"columns2": 300}
    path.write_text(json.dumps({"library_heights": [1, 2]}), encoding="utf-8")
    assert AppSettings.load().library_heights == {}


def test_handle_paints_in_both_themes(qtbot, window):
    for name in ("dark", "light"):
        switch_theme(name)
        img = _handle(window).grab().toImage()
        assert not img.isNull()
    assert theme.current_name() == "light"


# ---- library view --------------------------------------------------------------------------------
def test_library_view_hides_the_decks_and_gives_the_library_the_window(qtbot, window):
    normal = window.library_widget.height()
    assert window.deck_widgets["1"].isVisible() and not window.deck_strip.isVisible()
    window._set_library_view(True)
    qtbot.wait(60)
    assert window.library_view
    for dw in window.deck_widgets.values():
        assert not dw.isVisible()
    assert not window.mixer_widget.isVisible() and not window.wave_strip.isVisible()
    assert window.deck_strip.isVisible() and window.library_widget.isVisible()
    assert window.library_widget.height() > normal + 250
    assert window.library_widget.view_button.text() == "BACK"
    window._set_library_view(False)
    qtbot.wait(60)
    assert not window.library_view
    assert window.deck_widgets["1"].isVisible() and window.mixer_widget.isVisible()
    assert not window.deck_strip.isVisible()
    assert abs(window.library_widget.height() - normal) <= 1
    assert window.library_widget.view_button.text() == "FULL"


def test_pill_menu_and_keys_toggle_library_view(qtbot, window):
    window.library_widget.view_button.click()
    assert window.library_view and window.library_view_action.isChecked()
    QTest.keyClick(window, Qt.Key_Escape)
    assert not window.library_view and not window.library_view_action.isChecked()
    window.library_view_action.trigger()
    assert window.library_view
    window.library_view_action.trigger()
    assert not window.library_view
    assert window.library_view_action.shortcut() == QKeySequence("Ctrl+L")
    QTest.keyClick(window, Qt.Key_Escape)            # Esc in the normal view does nothing
    assert not window.library_view


def test_library_view_is_not_remembered(qtbot, window):
    window._set_library_view(True)
    w2 = MainWindow()
    qtbot.addWidget(w2)
    try:
        assert not w2.library_view
    finally:
        _close(w2)


def test_library_view_survives_a_layout_change_and_the_deck_strip_follows(qtbot, window):
    window._set_library_view(True)
    window._set_deck_count(4)
    qtbot.wait(60)
    assert window.library_view and window.deck_strip.visible_ids == ["1", "2", "3", "4"]
    assert not window.deck_widgets["3"].isVisible() and window.deck_strip.isVisible()
    window._set_ui_layout("rows")
    qtbot.wait(60)
    assert window.library_view and not window._top.isVisible()
    window._set_library_view(False)
    qtbot.wait(60)
    assert window.deck_widgets["3"].isVisible()


def test_audio_keeps_running_in_library_view(qtbot, window):
    window.library_widget.load_to_deck_requested.emit(window.library_widget.model.track_at(0), "1")
    deck = _wait_loaded(qtbot, window, "1")
    deck.play_pause_toggle()
    assert deck.playing
    track, engine_mixer = deck.track, window.audio_engine.mixer
    window._set_library_view(True)
    qtbot.wait(300)
    assert deck.playing and deck.track is track and window.audio_engine.mixer is engine_mixer
    # the strip shows the deck: loaded, with a title, playing
    window._refresh_deck_strip()
    st = window.deck_strip.state["1"]
    assert st["loaded"] and st["title"] and st["playing"]
    deck.play_pause_toggle()                                    # a controller / key still drives it
    assert not deck.playing
    window._set_library_view(False)
    assert deck.track is track and not deck.playing


def test_loading_to_decks_works_in_library_view(qtbot, window):
    window._set_library_view(True)
    lw = window.library_widget
    vp = lw.table.viewport()
    pos = lw.table.visualRect(lw.model.index(1, 2)).center()
    QTest.mouseClick(vp, Qt.LeftButton, Qt.NoModifier, pos)
    QTest.mouseDClick(vp, Qt.LeftButton, Qt.NoModifier, pos)             # double-click = deck A
    _wait_loaded(qtbot, window, "1")
    window.deck_strip.track_row_dropped.emit(2, "2")                      # drop on the deck B cell
    _wait_loaded(qtbot, window, "2")
    lw.load_to_deck_requested.emit(lw.model.track_at(0), "1")           # right-click menu path
    qtbot.waitUntil(lambda: not window._loading, timeout=15000)
    assert window.library_view


def test_deck_strip_drop_target_is_the_cell_under_the_pointer(qtbot, window):
    window._set_library_view(True)
    qtbot.wait(40)
    strip = window.deck_strip
    rects = strip.cell_rects()
    assert list(rects) == ["1", "2"]
    assert strip.deck_at(rects["2"].center()) == "2" and strip.deck_at(rects["1"].center()) == "1"
    assert strip.deck_at(QPoint(-5, 5).toPointF()) is None


def test_deck_strip_paints_in_both_themes(qtbot, window):
    window._set_library_view(True)
    window.deck_strip.set_deck("1", title="A long title that has to be elided somewhere", bpm=128.0,
                               remain=95.0, fraction=0.4, playing=True, warning=False, loaded=True)
    for name in ("dark", "light"):
        switch_theme(name)
        img = window.deck_strip.grab().toImage()
        assert img.width() > 100 and not img.isNull()


# ---- jog art -----------------------------------------------------------------------------------
def _jog_image(side=200, dpr=1.0):
    j = JogWheel(max_size=side)
    j.resize(side, side)
    j.art_color = "#ff00ff"            # flat disc colour (no cover): measurable
    pm = j.grab()
    return j, pm.toImage()


def _near(img, x, y, hex_color, tol=12):
    c = img.pixelColor(x, y)
    t = QColor(hex_color)
    return abs(c.red() - t.red()) + abs(c.green() - t.green()) + abs(c.blue() - t.blue()) <= tol


def test_art_disc_is_60_to_70_percent_of_the_platter():
    assert 0.60 <= jog_wheel.ART_RATIO <= 0.70
    assert jog_wheel.ART_RATIO < jog_wheel.GROUND_RATIO < 1.0          # the ground ring stays visible around it
    assert jog_wheel.LINE_LEN * 2 < 1 - jog_wheel.GROUND_RATIO + 0.2     # the registration line stays outside the art


@pytest.mark.parametrize("side", [104, 184, 232])
def test_flat_art_disc_is_painted_at_the_new_size(qtbot, side):
    j, img = _jog_image(side)
    qtbot.addWidget(j)
    cx = cy = side // 2
    d = (side / 2 - side * 0.075) * 2                               # platter diameter
    r_art = d * jog_wheel.ART_RATIO / 2
    assert _near(img, cx + int(r_art * 0.9), cy + 2, "#ff00ff")     # inside the art disc, near its rim
    assert not _near(img, cx + int(r_art * 1.12) + 1, cy + 2, "#ff00ff")   # just outside: ground ring / platter
    # the old size (r = 0.16 d) would have left this point on the ground ring
    assert _near(img, cx + int(d * 0.25), cy + 2, "#ff00ff")


def test_art_frames_follow_the_new_size_and_cache_in_4_degree_steps(qtbot, tmp_path):
    from moum_deck.ui.artwork_cache import artwork_cache  # noqa: F401  (module import only)

    j = JogWheel(max_size=200)
    qtbot.addWidget(j)
    j.resize(200, 200)
    from PySide6.QtGui import QPixmap
    d = (100 - 200 * 0.075) * 2
    art_r = d * jog_wheel.ART_RATIO / 2
    pm = QPixmap(int(art_r * 2), int(art_r * 2))
    pm.fill(QColor("#3366cc"))
    f0 = j._art_frame(pm, art_r, 1.0, 0.0)
    assert f0.width() == round(2 * art_r)
    j._art_frame(pm, art_r, 1.0, 1.0)                               # 1 deg -> the same 0 deg frame
    assert len(j._art_frames) == 1
    j._art_frame(pm, art_r, 1.0, 9.0)                               # 9 deg -> the 8 deg frame
    assert len(j._art_frames) == 2
    j._art_frame(pm, art_r * 1.5, 1.0, 0.0)                         # another size invalidates the cache
    assert len(j._art_frames) == 1
    # HiDPI: the frame is built at device pixels
    f2 = j._art_frame(pm, art_r, 2.0, 0.0)
    assert f2.width() == round(2 * art_r * 2) and f2.devicePixelRatio() == 2.0


def test_platter_region_covers_the_bigger_disc(qtbot):
    j = JogWheel(max_size=200)
    qtbot.addWidget(j)
    j.resize(200, 200)
    region = j._platter_region(0.0)
    d = (100 - 200 * 0.075) * 2
    r = d * jog_wheel.ART_RATIO / 2
    assert region.contains(QPoint(100 + int(r * 0.9), 100)) and region.contains(QPoint(100, 100 - int(r * 0.9)))
