"""Light / dark palettes: tokens, persistence, live switching without stale colours, the
green loop overlay and the level-meter zones."""
import numpy as np
import pytest
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QWidget

from moum_deck.config import AppSettings
from moum_deck.ui import theme
from moum_deck.ui.theme_apply import switch_theme
from moum_deck.ui.waveform_widget import WaveformWidget
from moum_deck.ui.widgets import Meter, Tile, label


@pytest.fixture(autouse=True)
def _back_to_light(monkeypatch):
    monkeypatch.setattr(WaveformWidget, "sync_render", True)     # chunks built on the GUI thread
    yield
    switch_theme("light")
    theme.apply("light")


def _arr(img: QImage) -> np.ndarray:
    img = img.convertToFormat(QImage.Format_RGB32)
    return np.frombuffer(img.constBits(), np.uint8).reshape(img.height(), img.bytesPerLine() // 4, 4)[:, :img.width()].copy()


def _count(img: QImage, hex_color: str, tol: int = 6) -> int:
    c = QColor(hex_color)
    a = _arr(img).astype(int)
    d = np.abs(a[:, :, 0] - c.blue()) + np.abs(a[:, :, 1] - c.green()) + np.abs(a[:, :, 2] - c.red())
    return int((d <= tol).sum())


def _peaks(n=4000):
    env = np.full(n, 200, dtype=np.uint8)
    return np.column_stack([env, env, env, env // 2])


# ---- palettes -------------------------------------------------------------------------------
def test_apply_swaps_tokens_and_keeps_light_values():
    assert theme.current_name() == "light" and theme.GROUND == "#d4ccc3" and theme.INK == "#141312"
    theme.apply("dark")
    assert theme.current_name() == "dark"
    assert theme.GROUND == theme.DARK["GROUND"] != theme.LIGHT["GROUND"]
    assert theme.INK != "#141312" and theme.INK != "#ffffff"          # low-glare text, not pure white
    assert theme.DARK["GROUND"] in theme.STYLESHEET and theme.LIGHT["GROUND"] not in theme.STYLESHEET
    assert theme.CUE_COLORS[0] == "#ff6a1a" and theme.S2 == "#ff6a1a"    # identity colours stay vivid
    theme.apply("nonsense")
    assert theme.current_name() == "light"


def test_loop_and_meter_tokens_exist_in_both_palettes():
    for pal in (theme.LIGHT, theme.DARK):
        for name in ("LOOP", "LOOP_TEXT", "METER_HOT", "METER_CLIP"):
            assert QColor(pal[name]).isValid()
        g = QColor(pal["LOOP"])
        assert g.green() > g.red() + 60 and g.green() > g.blue() + 60   # a clear green
        hot, clip = QColor(pal["METER_HOT"]), QColor(pal["METER_CLIP"])
        assert hot.red() > 200 and 100 < hot.green() < 200 and hot.blue() < 80   # orange
        assert clip.red() > 200 and clip.green() < 100 and clip.blue() < 100     # red


def test_color_map_round_trips_stylesheets():
    there = theme.color_map("light", "dark")
    back = theme.color_map("dark", "light")
    for key in ("GROUND", "TILE", "RAISED", "PAPER", "WELL", "GROOVE", "INK", "MUTE", "SOFT", "LOOP", "WAVE_LOW"):
        text = f"color:{theme.LIGHT[key]};"
        assert theme.remap_text(theme.remap_text(text, there), back) == text
        assert theme.remap_text(text, there) == f"color:{theme.DARK[key]};"


def test_stored_cue_colour_follows_palette():
    stored = theme.LIGHT_CUE[6]
    theme.apply("dark")
    assert theme.cue_color(stored) == theme.DARK_CUE[6] and theme.cue_color(None) == theme.CUE_COLORS[0]
    assert theme.cue_color("#123456") == "#123456"


# ---- persistence ----------------------------------------------------------------------------
def test_ui_theme_default_light_and_persisted():
    assert AppSettings().ui_theme == "light"
    s = AppSettings()
    s.ui_theme = "dark"
    s.save()
    assert AppSettings.load().ui_theme == "dark"
    s.ui_theme = "bogus"
    s.save()
    assert AppSettings.load().ui_theme == "light"


def test_a_fresh_install_starts_dark_and_an_existing_choice_is_kept(tmp_path):
    import json

    from moum_deck.library.paths import settings_path
    first = AppSettings.first_run("ja")
    assert first.ui_theme == "dark" and first.ui_language == "ja"
    first.save()
    assert AppSettings.load().ui_theme == "dark"
    path = settings_path()
    data = json.loads(path.read_text(encoding="utf-8"))
    data["ui_theme"] = "light"                      # someone who picked (or has always had) light
    path.write_text(json.dumps(data), encoding="utf-8")
    assert AppSettings.load().ui_theme == "light"
    del data["ui_theme"]                            # a file from before the dark theme existed
    path.write_text(json.dumps(data), encoding="utf-8")
    assert AppSettings.load().ui_theme == "light"


def test_the_first_start_writes_the_first_run_settings():
    # main() writes these when there is no settings file, before the window reads them
    import inspect

    from moum_deck import main as entry
    src = inspect.getsource(entry.main)
    assert "AppSettings.first_run(" in src and "settings_path().exists()" in src


# ---- live switching -------------------------------------------------------------------------
def _light_only_hexes() -> set[str]:
    light = {v.lower() for v in theme.LIGHT.values()} | {c.lower() for c in theme.LIGHT_CUE}
    dark = {v.lower() for v in theme.DARK.values()} | {c.lower() for c in theme.DARK_CUE}
    return light - dark


def _stale(widgets) -> list[str]:
    bad = _light_only_hexes()
    out = []
    for w in widgets:
        sheet = w.styleSheet().lower()
        out += [f"{type(w).__name__} stylesheet {h}" for h in bad if h in sheet]
        for k, v in vars(w).items():
            if isinstance(v, str) and v.lower() in bad:
                out.append(f"{type(w).__name__}.{k}={v}")
    return out


def test_live_switch_recolours_stored_colours(qtbot):
    host = QWidget()
    qtbot.addWidget(host)
    tile = Tile(theme.TILE, 12, host)
    tile.resize(40, 40)
    lbl = label("hello", 13, 700, theme.MUTE, parent=host)
    assert theme.LIGHT["TILE"] in (tile.color,) and theme.LIGHT["MUTE"] in lbl.styleSheet()
    assert switch_theme("dark") is True
    assert tile.color == theme.DARK["TILE"] and theme.DARK["MUTE"] in lbl.styleSheet()
    px = QColor(tile.grab().toImage().pixel(20, 20))
    assert px.name() == theme.DARK["TILE"]
    assert switch_theme("dark") is False
    switch_theme("light")
    assert tile.color == theme.LIGHT["TILE"]


def test_main_window_switch_live_persists_and_leaves_no_stale_widget(qtbot):
    from moum_deck.ui.main_window import MainWindow

    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    window._open_settings_dialog()            # build the pages that exist lazily too
    window.show_onboarding()
    window._show_main()
    window._set_ui_theme("dark")
    assert theme.current_name() == "dark"
    assert AppSettings.load().ui_theme == "dark"
    assert window.dark_mode_action.isChecked()
    assert window.settings_page.theme_segment.current() == "dark"
    assert theme.DARK["GROUND"] in window.styleSheet()
    from PySide6.QtWidgets import QApplication
    stale = _stale([w for w in QApplication.allWidgets() if w.window() is window])
    assert stale == []
    px = window.deck_widgets["1"].grab().toImage().pixel(3, 40)     # the deck tile, not the light one
    assert QColor(px).lightness() < 90
    window.dark_mode_action.setChecked(False)  # the menu toggle goes back
    assert theme.current_name() == "light" and AppSettings.load().ui_theme == "light"
    assert theme.LIGHT["GROUND"] in window.styleSheet()
    window.close()
    window.controller_manager.stop()
    window.usb_watcher.stop()
    window.audio_engine.close()
    window.library.close_all()


def test_main_window_starts_in_saved_theme(qtbot):
    from moum_deck.ui.main_window import MainWindow

    s = AppSettings()
    s.ui_theme = "dark"
    s.save()
    window = MainWindow()
    qtbot.addWidget(window)
    assert theme.current_name() == "dark" and window.dark_mode_action.isChecked()
    window.close()
    window.controller_manager.stop()
    window.usb_watcher.stop()
    window.audio_engine.close()
    window.library.close_all()


def test_switched_deck_looks_like_a_deck_built_in_dark(qtbot):
    """Pixel comparison: a deck built in light then switched == a deck built in dark."""
    from moum_deck.ui.deck_widget import DeckWidget

    def build():
        d = DeckWidget("A", accent_color=theme.S2)
        qtbot.addWidget(d)
        d.resize(700, 420)
        d.set_track_info("Harbour Lights", "Neon Tidal", "8A", theme.ART_COLORS[1])
        d.set_loop_info(4.0, True)
        d.show()
        return d

    live = build()
    switch_theme("dark")
    fresh = build()
    a, b = _arr(live.grab().toImage()), _arr(fresh.grab().toImage())
    assert a.shape == b.shape
    diff = (np.abs(a.astype(int) - b.astype(int)).sum(axis=2) > 24).sum()
    assert diff == 0, f"{diff} pixels differ between the switched and the freshly built dark deck"


# ---- waveform -------------------------------------------------------------------------------
def _wave(qtbot, zoomed: bool) -> WaveformWidget:
    wf = WaveformWidget(zoomed=zoomed)
    qtbot.addWidget(wf)
    wf.resize(600, 80)
    wf.set_waveform(_peaks(), 0.01, 40.0)
    wf.show()
    return wf


def test_waveform_chunk_cache_dropped_on_switch(qtbot):
    wf = _wave(qtbot, True)
    wf.set_playback_state(10.0, [], [])
    light_img = wf.grab().toImage()
    assert len(wf._chunks) > 0
    assert _count(light_img, theme.LIGHT["TILE"]) > 100       # lane colour of the light palette
    switch_theme("dark")
    assert len(wf._chunks) == 0 and wf.background == theme.DARK["TILE"]
    dark_img = wf.grab().toImage()
    assert _count(dark_img, theme.LIGHT["TILE"]) == 0 and _count(dark_img, theme.LIGHT["WAVE_LOW"], 0) == 0
    assert _count(dark_img, theme.DARK["TILE"]) > 100


@pytest.mark.parametrize("name", ["light", "dark"])
@pytest.mark.parametrize("zoomed", [True, False])
def test_active_loop_is_drawn_green(qtbot, name, zoomed):
    switch_theme(name)
    wf = _wave(qtbot, zoomed)
    wf.set_playback_state(10.0, [], [], None)
    without = wf.grab().toImage()
    wf.set_playback_state(10.0, [], [], (10.0, 12.0) if zoomed else (8.0, 20.0))
    with_loop = wf.grab().toImage()
    solid = theme.LOOP
    assert _count(without, solid) == 0
    assert _count(with_loop, solid) > 50              # the loop edges / bar in the LOOP green
    # and the translucent tint over the waveform is green-dominant
    a = _arr(with_loop).astype(int)
    green = (a[:, :, 1] > a[:, :, 2] + 25) & (a[:, :, 1] > a[:, :, 0] + 25)
    assert green.sum() > 500


def test_deck_loop_readout_turns_green_when_active(qtbot):
    from moum_deck.ui.deck_widget import DeckWidget

    d = DeckWidget("A")
    qtbot.addWidget(d)
    d.set_loop_info(4.0, False)
    assert theme.LOOP_TEXT not in d.loop_status_label.styleSheet()
    d.set_loop_info(4.0, True)
    assert theme.LOOP_TEXT in d.loop_status_label.styleSheet()
    switch_theme("dark")
    assert theme.DARK["LOOP_TEXT"] in d.loop_status_label.styleSheet()
    assert d.pad_buttons[0].loop_on is False
    d.pad_buttons[4].set_content("beats", "4", None, True, selected=True, loop_on=True)
    d.resize(700, 420)
    d.show()
    img = d.pad_buttons[4].grab().toImage()
    assert _count(img, theme.DARK["LOOP"]) > 200


# ---- meters ---------------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["light", "dark"])
def test_meter_full_scale_is_red_at_top_quiet_has_none(qtbot, name):
    switch_theme(name)
    m = Meter(8)
    qtbot.addWidget(m)
    m.resize(8, 150)
    m.show()
    m.set_db(0.0)
    full = m.grab().toImage()
    assert _count(full, theme.METER_CLIP) > 0
    assert _count(full, theme.METER_HOT) > 0              # orange band below the red top
    top = _arr(full)[1:4, 3:5].reshape(-1, 4).astype(int)  # the top rows are red, not ink
    c = QColor(theme.METER_CLIP)
    assert (np.abs(top[:, 2] - c.red()) < 40).all()
    m.set_db(-30.0)
    quiet = m.grab().toImage()
    assert _count(quiet, theme.METER_CLIP) == 0 and _count(quiet, theme.METER_HOT) == 0
    assert _count(quiet, theme.INK) > 0
    m.set_db(-3.0)                                        # hot: orange, not red
    hot = m.grab().toImage()
    assert _count(hot, theme.METER_HOT) > 0 and _count(hot, theme.METER_CLIP) == 0
