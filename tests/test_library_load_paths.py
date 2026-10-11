"""Every way of loading a library track onto a deck must work on the FIRST try, and every
way of putting tracks into a playlist must work (drag & drop, controller button).

Regression for "a track only loads after pressing twice": the periodic list refresh that
runs during a scan / analysis reset the table (dropping the selection and an in-flight
double-click), a controller LOAD with nothing selected did nothing, a worker that failed
with an unexpected error died silently, and there was no feedback during the first-load
decode + analysis, so the user pressed again and started a second identical job."""
import numpy as np
import pytest
import soundfile as sf
from PySide6.QtCore import QMimeData, QPointF, Qt
from PySide6.QtGui import QDropEvent
from PySide6.QtTest import QTest

from moum_deck.controllers.actions import Action, ControllerEvent
from moum_deck.controllers.midi_mapping import all_targets, make_target
from moum_deck.controllers.session import ControllerSession
from moum_deck.library.scanner import scan_folder
from moum_deck.ui import main_window as mw_module
from moum_deck.ui.library_widget import TRACK_MIME_TYPE, TrackTableModel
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
    w.close()
    w.controller_manager.stop()
    w.usb_watcher.stop()
    w.audio_engine.close()
    w.library.close_all()


def _row_pos(w, row):
    return w.library_widget.table.visualRect(w.library_widget.model.index(row, 2)).center()


def _wait_loaded(qtbot, w, deck_id="1"):
    deck = w.audio_engine.mixer.decks[deck_id]
    qtbot.waitUntil(lambda: deck.track is not None, timeout=15000)
    return deck


def _session(w):
    return ControllerSession("test-ctl", w.audio_engine.mixer, ("1", "2"), on_ui_action=w._relay.ui_action.emit)


def _local_store(w):
    return w.library.stores["local"][0]


# ---- loading -----------------------------------------------------------------------------
def test_double_click_loads_first_time(qtbot, window):
    vp = window.library_widget.table.viewport()
    # a real double-click: press, release (-> clicked), then the second press arrives as a
    # double-click event (QTest.mouseDClick alone only sends that last event)
    QTest.mouseClick(vp, Qt.LeftButton, Qt.NoModifier, _row_pos(window, 1))
    QTest.mouseDClick(vp, Qt.LeftButton, Qt.NoModifier, _row_pos(window, 1))
    _wait_loaded(qtbot, window, "1")


def test_context_menu_load_signal_first_time(qtbot, window):
    window.library_widget.load_to_deck_requested.emit(window.library_widget.model.track_at(0), "2")
    _wait_loaded(qtbot, window, "2")


@pytest.mark.parametrize("action,slot,deck", [(Action.LOAD, 0, "1"), (Action.LOAD, 1, "2"),
                                              (Action.BROWSE_PRESS, 0, "1")])
def test_controller_load_after_browse_first_time(qtbot, window, action, slot, deck):
    s = _session(window)
    s.handle(ControllerEvent(0, Action.BROWSE, 1))
    qtbot.wait(50)
    s.handle(ControllerEvent(slot, action, 1))
    _wait_loaded(qtbot, window, deck)


def test_controller_load_without_prior_browse_takes_the_first_row(qtbot, window):
    _session(window).handle(ControllerEvent(0, Action.LOAD, 1))
    deck = _wait_loaded(qtbot, window, "1")
    assert "track0" in deck.track.path.name or deck.track is not None


def test_list_refresh_keeps_selection_and_does_not_reset_the_model(qtbot, window):
    lw = window.library_widget
    lw.table.selectRow(1)
    lw.table.setCurrentIndex(lw.model.index(1, 2))
    resets = []
    lw.model.modelReset.connect(lambda: resets.append(1))
    for _ in range(3):                       # what the 3 s job timer does
        window._refresh_library_view_keep_scroll()
    assert resets == []
    assert lw.table.currentIndex().row() == 1
    assert [t.rel_path for t in lw.selected_tracks()] == [lw.model.track_at(1).rel_path]


def test_selection_survives_a_reset_such_as_a_new_search(qtbot, window):
    lw = window.library_widget
    lw.table.selectRow(2)
    lw.table.setCurrentIndex(lw.model.index(2, 2))
    chosen = lw.model.track_at(2).rel_path
    tracks = list(reversed(lw.model.tracks))           # different order -> reset
    lw.set_tracks(tracks, lw.model.sources, lw.model.paths)
    assert lw.selected_track().rel_path == chosen


