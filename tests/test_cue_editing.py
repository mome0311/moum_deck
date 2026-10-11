"""Hot cues can be added / deleted / moved / renamed / recoloured with the mouse and the
on-screen pads, not only with a controller."""
import numpy as np
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent

from moum_deck.audio.analysis import BeatGrid
from moum_deck.audio.decode import LoadedTrack
from moum_deck.audio.engine import Mixer

SR = 44100


def _deck(quantize=False):
    m = Mixer(["1", "2", "3", "4"])
    n = SR * 20
    sig = (0.2 * np.sin(2 * np.pi * 220 * np.arange(n) / SR)).astype("float32")
    d = m.decks["1"]
    d.load(LoadedTrack(samples=np.column_stack([sig, sig]), samplerate=SR, duration_sec=20.0, path="x"),
           beat_grid=BeatGrid(bpm=120.0, first_beat_sec=0.0, beat_period_sec=0.5))
    d.set_quantize(quantize)
    return d


def _mouse(kind, x, button=Qt.LeftButton, mods=Qt.NoModifier, y=10.0):
    return QMouseEvent(kind, QPointF(x, y), QPointF(x, y), button,
                       button if kind != QEvent.MouseButtonRelease else Qt.NoButton, mods)


def test_deck_cue_editing_methods():
    d = _deck()
    assert d.first_free_hot_cue() == 1
    assert d.set_hot_cue_at(1, 3.3)
    assert d.hot_cues[1].position_sec == 3.3
    assert d.set_hot_cue_at(2, 3.3, snap=True) and d.hot_cues[2].position_sec == 3.5   # nearest beat
    assert d.first_free_hot_cue() == 3
    assert d.move_hot_cue(1, 7.1, snap=True) and d.hot_cues[1].position_sec == 7.0
    assert d.move_hot_cue(1, 99.0) and d.hot_cues[1].position_sec == 20.0           # clamped to the track
    color = d.hot_cues[1].color
    assert d.rename_hot_cue(1, "  Drop  ") and d.hot_cues[1].name == "Drop" and d.hot_cues[1].color == color
    assert d.recolor_hot_cue(1, "#2bb673") and d.hot_cues[1].color == "#2bb673" and d.hot_cues[1].name == "Drop"
    assert not d.move_hot_cue(5, 1.0) and not d.rename_hot_cue(5, "x")              # no such cue
    for i in range(3, 9):
        d.set_hot_cue_at(i, float(i))
    assert d.first_free_hot_cue() is None


def test_pad_delete_x_shift_click_and_menu(qtbot):
    from moum_deck.ui.deck_widget import Pad
    pad = Pad(0)
    qtbot.addWidget(pad)
    pad.resize(80, 40)
    pad.editable, pad.assigned = True, True
    got = []
    pad.delete_requested.connect(lambda: got.append("delete"))
    pad.pressed.connect(lambda: got.append("press"))
    pad.menu_requested.connect(lambda pos: got.append("menu"))
    pad.mousePressEvent(_mouse(QEvent.MouseButtonPress, 30, mods=Qt.ShiftModifier))
    assert got == ["delete"]                                     # Shift+click: delete, no trigger
    pad._hover = True
    r = pad._delete_rect()
    pad.mousePressEvent(_mouse(QEvent.MouseButtonPress, r.center().x(), y=r.center().y()))
    assert got == ["delete", "delete"]                           # the x in the corner
    from PySide6.QtGui import QContextMenuEvent
    pad.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Mouse, QPoint(5, 5), QPoint(5, 5)))
    assert got[-1] == "menu"
    pad.editable = False                                         # loop / beat jump mode: plain pad
    pad.mousePressEvent(_mouse(QEvent.MouseButtonPress, 30, mods=Qt.ShiftModifier))
    assert "delete" not in got[3:]


