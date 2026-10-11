"""Headless UI smoke tests (T_ENVIRONMENT §7: QT_QPA_PLATFORM=offscreen, no hardware).

Covers the A_CONVENTIONS §3 minimum: app launches, and neither controller nor USB
hardware being absent crashes anything.
"""
from moum_deck.ui.main_window import MainWindow


def test_main_window_launches_and_closes_without_hardware(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)

    assert set(window.deck_widgets.keys()) == {"1", "2", "3", "4"}
    assert window.audio_engine.mixer.decks["1"] is not None

    window.close()
    window.controller_manager.stop()
    window.usb_watcher.stop()
    window.audio_engine.close()
    window.library.close_all()


def test_default_key_binding_toggles_deck_play(qtbot, tmp_path):
    import numpy as np
    import soundfile as sf
    from PySide6.QtCore import Qt

    window = MainWindow()
    qtbot.addWidget(window)
    with qtbot.waitActive(window):
        window.show()

    sr = 44100
    sig = (0.3 * np.sin(2 * np.pi * 440 * np.arange(sr) / sr)).astype("float32")
    path = tmp_path / "t.wav"
    sf.write(str(path), np.column_stack([sig, sig]), sr)
    from moum_deck.audio.decode import load_audio
    window.audio_engine.mixer.decks["1"].load(load_audio(path), track_title="Test")

    assert window.audio_engine.mixer.decks["1"].playing is False
    qtbot.keyClick(window, Qt.Key_Q)  # default binding: deck 1 play/pause
    assert window.audio_engine.mixer.decks["1"].playing is True

    window.close()
    window.controller_manager.stop()
    window.usb_watcher.stop()
    window.audio_engine.close()
    window.library.close_all()


def test_play_button_click_toggles_deck_state(qtbot, tmp_path):
    import numpy as np
    import soundfile as sf

    window = MainWindow()
    qtbot.addWidget(window)

    sr = 44100
    sig = (0.3 * np.sin(2 * np.pi * 440 * np.arange(sr) / sr)).astype("float32")
    path = tmp_path / "t.wav"
    sf.write(str(path), np.column_stack([sig, sig]), sr)

    from moum_deck.audio.decode import load_audio
    loaded = load_audio(path)
    window.audio_engine.mixer.decks["1"].load(loaded, track_title="Test")

    assert window.audio_engine.mixer.decks["1"].playing is False
    qtbot.mouseClick(window.deck_widgets["1"].play_button, __import__("PySide6").QtCore.Qt.LeftButton)
    assert window.audio_engine.mixer.decks["1"].playing is True

    window.close()
    window.controller_manager.stop()
    window.usb_watcher.stop()
    window.audio_engine.close()
    window.library.close_all()


def _close(window):
    window.close()
    window.controller_manager.stop()
    window.usb_watcher.stop()
    window.audio_engine.close()
    window.library.close_all()


def test_layout_switches_between_columns_rows_and_deck_counts(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    assert window.settings.ui_layout == "columns" and window.settings.deck_count == 2
    assert window.deck_widgets["1"].variant == "column"
    assert not window.deck_widgets["3"].isVisibleTo(window)

    window._set_deck_count(4)
    assert window.deck_widgets["3"].isVisibleTo(window)
    assert window.deck_widgets["1"].variant == "column_compact"
    assert window.mixer_widget._order == ["C", "A", "B", "D"]

    window._set_ui_layout("rows")
    assert window.deck_widgets["4"].variant == "row_compact"
    assert not window.wave_strip.isVisibleTo(window)

    window._set_deck_count(2)
    assert window.deck_widgets["2"].variant == "row"
    assert window.mixer_widget._order == ["A", "B"]

    # the choice is persisted (isolated app-data dir, see conftest)
    from moum_deck.config import AppSettings
    saved = AppSettings.load()
    assert saved.ui_layout == "rows" and saved.deck_count == 2
    _close(window)


def test_settings_page_done_applies_and_returns(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    window._open_settings_dialog()
    assert window.stack.currentWidget() is window.settings_page
    window.settings_page.buffer_segment.buttons["512"].click()
    window.settings_page.done_button.click()
    assert window.stack.currentWidget() is window.main_page
    _close(window)


def test_on_screen_cue_and_phones_drive_the_routed_bus(qtbot):
    """The on-screen CUE / PHONES controls must act on the cue bus the engine outputs
    (the master-output controller's), not an unrouted "slot1" bus."""
    from moum_deck.config import ControllerConfig

    window = MainWindow()
    qtbot.addWidget(window)
    window.settings.controllers = [ControllerConfig(controller_id="hid:s2mk3", kind="s2mk3", is_master_output=True)]
    window._toggle_pfl("1", True)
    window._set_headphone_volume("slot1", 0.3)
    assert "hid:s2mk3" in window.audio_engine.mixer.channels["1"].cue_controllers
    assert window.audio_engine.mixer.cue_buses["hid:s2mk3"].volume == 0.3
    assert "slot1" not in window.audio_engine.mixer.channels["1"].cue_controllers
    _close(window)


def test_on_screen_mixer_follows_the_engine(qtbot):
    """Hardware moves (applied to the engine by the controller session) must show up on
    the on-screen knobs/faders, and must not be echoed back as UI changes."""
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    mixer = window.audio_engine.mixer
    deck = mixer.decks["1"]
    deck.eq.low_gain = -1.0
    deck.trim_gain = 1.5
    mixer.channels["1"].volume = 0.25
    strip = window.mixer_widget.channel_strips["A"]
    seen = []
    strip.volume_changed.connect(seen.append)
    window._sync_mixer_from_engine(["1", "2"])
    assert strip.low_knob.value() == 0.0
    assert abs(strip.gain_knob.value() - 0.75) < 1e-6
    assert abs(strip.volume.value() - 0.25) < 1e-6
    assert seen == []                      # no feedback loop into the engine
    _close(window)


def test_controller_hot_cue_edits_are_saved_to_the_library(qtbot, tmp_path):
    import numpy as np
    import soundfile as sf

    window = MainWindow()
    qtbot.addWidget(window)
    sr = 44100
    sig = (0.2 * np.sin(2 * np.pi * 220 * np.arange(sr * 3) / sr)).astype("float32")
    path = tmp_path / "t.wav"
    sf.write(str(path), np.column_stack([sig, sig]), sr)
    window._on_scan_folder(str(tmp_path))
    qtbot.waitUntil(lambda: window._job_kind is None, timeout=20000)   # scan runs in the background
    resolved = window._resolved_by_row[0]
    window._load_track_worker(resolved, "1")          # synchronous here
    qtbot.waitUntil(lambda: getattr(window.audio_engine.mixer.decks["1"], "_resolved_track", None) is not None,
                    timeout=10000)
    deck = window.audio_engine.mixer.decks["1"]
    deck._seek_sec(1.0)
    deck.set_hot_cue(2)                                 # what a controller pad press does
    window._refresh_deck_ui()
    saved = resolved.store.get_cue_points(resolved.track.id)
    assert [c.index for c in saved] == [2]
    _close(window)
