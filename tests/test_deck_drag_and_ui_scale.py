"""DEC-96: load by dropping a library row on the beat-matching strip (top waveforms), drag a
deck's loaded track onto a playlist, and the interface size setting (QT_SCALE_FACTOR)."""
import numpy as np
import pytest
import soundfile as sf
from PySide6.QtCore import QEvent, QMimeData, QPointF, Qt
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QMouseEvent
from PySide6.QtWidgets import QApplication

from moum_deck import config
from moum_deck.config import UI_SCALES, AppSettings, normalize_ui_scale
from moum_deck.library.scanner import scan_folder
from moum_deck.ui import deck_drag
from moum_deck.ui.library_widget import DECK_MIME_TYPE, TRACK_MIME_TYPE
from moum_deck.ui.main_window import MainWindow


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
    yield w
    w.controller_manager.stop()
    w.usb_watcher.stop()
    w.audio_engine.close()
    w.library.close_all()


def _store(w):
    return w.library.stores["local"][0]


def _mime(fmt, data: bytes) -> QMimeData:
    m = QMimeData()
    m.setData(fmt, data)
    return m


def _enter(widget, mime, pos):
    """dragEnterEvent with `mime` (kept alive by the caller: the event does not own it)."""
    ev = QDragEnterEvent(pos, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    ev.ignore()
    widget.dragEnterEvent(ev)
    return ev.isAccepted()


def _drop(widget, mime, pos=QPointF(5, 5)):
    widget.dropEvent(QDropEvent(pos, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier))


def _load(qtbot, w, row, deck_id):
    w._on_load_to_deck(w.library_widget.model.track_at(row), deck_id)
    qtbot.waitUntil(lambda: getattr(w.audio_engine.mixer.decks[deck_id], "_resolved_track", None) is not None,
                    timeout=15000)
    qtbot.waitUntil(lambda: not w._loading, timeout=15000)


def _playlist(w, name):
    w._on_new_playlist_requested(name)
    return next(p.id for p in _store(w).list_playlists() if p.name == name)


def _tracks_of(w, pid):
    return next(p for p in _store(w).list_playlists() if p.id == pid).track_ids


# ---- top waveform lanes accept library rows -----------------------------------------------------
def test_dropping_a_row_on_a_top_waveform_lane_loads_that_deck(qtbot, window):
    lane = window.zoom_row_widgets["2"]
    assert lane.acceptDrops()
    mime = _mime(TRACK_MIME_TYPE, b"1")
    enter = QDragEnterEvent(lane.rect().center(), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    lane.dragEnterEvent(enter)
    assert enter.isAccepted() and window.zoom_waveforms["2"].drop_hint
    _drop(lane, mime)
    assert not window.zoom_waveforms["2"].drop_hint
    qtbot.waitUntil(lambda: window.audio_engine.mixer.decks["2"].track is not None, timeout=15000)
    assert window._loaded_tracks["2"][0] == window.library_widget.model.track_at(1).id


def test_a_lane_ignores_other_drags(qtbot, window):
    lane = window.zoom_row_widgets["1"]
    mime = _mime("text/plain", b"x")
    assert not _enter(lane, mime, lane.rect().center())


# ---- deck -> playlist ----------------------------------------------------------------------
def test_dropping_a_deck_on_a_sidebar_playlist_adds_its_track(qtbot, window):
    _load(qtbot, window, 2, "1")
    pid = _playlist(window, "Set")
    row = window.library_widget._sidebar_rows[f"playlist:{pid}"]
    _drop(row, _mime(DECK_MIME_TYPE, b"1"))
    loaded_id = window.audio_engine.mixer.decks["1"]._resolved_track.track.id
    assert _tracks_of(window, pid) == [loaded_id]
    assert "Set" in window.statusBar().currentMessage()
    _drop(window.library_widget._sidebar_rows[f"playlist:{pid}"], _mime(DECK_MIME_TYPE, b"1"))
    assert _tracks_of(window, pid) == [loaded_id]                  # no duplicate
    assert "already" in window.statusBar().currentMessage()


def test_deck_drop_goes_to_the_playlist_it_lands_on_not_the_selected_one(qtbot, window):
    _load(qtbot, window, 0, "2")
    a, b = _playlist(window, "A list"), _playlist(window, "B list")
    window.library_widget._select_sidebar(f"playlist:{a}", a, "A list")
    _drop(window.library_widget._sidebar_rows[f"playlist:{b}"], _mime(DECK_MIME_TYPE, b"2"))
    assert _tracks_of(window, a) == [] and len(_tracks_of(window, b)) == 1


def test_an_empty_deck_dropped_on_a_playlist_says_so(qtbot, window):
    pid = _playlist(window, "Empty")
    _drop(window.library_widget._sidebar_rows[f"playlist:{pid}"], _mime(DECK_MIME_TYPE, b"1"))
    assert _tracks_of(window, pid) == []
    assert "no track loaded" in window.statusBar().currentMessage()


def test_only_playlists_accept_deck_drags_in_the_sidebar(qtbot, window):
    _playlist(window, "P")
    mime = _mime(DECK_MIME_TYPE, b"1")
    for key, row in window.library_widget._sidebar_rows.items():
        assert _enter(row, mime, row.rect().center()) == key.startswith("playlist:"), key


def test_dropping_a_deck_on_the_track_list_of_an_open_playlist_adds_it(qtbot, window):
    _load(qtbot, window, 1, "1")
    table = window.library_widget.table
    mime = _mime(DECK_MIME_TYPE, b"1")
    assert not _enter(table, mime, table.viewport().rect().center())   # the collection: nothing to add to
    pid = _playlist(window, "Open")
    window.library_widget._select_sidebar(f"playlist:{pid}", pid, "Open")
    window._on_playlist_selected(pid)
    assert _enter(table, mime, table.viewport().rect().center())
    assert table._deck_drop_hover
    _drop(table, mime)
    assert not table._deck_drop_hover
    assert _tracks_of(window, pid) == [window.audio_engine.mixer.decks["1"]._resolved_track.track.id]


def test_deck_header_drags_only_when_a_track_is_loaded(qtbot, window, monkeypatch):
    dw = window.deck_widgets["1"]
    assert dw.drag_deck_id == "1" and dw.deck_drag_info() is None
    started = []
    monkeypatch.setattr(deck_drag, "start_deck_drag", lambda *a: started.append(a))

    def press_and_drag(widget):
        start = QPointF(10, 10)
        far = QPointF(10 + QApplication.startDragDistance() + 10, 10)
        for kind, pos, button, buttons in ((QEvent.MouseButtonPress, start, Qt.LeftButton, Qt.LeftButton),
                                           (QEvent.MouseMove, far, Qt.NoButton, Qt.LeftButton),
                                           (QEvent.MouseButtonRelease, far, Qt.LeftButton, Qt.NoButton)):
            ev = QMouseEvent(kind, pos, widget.mapToGlobal(pos), button, buttons, Qt.NoModifier)
            QApplication.sendEvent(widget, ev)

    press_and_drag(dw.heading)
    assert started == []                                # empty deck: nothing to drag
    _load(qtbot, window, 0, "1")
    qtbot.waitUntil(lambda: dw.deck_drag_info() is not None, timeout=5000)
    press_and_drag(dw.heading)
    press_and_drag(dw.badge)
    assert [a[1] for a in started] == ["1", "1"]
    assert started[0][2] == "A" and started[0][3]       # letter, title
    assert dw.heading.cursor().shape() == Qt.OpenHandCursor


def test_deck_drag_pixmap_and_mime(qtbot, window, monkeypatch):
    captured = {}

    class _FakeDrag:
        def __init__(self, source):
            pass

        def setMimeData(self, m):
            captured["mime"] = m

        def setPixmap(self, pm):
            captured["pm"] = pm

        def setHotSpot(self, p):
            pass

        def exec(self, *a):
            return Qt.CopyAction

    monkeypatch.setattr(deck_drag, "QDrag", _FakeDrag)
    deck_drag.start_deck_drag(window.deck_widgets["2"], "2", "B", "A rather long track title " * 5, "#3366ff")
    assert bytes(captured["mime"].data(DECK_MIME_TYPE)) == b"2"
    assert not captured["pm"].isNull() and captured["pm"].width() > 40


def test_deck_strip_cells_are_draggable_when_loaded(qtbot, window):
    strip = window.deck_strip
    strip.set_deck("1", title="Song", bpm=120.0, remain=60.0, fraction=0.5, playing=False, warning=False, loaded=True)
    strip.set_deck("2", title="", bpm=0.0, remain=0.0, fraction=0.0, playing=False, warning=False, loaded=False)
    assert strip._draggable("1") and not strip._draggable("2") and not strip._draggable(None)


# ---- interface size ----------------------------------------------------------------------
def test_ui_scale_is_normalised_and_saved(tmp_path):
    assert normalize_ui_scale(0.83) == 0.8
    assert normalize_ui_scale("1.25") == 1.25
    assert normalize_ui_scale(5) == max(UI_SCALES)
    for bad in (None, "x", float("nan"), -1, 0):
        assert normalize_ui_scale(bad) == 1.0
    s = AppSettings()
    assert s.ui_scale == 1.0
    s.ui_scale = 0.9
    s.save()
    assert AppSettings.load().ui_scale == 0.9


def test_apply_ui_scale_sets_qt_scale_factor_before_start(monkeypatch):
    from moum_deck import main as main_module
    monkeypatch.delenv("QT_SCALE_FACTOR", raising=False)
    s = AppSettings()
    s.ui_scale = 0.8
    s.save()
    assert main_module.apply_ui_scale() == 0.8
    import os
    assert os.environ["QT_SCALE_FACTOR"] == "0.8"
    monkeypatch.setenv("QT_SCALE_FACTOR", "1.5")               # the user's own setting wins
    assert main_module.apply_ui_scale() == 1.0 and os.environ["QT_SCALE_FACTOR"] == "1.5"
    monkeypatch.delenv("QT_SCALE_FACTOR")
    s.ui_scale = 1.0
    s.save()
    main_module.apply_ui_scale()
    assert "QT_SCALE_FACTOR" not in os.environ                 # 100%: leave Qt alone


def test_settings_size_segment_saves_and_asks_for_a_restart(qtbot, window, monkeypatch):
    monkeypatch.delenv("QT_SCALE_FACTOR", raising=False)
    window._open_settings_dialog()
    page = window.settings_page
    assert page.scale_segment.current() == "1"
    assert page.scale_restart_label.isHidden()
    page.scale_segment.buttons["0.8"].click()
    assert window.settings.ui_scale == 0.8 and AppSettings.load().ui_scale == 0.8
    assert not page.scale_restart_label.isHidden()
    page.scale_segment.buttons["1"].click()
    assert page.scale_restart_label.isHidden()
    assert config.normalize_ui_scale(AppSettings.load().ui_scale) == 1.0
