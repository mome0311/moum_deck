"""UX audit P1-7: status bar notices in four levels (ui/notices.py)."""
import time

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QMainWindow

from moum_deck.ui import notices as nt
from moum_deck.ui import theme


@pytest.fixture
def bar(qtbot, request):
    w = QMainWindow()
    qtbot.addWidget(w)
    w.resize(600, 200)
    w.show()
    request.node.window = w                # keep the window alive for the test
    yield w.statusBar(), nt.Notices(w.statusBar())


def test_levels_have_one_time_each_and_rise_with_weight():
    times = [nt.DURATION_MS[level] for level in nt.LEVELS]
    assert times == sorted(times) and len(set(times)) == 4


def test_a_warning_is_not_written_over_by_a_lighter_notice(bar, qtbot):
    b, n = bar
    n.show("Partner PC could not start", "error", ms=300)
    assert not n.show("Dark mode", "info")
    assert b.currentMessage() == "Partner PC could not start"
    qtbot.waitUntil(lambda: b.currentMessage() == "Dark mode", timeout=2000)   # it waited its turn
    assert n.level == "info"


def test_a_heavier_notice_replaces_a_lighter_one(bar):
    b, n = bar
    n.show("Loading", "info", ms=0)
    assert n.show("Scan stopped part way", "warn")
    assert b.currentMessage() == "Scan stopped part way" and n.level == "warn"


def test_each_level_has_its_colour_and_info_the_bar_grey(bar):
    b, n = bar
    for level in ("done", "warn", "error"):
        n.show(level, level)
        assert nt.level_color(level) in b.styleSheet()
        n.clear()
    n.show("plain", "info")
    assert b.styleSheet() == ""
    assert nt.level_color("error") == theme.METER_CLIP


def test_a_click_puts_a_warning_away(bar, qtbot):
    b, n = bar
    n.show("Hot cues are full", "warn")
    qtbot.mouseClick(b, Qt.LeftButton, pos=QPoint(10, 5))
    assert b.currentMessage() == "" and n.level is None


def test_the_full_text_is_in_the_tooltip(bar):
    b, n = bar
    long = "x" * 400
    n.show(long, "warn")
    assert b.toolTip() == long


def test_a_direct_write_to_the_bar_is_left_alone(bar):
    b, n = bar
    n.show("Careful", "warn")
    b.showMessage("Loaded 12 tracks")
    assert n.level is None and b.styleSheet() == ""
    assert n.show("Dark mode", "info")


def test_the_window_uses_the_levels(qapp):
    from moum_deck.ui.main_window import MainWindow
    w = MainWindow()
    try:
        w.notify("Audio buffer auto-adjust failed: 2048", "error")
        w.notify("Hot cue 1 deleted", "info")
        assert "failed" in w.statusBar().currentMessage()
        w.notices.clear()
        assert w.statusBar().currentMessage() == ""
    finally:
        w.close(); w.controller_manager.stop(); w.usb_watcher.stop(); w.audio_engine.close(); w.library.close_all()


def test_a_notice_that_waited_shows_for_its_own_time_counted_from_when_it_is_shown(bar, qtbot):
    """A 12 s warning that came during a 20 s error was used up by the wait: it never showed."""
    b, n = bar
    n.show("It failed", "error", ms=300)
    assert not n.show("Hot cues are full", "warn", ms=500)       # comes in during the error
    qtbot.waitUntil(lambda: b.currentMessage() == "Hot cues are full", timeout=2000)
    assert n.level == "warn"
    qtbot.wait(350)                                              # still there: its 500 ms started now
    assert b.currentMessage() == "Hot cues are full"
    qtbot.waitUntil(lambda: b.currentMessage() == "", timeout=2000)


def test_a_waiting_notice_is_not_written_over_by_a_later_lighter_one(bar, qtbot):
    b, n = bar
    n.show("It failed", "error", ms=300)
    n.show("Hot cues are full", "warn", ms=2000)
    n.show("Dark mode", "info", ms=2000)                         # later, but lighter
    qtbot.waitUntil(lambda: b.currentMessage() == "Hot cues are full", timeout=2000)
    assert n.level == "warn"


def test_among_equal_levels_the_newest_waiting_notice_shows(bar, qtbot):
    b, n = bar
    n.show("It failed", "error", ms=300)
    n.show("Loading A", "info", ms=2000)
    n.show("Loading B", "info", ms=2000)
    qtbot.waitUntil(lambda: b.currentMessage() == "Loading B", timeout=2000)


def test_a_long_queue_keeps_the_newest(bar):
    b, n = bar
    n.show("It failed", "error", ms=0)
    for i in range(20):
        n.show(f"note {i}", "info", ms=0)
    assert len(n._waiting) == nt.MAX_WAITING and n._waiting[-1][0] == "note 19"
