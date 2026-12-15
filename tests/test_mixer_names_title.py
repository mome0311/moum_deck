"""UX P1-3 / P1-4 on 1366x768 screens: the 2-deck mixer keeps its knob names, and a deck's
title wraps onto a second line instead of being cut (the full text is in the tooltip)."""
import pytest

from moum_deck.ui.mixer_widget import ChannelStripWidget
from moum_deck.ui.widgets import TwoLineHeading

TITLE, ARTIST = "Deep Current (Extended Mix)", "Marie Okabe & The Night Shift"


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
    for _ in range(2):
        w.resize(*size)
        qtbot.wait(150)
    return w


def _strips(w):
    return [s for s in w.mixer_widget.findChildren(ChannelStripWidget) if s.isVisible()]


def _top(widget, ancestor):
    return widget.mapTo(ancestor, widget.rect().topLeft()).y()


def _bottom(widget, ancestor):
    return widget.mapTo(ancestor, widget.rect().bottomLeft()).y()


@pytest.mark.parametrize("size", [(1366, 700), (1920, 1080)])
def test_two_deck_mixer_names_its_knobs(qtbot, size):
    w = _window(qtbot, 2, "columns", size)
    try:
        strips = _strips(w)
        assert len(strips) == 2
        for strip in strips:
            for i, (lbl, knob) in enumerate(zip(strip.knob_labels, strip.knobs)):
                assert not lbl.isHidden(), f"{lbl.text()} is hidden at {size}"
                assert lbl.width() >= lbl.sizeHint().width() - 1, f"{lbl.text()} is cut"
                assert _top(lbl, strip) >= _bottom(knob, strip), f"{lbl.text()} overlaps its knob"
                if i + 1 < len(strip.knobs):
                    assert _bottom(lbl, strip) < _top(strip.knobs[i + 1], strip), f"{lbl.text()} runs into the next knob"
            assert _bottom(strip.pfl_button, strip) <= strip.height()
            assert not strip.badge.isHidden()
    finally:
        _close(w)


def test_two_deck_channel_faders_keep_their_travel_at_1366(qtbot):
    w = _window(qtbot, 2, "columns", (1366, 700))
    try:
        for strip in _strips(w):
            assert strip.volume.height() >= 160, strip.volume.height()
    finally:
        _close(w)


def test_a_strip_only_drops_the_names_when_very_short(qtbot):
    from PySide6.QtWidgets import QWidget

    host = QWidget()                 # a child can be given less than its layout asks for
    qtbot.addWidget(host)
    host.resize(120, 400)
    strip = ChannelStripWidget("A", parent=host)
    strip.set_compact(False)
    host.show()
    for height, names, readout in ((340, True, True), (220, True, False), (170, False, False)):
        strip.setGeometry(0, 0, 100, height)
        qtbot.wait(30)
        assert all(not lbl.isHidden() for lbl in strip.knob_labels) is names, height
        assert (not strip.gain_readout.isHidden()) is readout, height
        assert not strip.badge.isHidden()
    strip.setGeometry(0, 0, 100, 340)           # back to full size: the deck letter returns to the top
    qtbot.wait(30)
    assert _top(strip.badge, strip) < _top(strip.gain_knob, strip)


def test_a_long_title_wraps_and_the_tooltip_has_it_all(qtbot):
    h = TwoLineHeading("", "", 18, wrap_first=True)
    qtbot.addWidget(h)
    h.resize(180, h.height())
    h.set_hint("Drag onto a playlist to add this track.")
    h.set_lines(TITLE, ARTIST)
    lines = [t for t, _ in h.shown_lines()]
    assert lines == ["Deep Current", "(Extended Mix)"]
    assert TITLE in h.toolTip() and ARTIST in h.toolTip()
    assert "Drag onto a playlist" in h.toolTip()


def test_a_title_that_fits_keeps_the_artist_line(qtbot):
    h = TwoLineHeading("", "", 18, wrap_first=True)
    qtbot.addWidget(h)
    h.resize(180, h.height())
    h.set_hint("hint")
    h.set_lines("Velvet", "Kaito")
    assert [t for t, _ in h.shown_lines()] == ["Velvet", "Kaito"]
    assert h.toolTip() == "hint"


def test_a_japanese_title_wraps_by_character(qtbot):
    h = TwoLineHeading("", "", 18, wrap_first=True)
    qtbot.addWidget(h)
    h.resize(120, h.height())
    title = "夜明けの渋谷を走るための長い曲名"
    h.set_lines(title, "アーティスト")
    first, second = (t for t, _ in h.shown_lines())
    assert first and second
    assert (first + second).rstrip("…") and title.startswith(first)


def test_the_deck_title_is_shown_in_full_at_1366(qtbot):
    w = _window(qtbot, 2, "columns", (1366, 700))
    try:
        for dw in (w.deck_widgets["1"], w.deck_widgets["2"]):
            dw.set_track_info(TITLE, ARTIST, "8A")
            qtbot.wait(50)
            shown = " ".join(t for t, _ in dw.heading.shown_lines())
            assert shown == TITLE, shown
            assert ARTIST in dw.heading.toolTip()
    finally:
        _close(w)