def test_waveform_marker_drag_menu_and_double_click(qtbot):
    from moum_deck.ui.waveform_widget import WaveformWidget
    w = WaveformWidget(zoomed=True)
    qtbot.addWidget(w)
    w.resize(800, 100)
    w.duration_sec = 20.0
    w.position_sec = 5.0
    w.beat_times = [i * 0.5 for i in range(40)]
    w.cue_markers = [(5.0, "#ff6a1a", 1), (6.0, "#2f6bff", 2)]
    pps = w._zoom_pps(800)
    x1 = 400.0                                                   # cue 1 is at the playhead (centre)
    x2 = 400.0 + 1.0 * pps
    assert w.cue_at(x1 + 2) == 1 and w.cue_at(x2 - 3) == 2 and w.cue_at(x1 + pps / 2) is None
    dragged, finished, menus, adds = [], [], [], []
    w.cue_dragged.connect(lambda i, s, snap: dragged.append((i, round(s, 2), snap)))
    w.cue_drag_finished.connect(finished.append)
    w.cue_menu_requested.connect(lambda i, s, pos: menus.append((i, round(s, 2))))
    w.cue_add_requested.connect(lambda s: adds.append(round(s, 2)))
    w.mousePressEvent(_mouse(QEvent.MouseButtonPress, x1))
    w.mouseMoveEvent(_mouse(QEvent.MouseMove, x1 + pps * 0.5, button=Qt.NoButton))
    w.mouseMoveEvent(_mouse(QEvent.MouseMove, x1 + pps * 0.5, button=Qt.NoButton, mods=Qt.ShiftModifier))
    w.mouseReleaseEvent(_mouse(QEvent.MouseButtonRelease, x1 + pps * 0.5))
    assert dragged == [(1, 5.5, True), (1, 5.5, False)] and finished == [1]
    from PySide6.QtGui import QContextMenuEvent
    w.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Mouse, QPoint(int(x2), 10), QPoint(0, 0)))
    w.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Mouse, QPoint(100, 10), QPoint(0, 0)))
    assert menus[0][0] == 2 and menus[1][0] == 0
    w.mouseDoubleClickEvent(_mouse(QEvent.MouseButtonDblClick, x1 - pps))   # blank spot 1 s earlier
    assert adds == [4.0]
    w.grid_edit = True                                           # GRID mode: the lane drags the grid instead
    w.mouseDoubleClickEvent(_mouse(QEvent.MouseButtonDblClick, x1 - pps))
    assert adds == [4.0]


def test_window_wires_pad_and_waveform_cue_editing(qtbot):
    from moum_deck.ui.main_window import MainWindow
    w = MainWindow()
    try:
        deck = w.audio_engine.mixer.decks["1"]
        n = SR * 20
        sig = (0.2 * np.sin(2 * np.pi * 220 * np.arange(n) / SR)).astype("float32")
        deck.load(LoadedTrack(samples=np.column_stack([sig, sig]), samplerate=SR, duration_sec=20.0, path="x"),
                  beat_grid=BeatGrid(bpm=120.0, first_beat_sec=0.0, beat_period_sec=0.5))
        dw = w.deck_widgets["1"]
        lane = w.zoom_waveforms["1"]
        deck.set_quantize(False)
        lane.cue_add_requested.emit(3.2)                          # double-click on the waveform
        assert 1 in deck.hot_cues and abs(deck.hot_cues[1].position_sec - 3.2) < 1e-6
        deck.set_quantize(True)
        lane.cue_dragged.emit(1, 4.9, True)                       # drag with snap (quantize on)
        assert deck.hot_cues[1].position_sec == 5.0
        lane.cue_dragged.emit(1, 4.9, False)                      # Shift-drag: free
        assert abs(deck.hot_cues[1].position_sec - 4.9) < 1e-6
        dw.hotcue_delete_requested.emit(1)                        # pad's x / Shift+click
        assert 1 not in deck.hot_cues
        assert w._cues_signature(deck)[0] == ()
        deck.set_hot_cue_at(2, 1.0)
        before = w._cues_signature(deck)
        deck.rename_hot_cue(2, "Intro")
        assert w._cues_signature(deck) != before                  # a rename is saved too
    finally:
        w.close()
        w.controller_manager.stop()
        w.usb_watcher.stop()
        w.audio_engine.close()
        w.library.close_all()
