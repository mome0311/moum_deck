"""Rows layout on 1366x768 laptop screens (UX P1-1, P1-5): the window fits, the zoom waveform
keeps its width (it was squeezed to a few pixels by the jog wheel and the columns beside it) and
the hot cue pads stay inside their cards."""
import pytest

from moum_deck.ui.library_widget import ROW_H


def _close(w):
    w.close()
    w.controller_manager.stop()
    w.usb_watcher.stop()
    w.audio_engine.close()
    w.library.close_all()


def _window(qtbot, count, size):
    from moum_deck.ui.main_window import MainWindow

    w = MainWindow()
    qtbot.addWidget(w)
    w.settings.deck_count, w.settings.ui_layout = count, "rows"
    w._apply_layout()
    w.show()
    for dw in w.deck_widgets.values():        # a loaded deck's texts
        dw.heading.set_lines("Deep Current (Extended Mix)", "Some Artist")
        dw.bpm_label.setText("128.00")
        dw.remain_label.setText("−3:29")
        dw.key_tag.setText("8A")
    for _ in range(2):
        w.resize(*size)
        qtbot.wait(150)
    return w


def _visible_decks(w, count):
    return [w.deck_widgets[d] for d in (["1", "2", "3", "4"] if count == 4 else ["1", "2"])]


def _inside(widget, ancestor) -> bool:
    top_left = widget.mapTo(ancestor, widget.rect().topLeft())
    bottom_right = widget.mapTo(ancestor, widget.rect().bottomRight())
    return (top_left.x() >= 0 and top_left.y() >= 0
            and bottom_right.x() < ancestor.width() and bottom_right.y() < ancestor.height())


def _check_deck(dw, min_zoom):
    assert dw.zoom_waveform.width() >= min_zoom, f"zoom waveform {dw.zoom_waveform.width()} px"
    for pad in dw.pad_buttons:
        assert _inside(pad, pad.parentWidget()), f"pad {pad.geometry()} cut by {pad.parentWidget().size()}"
        assert _inside(pad, dw), "a pad outside its card"
    for btn in (dw.cue_button, dw.play_button):
        assert _inside(btn, dw), "CUE / PLAY outside the card"


@pytest.mark.parametrize("count, min_zoom", [(2, 180), (4, 200)])
def test_rows_fit_a_1366x700_screen(qtbot, count, min_zoom):
    w = _window(qtbot, count, (1366, 700))
    try:
        assert w.minimumSizeHint().height() <= 700
        assert w.height() == 700
        assert w.library_widget.table.viewport().height() / ROW_H >= 2.5
        for dw in _visible_decks(w, count):
            _check_deck(dw, min_zoom)
    finally:
        _close(w)


@pytest.mark.parametrize("count", [2, 4])
def test_rows_keep_the_full_size_look_at_1920x1080(qtbot, count):
    w = _window(qtbot, count, (1920, 1080))
    try:
        for dw in _visible_decks(w, count):
            _check_deck(dw, 500)
            if count == 2:
                assert dw.jog_wheel.width() == 232
                assert dw._row_lay.contentsMargins().left() == 20
                assert dw.cue_button.width() == 88
                assert not dw.loop_status_label.isHidden()
            else:
                assert dw.jog_wheel.width() == 104
                assert dw.pad_buttons[0].height() == 48
    finally:
        _close(w)


def test_back_to_a_tall_window_restores_the_rows_look(qtbot):
    w = _window(qtbot, 2, (1366, 700))
    try:
        for _ in range(2):
            w.resize(1920, 1080)
            qtbot.wait(150)
        dw = w.deck_widgets["1"]
        assert dw.jog_wheel.width() == 232
        assert dw.heading._px == 22
        assert dw.pad_buttons[0].height() == 40
    finally:
        _close(w)