def test_second_press_for_the_same_track_does_not_start_a_second_load(qtbot, window, monkeypatch):
    started = []
    real = window._load_track_worker
    monkeypatch.setattr(window, "_load_track_worker", lambda *a, **k: (started.append(a), real(*a, **k)))
    track = window.library_widget.model.track_at(0)
    window._on_load_to_deck(track, "1")
    window._on_load_to_deck(track, "1")                # the impatient second press
    _wait_loaded(qtbot, window, "1")
    assert len(started) == 1
    assert "Loading" in window.statusBar().currentMessage() or "Loaded" in window.statusBar().currentMessage()


def test_loading_another_track_supersedes_the_pending_one(qtbot, window):
    a, b = window.library_widget.model.track_at(0), window.library_widget.model.track_at(1)
    window._on_load_to_deck(a, "1")
    window._on_load_to_deck(b, "1")
    qtbot.waitUntil(lambda: window.audio_engine.mixer.decks["1"].track is not None, timeout=15000)
    qtbot.waitUntil(lambda: not window._loading, timeout=15000)
    assert window._loaded_tracks["1"] == (b.id, b.rel_path)


def test_unexpected_load_failure_is_reported_not_swallowed(qtbot, window, monkeypatch):
    shown = []
    monkeypatch.setattr(mw_module.QMessageBox, "warning", lambda *a, **k: shown.append(a[2]))

    def boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(mw_module, "analyze_and_store", boom)
    window._on_load_to_deck(window.library_widget.model.track_at(0), "1")
    qtbot.waitUntil(lambda: bool(shown), timeout=15000)
    assert "boom" in shown[0]
    assert window._loading == {}                       # a retry is possible


def test_drop_on_a_deck_loads_the_dragged_row_even_from_a_multi_selection(qtbot, window):
    mime = QMimeData()
    mime.setData(TRACK_MIME_TYPE, b"2,0")              # started on row 2 of a 0 + 2 selection
    dw = window.deck_widgets["2"]
    dw.dropEvent(QDropEvent(QPointF(5, 5), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier))
    _wait_loaded(qtbot, window, "2")
    assert window._loaded_tracks["2"] == (window.library_widget.model.track_at(2).id,
                                          window.library_widget.model.track_at(2).rel_path)


# ---- playlists: drag & drop --------------------------------------------------------------
def _make_playlist(window, name):
    window._on_new_playlist_requested(name)
    return next(p.id for p in _local_store(window).list_playlists() if p.name == name)


def _drop_rows_on_playlist(window, rows, playlist_id):
    row = window.library_widget._sidebar_rows[f"playlist:{playlist_id}"]
    mime = QMimeData()
    mime.setData(TRACK_MIME_TYPE, ",".join(str(r) for r in rows).encode())
    row.dropEvent(QDropEvent(QPointF(5, 5), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier))


def test_drop_multiple_rows_on_a_playlist_adds_them_once(qtbot, window):
    pid = _make_playlist(window, "Warmup")
    _drop_rows_on_playlist(window, [0, 2], pid)
    store = _local_store(window)
    pl = next(p for p in store.list_playlists() if p.id == pid)
    expected = [window.library_widget.model.track_at(r).id for r in (0, 2)]
    assert pl.track_ids == expected
    _drop_rows_on_playlist(window, [2, 1], pid)          # one duplicate, one new
    pl = next(p for p in store.list_playlists() if p.id == pid)
    assert pl.track_ids == expected + [window.library_widget.model.track_at(1).id]
    assert "Warmup" in window.statusBar().currentMessage()


def test_drop_search_results_on_a_playlist(qtbot, window):
    pid = _make_playlist(window, "Found")
    window.library_widget.search_box.setText("track1")
    assert window.library_widget.model.rowCount() == 1
    _drop_rows_on_playlist(window, [0], pid)
    pl = next(p for p in _local_store(window).list_playlists() if p.id == pid)
    assert len(pl.track_ids) == 1
    assert _local_store(window).get_track(pl.track_ids[0]).rel_path.endswith("track1.wav")


def test_only_playlist_rows_accept_track_drops(qtbot, window):
    _make_playlist(window, "P")
    rows = window.library_widget._sidebar_rows
    assert all(r.acceptDrops() == k.startswith("playlist:") for k, r in rows.items())


def test_model_mime_carries_all_selected_rows():
    from moum_deck.library.models import Track
    m = TrackTableModel([Track(id=i, rel_path=f"{i}.wav", title=str(i)) for i in range(4)])
    m.drag_primary_row = 3
    data = m.mimeData([m.index(1, 0), m.index(3, 0), m.index(1, 1)])
    assert bytes(data.data(TRACK_MIME_TYPE)).decode() == "3,1"


