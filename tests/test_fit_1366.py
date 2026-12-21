"""1366x768 laptop screens (UX P1-1/2): the window fits the screen and the library keeps
rows. A maximised window there has about 1366x700 of client area (taskbar + title bar)."""
import pytest

from moum_deck.ui.library_widget import ROW_H


def _close(w):
    w.close()
    w.controller_manager.stop()
    w.usb_watcher.stop()
    w.audio_engine.close()
    w.library.close_all()


def _window(qtbot, count, layout, size):
    from moum_deck.ui.main_window import MainWindow

    w = MainWindow()
    qtbot.addWidget(w)
    w.settings.deck_count, w.settings.ui_layout = count, layout
    w._apply_layout()
    w.show()
    w.statusBar().showMessage("status")   # an empty status bar adds nothing to the minimum height, a message adds 22 px
    for deck_id, dw in w.deck_widgets.items():     # a loaded deck's texts
        dw.heading.set_lines("Deep Current (Extended Mix)", "Some Artist")
        dw.bpm_label.setText("128.00")
        dw.remain_label.setText("−3:29")
        dw.key_tag.setText("8A")
    for _ in range(2):          # the first resize may only turn the short-screen spacing on
        w.resize(*size)
        qtbot.wait(150)
    return w


def _rows(w) -> float:
    return w.library_widget.table.viewport().height() / ROW_H


def test_two_decks_fit_a_1366x768_screen_and_show_five_library_rows(qtbot):
    w = _window(qtbot, 2, "columns", (1366, 700))
    try:
        assert w.minimumSizeHint().height() <= 700
        assert w.height() == 700
        assert _rows(w) >= 5.0, f"{_rows(w):.1f} rows"
        for dw in (w.deck_widgets["1"], w.deck_widgets["2"]):
            for cue in (dw.cue_button, dw.play_button):
                assert cue.geometry().bottom() <= cue.parentWidget().height()
            for pad in dw.pad_buttons:
                assert pad.mapTo(dw, pad.rect().bottomRight()).y() <= dw.height(), "a pad below its card"
        mixer = w.mixer_widget
        assert mixer.crossfader.mapTo(mixer, mixer.crossfader.rect().bottomLeft()).y() <= mixer.height()
    finally:
        _close(w)


def test_two_decks_in_rows_show_five_library_rows_on_a_1366x768_screen(qtbot):
    w = _window(qtbot, 2, "rows", (1366, 700))
    try:
        assert w.minimumSizeHint().height() <= 700
        assert w.height() == 700
        assert _rows(w) >= 5.0, f"{_rows(w):.1f} rows"
        for dw in (w.deck_widgets["1"], w.deck_widgets["2"]):
            for pad in dw.pad_buttons:
                assert pad.mapTo(dw, pad.rect().bottomRight()).y() <= dw.height(), "a pad below its card"
            assert dw.play_button.mapTo(dw, dw.play_button.rect().bottomRight()).y() <= dw.height()
            assert dw.pad_buttons[4].geometry().top() >= dw.pad_buttons[0].geometry().bottom(), "pad rows overlap"
    finally:
        _close(w)


def test_four_decks_fit_the_screen_with_the_taskbar(qtbot):
    w = _window(qtbot, 4, "columns", (1366, 700))
    try:
        assert w.minimumSizeHint().height() <= 700        # like two decks: fits a maximised 1366x768 window
        assert _rows(w) >= 2.0
        # the channel faders keep their travel (they were squeezed to ~50 px here before)
        for letter in ("A", "B", "C", "D"):
            assert w.mixer_widget.channel_strips[letter].volume.height() >= 70
    finally:
        _close(w)


def test_lane_badges_fit_their_lanes_on_a_short_screen(qtbot):
    w = _window(qtbot, 4, "columns", (1366, 700))
    try:
        for deck_id in ("1", "2", "3", "4"):
            lane = w.zoom_row_widgets[deck_id]
            assert w._lane_badges[deck_id].height() <= lane.height() + 1
            assert w._lane_bpm[deck_id].sizeHint().height() <= lane.height() + 2
    finally:
        _close(w)


@pytest.mark.parametrize("count", [2, 4])
def test_a_tall_window_keeps_the_full_size_spacing(qtbot, count):
    w = _window(qtbot, count, "columns", (1920, 1080))
    try:
        assert w.header.height() == 104
        assert w._outer_layout.contentsMargins().bottom() == 24
        assert all(lay.spacing() == 16 for lay in w._gap_layouts)
        assert w.library_widget.heading._px == 20
    finally:
        _close(w)


def test_going_back_to_a_tall_window_restores_the_spacing(qtbot):
    w = _window(qtbot, 2, "columns", (1366, 700))
    try:
        assert w._outer_layout.contentsMargins().bottom() < 24 and w.header.height() == 56
        w.resize(1600, 900)
        qtbot.wait(150)
        assert w._outer_layout.contentsMargins().bottom() == 24 and w.header.height() == 76
        assert w.library_widget.search_box.height() == 38
    finally:
        _close(w)


def test_four_decks_with_a_partner_fit_a_1366x700_window_and_the_name_moves_to_the_header(qtbot):
    from moum_deck.partner import protocol as pr
    w = _window(qtbot, 2, "columns", (1366, 700))
    try:
        w._partner = type("S", (), {"connected": True, "send_state": lambda *a: None,
                                    "send_wave": lambda *a: None, "stop": lambda *a: None})()
        w._on_partner_event({"type": "connected", "peer_id": pr.new_id(), "peer_name": "Bob PC", "role": "initiator"})
        for _ in range(2):
            w.resize(1366, 700)
            qtbot.wait(150)
        assert w._partner_decks_on and w.minimumSizeHint().height() <= 700 and w.height() == 700
        assert _rows(w) >= 2.0, f"{_rows(w):.1f} rows"
        assert not w.partner_strip.isVisible()
        assert w.header.partner_chip.isVisible() and "Bob PC" in w.header.partner_chip.text()
        w.resize(1920, 1080)
        qtbot.wait(150)
        assert w.partner_strip.isVisible() and not w.header.partner_chip.isVisible()
    finally:
        w._partner = None
        _close(w)