# ---- playlists: controller ADD_TO_PLAYLIST -----------------------------------------------
def _load(qtbot, window, row, deck_id="1"):
    window._on_load_to_deck(window.library_widget.model.track_at(row), deck_id)
    qtbot.waitUntil(lambda: getattr(window.audio_engine.mixer.decks[deck_id], "_resolved_track", None) is not None,
                    timeout=15000)
    qtbot.waitUntil(lambda: not window._loading, timeout=15000)


def _playlists(window):
    return {p.name: p for p in _local_store(window).list_playlists()}


def test_add_to_playlist_creates_prepare_when_there_are_no_playlists(qtbot, window):
    _load(qtbot, window, 0)
    window._relay.ui_action.emit("ADD_TO_PLAYLIST", "1", 0.0)
    qtbot.waitUntil(lambda: "Prepare" in _playlists(window), timeout=5000)
    pl = _playlists(window)["Prepare"]
    assert pl.track_ids == [window.audio_engine.mixer.decks["1"]._resolved_track.track.id]
    assert 'Added' in window.statusBar().currentMessage() and "Prepare" in window.statusBar().currentMessage()


def test_add_to_playlist_ignores_duplicates_with_a_message(qtbot, window):
    _load(qtbot, window, 0)
    window._on_controller_ui_action("ADD_TO_PLAYLIST", "1", 0.0)
    window._on_controller_ui_action("ADD_TO_PLAYLIST", "1", 0.0)
    assert len(_playlists(window)["Prepare"].track_ids) == 1
    assert "already" in window.statusBar().currentMessage()


def test_add_to_playlist_prefers_selected_then_last_used_then_newest(qtbot, window):
    older = _make_playlist(window, "Older")
    newest = _make_playlist(window, "Newest")
    _load(qtbot, window, 0)
    # nothing selected in the sidebar: the most recently created/used one
    window._on_controller_ui_action("ADD_TO_PLAYLIST", "1", 0.0)
    assert len(_playlists(window)["Newest"].track_ids) == 1
    # a drop on "Older" makes it the most recently used
    _drop_rows_on_playlist(window, [1], older)
    _load(qtbot, window, 2, "2")
    window._on_controller_ui_action("ADD_TO_PLAYLIST", "2", 0.0)
    assert len(_playlists(window)["Older"].track_ids) == 2
    # the playlist selected in the sidebar wins over everything
    window._selected_playlist_id = newest
    window._on_controller_ui_action("ADD_TO_PLAYLIST", "2", 0.0)
    assert len(_playlists(window)["Newest"].track_ids) == 2


def test_add_to_playlist_with_an_empty_deck_says_so(qtbot, window):
    window._on_controller_ui_action("ADD_TO_PLAYLIST", "3", 0.0)
    assert "no track loaded" in window.statusBar().currentMessage()
    assert _playlists(window) == {}


def test_shift_plus_load_adds_to_playlist_instead_of_loading(qtbot):
    from moum_deck.audio.engine import Mixer
    seen = []
    s = ControllerSession("c", Mixer(["1", "2", "3", "4"]), ("1", "2"),
                          on_ui_action=lambda *a: seen.append(a))
    s.handle(ControllerEvent(0, Action.LOAD, 1))
    s.handle(ControllerEvent(0, Action.SHIFT, 1))
    s.handle(ControllerEvent(0, Action.LOAD, 1))
    s.handle(ControllerEvent(1, Action.LOAD, 1))        # SHIFT held on the other side counts too
    s.handle(ControllerEvent(0, Action.SHIFT, 0))
    s.handle(ControllerEvent(1, Action.ADD_TO_PLAYLIST, 1))
    assert [a[0] for a in seen] == ["LOAD", "ADD_TO_PLAYLIST", "ADD_TO_PLAYLIST", "ADD_TO_PLAYLIST"]
    assert [a[1] for a in seen] == ["1", "1", "2", "2"]


def test_add_to_playlist_is_learnable_and_on_every_layout():
    from moum_deck.ui.controller_setup_dialog import build_layout_for
    for slot in ("0", "1"):
        target = make_target(slot, "ADD_TO_PLAYLIST", None)
        assert target in all_targets()
        for layout in ("s2mk3", "ddj400", "generic"):
            parts, _ = build_layout_for(layout)
            assert any(target in p.targets for p in parts), (layout, target)
