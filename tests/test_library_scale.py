"""Library at DJ-collection size: the in-memory track cache, fast sort keys / search, the cached
browse snapshot and the list widget stay fast (generous limits, 5,000 synthetic tracks) and
behave exactly like the plain implementations they replace; plus the library-side fixes that
came with it (edited beat grids survive re-analysis, USB plays in HISTORY, Analyze All skips
files this machine cannot play, drag rows survive a refresh)."""
import random
import time

import numpy as np
import pytest
import soundfile as sf
from PySide6.QtCore import QItemSelectionModel

from moum_deck.library import sorting as S
from moum_deck.library.analysis_pipeline import ANALYSIS_VERSION, analyze_and_store, needs_analysis
from moum_deck.library.db import LibraryStore
from moum_deck.library.jobs import AnalysisItem, collect_unanalysed
from moum_deck.library.manager import LibraryManager
from moum_deck.library.models import BeatGridRecord, Track
from moum_deck.library.scanner import scan_folder
from moum_deck.library.search import filter_items, matches
from moum_deck.ui.library_widget import COLUMNS, LibraryWidget
from moum_deck.ui.main_window import MainWindow


# ---- helpers ------------------------------------------------------------------------------
def _make_tracks(n, seed=1):
    rnd = random.Random(seed)
    words = ["a", "B", "track", "Track 2", "track 10", "Éclair", "eclair", "夜明け", "ひかり", "１２", "x9", "x10",
             "", "  ", "Zed", "a1b2", "a01", "00", "007"]
    out = []
    for i in range(n):
        def g():
            return " ".join(rnd.choice(words) for _ in range(rnd.randint(0, 3)))
        out.append(Track(id=i + 1, rel_path=f"/m/{i}.mp3", title=g(), artist=g(), album=g(), genre=g(),
                         musical_key=rnd.choice(["", "1A", "10B", "2A"]), bpm=rnd.choice([None, 120.0, 90.5]),
                         rating=rnd.randint(0, 5), duration_sec=rnd.choice([0, 100, 200]),
                         disc_number=rnd.choice([None, 1, 2]), track_number=rnd.choice([None, 0, 1, 2, 3]),
                         added_at=rnd.choice(["2020", "2021"]), file_added_at=rnd.choice(["", "2019"])))
    return out


def _reference_order(tracks, key="", desc=False):
    """The original tuple-key implementation of sort_order."""
    def default(t):
        return (not (t.album or "").strip(), S.natural_key(t.album), t.disc_number or 1,
                t.track_number if t.track_number is not None else 10 ** 6,
                S.natural_key(t.title), S.natural_key(t.artist))

    def value(t):
        v = getattr(t, key, None)
        if key in S._NUM_KEYS:
            return float(v or 0)
        if key == "added_at":
            return (t.file_added_at or v or "", t.id or 0)
        return S.natural_key(v)
    idx = sorted(range(len(tracks)), key=lambda i: default(tracks[i]))
    if key not in S.SORT_KEYS:
        return idx
    filled = [i for i in idx if not S._blank(tracks[i], key)]
    blanks = [i for i in idx if S._blank(tracks[i], key)]
    filled.sort(key=lambda i: value(tracks[i]), reverse=desc)
    return filled + blanks


def _fill_store(store, n, seed=2):
    """n tracks straight into SQL (no files); every other one has BPM / key."""
    rnd = random.Random(seed)
    rows = []
    for i in range(n):
        rows.append((f"/music/{i:05d}_{rnd.randint(0, 999)}.mp3", f"Title {rnd.randint(0, 3000)} {i}",
                     f"Artist {rnd.randint(0, 300)}", f"Album {rnd.randint(0, 500)}", rnd.choice(["House", "Techno", ""]),
                     rnd.randint(1990, 2025), rnd.uniform(100, 500), 120.0 if i % 2 else None,
                     "1A" if i % 2 else "", rnd.randint(0, 5), "", f"2024-01-{1 + i % 28:02d}T00:00:00+00:00",
                     "mp3", 320, 0, rnd.randint(1, 12), 1, f"2023-01-{1 + i % 28:02d}T00:00:00+00:00"))
    with store._cursor() as cur:
        cur.executemany("""INSERT INTO tracks (rel_path,title,artist,album,genre,year,duration_sec,bpm,musical_key,
            rating,comment,added_at,file_format,bitrate,has_artwork,track_number,disc_number,file_added_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", rows)
    store.invalidate_track_cache()


def _close(w):
    w.close()
    w.controller_manager.stop()
    w.usb_watcher.stop()
    w.audio_engine.close()
    w.library.close_all()


def _ms(fn):
    t = time.perf_counter()
    fn()
    return (time.perf_counter() - t) * 1000


# ---- sort keys ---------------------------------------------------------------------------
@pytest.mark.parametrize("key", [""] + sorted(S.SORT_KEYS))
@pytest.mark.parametrize("desc", [False, True])
def test_sort_order_equals_the_tuple_key_implementation(key, desc):
    tracks = _make_tracks(1500)
    assert S.sort_order(tracks, key, desc) == _reference_order(tracks, key, desc)


def test_sort_order_follows_edits_and_reuses_unchanged_keys():
    tracks = _make_tracks(300, seed=4)
    first = S.sort_order(tracks, "title")
    assert S.sort_order(tracks, "title") == first                      # memoised permutation
    tracks[5].title = "zzzz last"                                      # edited in place
    assert S.sort_order(tracks, "title") == _reference_order(tracks, "title")
    tracks[7].musical_key = "9A"
    assert S.sort_order(tracks, "musical_key", True) == _reference_order(tracks, "musical_key", True)


def test_natural_sort_string_orders_like_natural_key():
    samples = ["", "a", "A", "a2", "A10", "a 10", "track 2", "Track 10", "track 10b", "x9", "x10", "007", "7", "12",
               "Éclair", "eclair", "夜明け", "ひかり", "１２", "a1b2", "a01", "z" * 3, "Zz", "10 a", "9 z"]
    for x in samples:
        for y in samples:
            assert (S.natural_key(x) < S.natural_key(y)) == (S.natural_sort_string(x) < S.natural_sort_string(y)), (x, y)
            assert (S.natural_key(x) == S.natural_key(y)) == (S.natural_sort_string(x) == S.natural_sort_string(y)), (x, y)


# ---- search ----------------------------------------------------------------------------------
def test_search_matches_title_artist_album_genre_case_insensitively():
    t = Track(id=1, rel_path="x", title="Midnight Sun", artist="DJ Ghost", album="Neon", genre="House",
              musical_key="5A", comment="secret")
    assert matches(t, "midnight") and matches(t, "GHOST") and matches(t, "neon") and matches(t, "house")
    assert matches(t, "") and not matches(t, "5A") and not matches(t, "secret")
    assert not matches(t, "ghostneon")                                    # never across two fields
    jp = Track(id=2, rel_path="y", title="夜明け", artist="ひかり")
    assert [x.id for x in filter_items([t, jp], "夜明")] == [2]
    t.title = "Other"                                                      # edit is picked up
    assert not matches(t, "midnight") and matches(t, "other")


# ---- store cache ------------------------------------------------------------------------------
def test_all_tracks_is_cached_and_patched_in_place(tmp_path):
    store = LibraryStore(tmp_path / "l.db")
    a = store.upsert_track(Track(id=None, rel_path="/a.mp3", title="A", added_at="2024"))
    store.upsert_track(Track(id=None, rel_path="/b.mp3", title="B", added_at="2024"))
    tracks = store.all_tracks()
    assert store.all_tracks() is tracks and [t.title for t in tracks] == ["A", "B"]
    gen = store.tracks_generation
    store.update_track_fields(a, bpm=123.0, title="A2")                     # patched, not reloaded
    assert store.all_tracks() is tracks and tracks[0].bpm == 123.0 and tracks[0].title == "A2"
    assert store.tracks_generation == gen
    store.upsert_track(Track(id=None, rel_path="/c.mp3", title="C", added_at="2024"))   # new row appended
    assert [t.title for t in store.all_tracks()] == ["A2", "B", "C"] and store.tracks_generation == gen + 1
    store.upsert_track(Track(id=None, rel_path="/a.mp3", title="A3", added_at="2024"))  # rescan of an old row
    assert store.all_tracks()[0] is tracks[0] and tracks[0].title == "A3"
    store.delete_tracks([a])
    assert [t.title for t in store.all_tracks()] == ["B", "C"]
    assert {t.rel_path for t in store.all_tracks()} == {t.rel_path for t in store.search()}


def test_store_creates_indexes_and_list_playlists_in_one_pass(tmp_path):
    store = LibraryStore(tmp_path / "l.db")
    names = {r[0] for r in store._query("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {"idx_tracks_title", "idx_tracks_artist", "idx_tracks_album", "idx_tracks_added_at",
            "idx_playlist_tracks_order", "idx_history_played"} <= names
    ids = [store.upsert_track(Track(id=None, rel_path=f"/{i}.mp3", title=str(i), added_at="x")) for i in range(5)]
    p1 = store.create_playlist("B list")
    p2 = store.create_playlist("A list")
    store.set_playlist_tracks(p1, [ids[3], ids[1]])
    store.set_playlist_tracks(p2, [ids[0]])
    got = store.list_playlists()
    assert [(p.name, p.track_ids) for p in got] == [("A list", [ids[0]]), ("B list", [ids[3], ids[1]])]


# ---- edited beat grids (analysis) ----------------------------------------------------------------
def _wav(path, freq=440, seconds=2, sr=22050):
    t = np.arange(sr * seconds) / sr
    sig = (0.3 * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    sf.write(str(path), np.column_stack([sig, sig]), sr)


def test_reanalysis_keeps_a_hand_edited_grid(tmp_path):
    _wav(tmp_path / "t.wav")
    store = LibraryStore(tmp_path / "l.db")
    scan_folder(store, tmp_path, store_root=None)
    track = store.search()[0]
    store.set_beatgrid(track.id, BeatGridRecord(bpm=101.5, first_beat_sec=0.25, analysis_version=1,
                                                analysed_bpm=99.0, analysed_first_beat_sec=0.1))
    assert not needs_analysis(store.get_beatgrid(track.id))          # the user's grid counts as up to date
    updated = analyze_and_store(store, None, track)                  # e.g. right-click > Analyze
    grid = store.get_beatgrid(track.id)
    assert (grid.bpm, grid.first_beat_sec) == (101.5, 0.25)           # the edit stays
    assert grid.analysed_bpm is not None and grid.analysis_version == ANALYSIS_VERSION   # GRID RESET copy refreshed
    assert updated.bpm == 101.5 and store.get_track(track.id).bpm == 101.5


def test_collect_unanalysed_uses_one_query_and_skips_edited_grids(tmp_path):
    store = LibraryStore(tmp_path / "l.db")
    ids = [store.upsert_track(Track(id=None, rel_path=f"/{i}.mp3", title=str(i), added_at="x")) for i in range(4)]
    store.set_beatgrid(ids[0], BeatGridRecord(bpm=120, first_beat_sec=0, analysis_version=ANALYSIS_VERSION))
    store.set_beatgrid(ids[1], BeatGridRecord(bpm=120, first_beat_sec=0, analysis_version=1))
    store.set_beatgrid(ids[2], BeatGridRecord(bpm=120, first_beat_sec=0, analysis_version=1, analysed_bpm=118))
    items = [AnalysisItem("local", store, None, t) for t in store.all_tracks()]
    assert [it.track.id for it in collect_unanalysed(items)] == [ids[1], ids[3]]


# ---- manager: browse snapshot, history of every store, re-attach ---------------------------------------
def _manager_with_usb(tmp_path):
    mgr = LibraryManager()
    usb = tmp_path / "usbdrive"
    usb.mkdir()
    mgr.add_usb_store(str(usb), create=True)
    return mgr, str(usb)


def test_browse_is_cached_and_follows_changes(tmp_path):
    mgr, usb = _manager_with_usb(tmp_path)
    local = mgr.stores["local"][0]
    _fill_store(local, 50)
    snap = mgr.browse()
    assert mgr.browse() is snap and len(snap.rows) == 50 and snap.counts == {"local": 50}
    local.upsert_track(Track(id=None, rel_path="/new.mp3", title="New", added_at="x"))
    snap2 = mgr.browse()
    assert snap2 is not snap and len(snap2.rows) == 51
    mgr.stores[usb][0].upsert_track(Track(id=None, rel_path="song.mp3", title="U", added_at="x"))
    assert mgr.browse().counts == {"local": 51, usb: 1}
    row = mgr.browse().lookup(usb, 1)
    assert row.store_key == usb and mgr.browse().for_track(row.track) is row
    mgr.close_all()


def test_browse_hides_files_this_machine_cannot_decode(tmp_path, monkeypatch):
    from moum_deck.audio import decode

    monkeypatch.setattr(decode, "_ffmpeg_cached", False)
    mgr = LibraryManager()
    local = mgr.stores["local"][0]
    for name in ("a.mp3", "b.m4a", "c.M4A", "d.flac"):
        local.upsert_track(Track(id=None, rel_path="/" + name, title=name, added_at="x"))
    assert sorted(r.track.title for r in mgr.browse().rows) == ["a.mp3", "d.flac"]
    assert len(mgr.browse(playable_only=False).rows) == 4
    mgr.close_all()


def test_history_merges_every_store_and_rebind_finds_the_replugged_drive(tmp_path):
    mgr, usb = _manager_with_usb(tmp_path)
    local = mgr.stores["local"][0]
    lid = local.upsert_track(Track(id=None, rel_path="/l.mp3", title="L", added_at="x"))
    ustore = mgr.stores[usb][0]
    uid = ustore.upsert_track(Track(id=None, rel_path="u.mp3", title="U", added_at="x"))
    local.record_play(lid)
    time.sleep(0.01)
    ustore.record_play(uid)
    assert [(k, t) for k, t, _p in mgr.history(10)] == [(usb, uid), ("local", lid)]      # newest first
    resolved = mgr.browse().lookup(usb, uid)
    mgr.remove_usb_store(usb)
    assert ustore.closed and mgr.rebind(resolved) is None                  # drive gone
    mgr.add_usb_store(usb)                                                  # plugged in again
    fresh = mgr.rebind(resolved)
    assert fresh is not None and fresh.store is mgr.stores[usb][0] and fresh.track.title == "U"
    assert mgr.rebind(fresh) is fresh
    mgr.close_all()


# ---- list widget ------------------------------------------------------------------------------------
@pytest.fixture
def widget(qtbot):
    w = LibraryWidget(["1", "2"])
    qtbot.addWidget(w)
    w.resize(1200, 600)
    w.show()
    return w


def test_drag_rows_refer_to_the_tracks_at_drag_start(widget):
    tracks = _make_tracks(6, seed=9)
    widget.set_tracks(tracks, ["PC"] * 6, [f"/p/{t.id}" for t in tracks])
    shown = list(widget.model.tracks)
    widget.table.selectRow(1)
    widget.table.selectionModel().select(widget.model.index(3, 0),
                                         QItemSelectionModel.Select | QItemSelectionModel.Rows)
    mime = widget.model.mimeData(widget.table.selectionModel().selectedIndexes())
    assert mime is not None
    widget.set_tracks(list(reversed(tracks)), ["PC"] * 6, [f"/p/{t.id}" for t in reversed(tracks)])   # refresh
    assert widget.dragged_track(1) is shown[1] and widget.dragged_track(3) is shown[3]
    got = []
    widget.tracks_dropped_on_playlist.connect(lambda ts, pid: got.append(([t.id for t in ts], pid)))
    widget._on_tracks_dropped([1, 3], 7)
    assert got == [([shown[1].id, shown[3].id], 7)]
    widget.model.drag_tracks = []                                           # drag over: rows mean "now" again
    assert widget.dragged_track(0) is widget.model.tracks[0]


def test_selected_rows_come_from_ranges(widget):
    tracks = _make_tracks(40, seed=3)
    widget.set_tracks(tracks, ["PC"] * 40, [f"/p/{t.id}" for t in tracks])
    widget.table.selectAll()
    assert widget.selected_rows() == list(range(40)) and len(widget.selected_tracks()) == 40
    widget.table.clearSelection()
    widget.table.selectRow(5)
    assert widget.selected_rows() == [5]


def test_lazy_paths_are_only_built_for_rows_that_ask(widget):
    asked = []

    class Paths:
        def __len__(self):
            return 30

        def __getitem__(self, i):
            asked.append(i)
            return f"/p/{i}"
    tracks = _make_tracks(30, seed=8)
    widget.set_tracks(tracks, ["PC"] * 30, Paths())
    assert asked == []
    row = 4
    assert widget.model.path_at(row) == f"/p/{S.sort_order(tracks)[row]}" and len(asked) == 1


def test_update_track_fields_refreshes_the_cell_text(widget):
    tracks = _make_tracks(10, seed=6)
    widget.set_tracks(tracks, ["PC"] * 10, [f"/p/{t.id}" for t in tracks])
    t = widget.model.tracks[2]
    bpm_col = [c[0] for c in COLUMNS].index("bpm")
    widget.model.data(widget.model.index(2, bpm_col))                       # cached
    widget.update_track_fields(t.id, t.rel_path, bpm=128.0)
    assert widget.model.data(widget.model.index(2, bpm_col)) == "128.00"


def test_sidebar_is_not_rebuilt_when_nothing_changed(widget):
    widget.set_sidebar([("Collection", "3")], [], [])
    rows = dict(widget._sidebar_rows)
    widget.set_sidebar([("Collection", "3")], [], [])
    assert widget._sidebar_rows["source:0"] is rows["source:0"]
    widget.set_sidebar([("Collection", "4")], [], [])
    assert widget._sidebar_rows["source:0"] is not rows["source:0"]


# ---- performance guard (5,000 tracks, generous limits) ----------------------------------------------------
def test_five_thousand_tracks_stay_interactive(qtbot, tmp_path):
    mgr = LibraryManager()
    local = mgr.stores["local"][0]
    _fill_store(local, 5000)
    w = LibraryWidget(["1"])
    qtbot.addWidget(w)
    w.resize(1400, 700)
    w.show()

    from moum_deck.library.manager import LazyPaths

    def refresh(query=""):
        snap = mgr.browse()
        rows = filter_items(snap.rows, query, lambda r: r.track)
        w.set_tracks([r.track for r in rows], ["PC"] * len(rows), LazyPaths(rows))

    first = _ms(refresh)
    assert first < 4000, first                                              # cold: load + keys + sort
    assert w.model.rowCount() == 5000
    assert mgr.browse() is mgr.browse()
    assert _ms(refresh) < 800                                               # warm refresh (job tick)
    for text in ("t", "ti", "titl", "title 12"):
        assert _ms(lambda t=text: refresh(t)) < 800
    refresh()
    for col, (key, _h, _w) in enumerate(COLUMNS):
        if key in ("title", "artist", "album", "bpm", "musical_key", "genre", "rating", "duration_sec", "added_at"):
            assert _ms(lambda c=col: w._on_header_clicked(c)) < 1000, key
    w.table.selectAll()
    assert _ms(w.selected_tracks) < 500
    qtbot.wait(20)
    assert _ms(lambda: w.table.viewport().grab()) < 500
    mgr.close_all()


# ---- main window ------------------------------------------------------------------------------------
@pytest.fixture
def window(qtbot):
    w = MainWindow()
    qtbot.addWidget(w)
    yield w
    _close(w)


def test_search_filters_in_memory_and_keeps_rows_consistent(window, qtbot):
    store = window.library.stores["local"][0]
    _fill_store(store, 800)
    window._refresh_library_view()
    lw = window.library_widget
    assert lw.model.rowCount() == 800
    lw.search_box.setText("Title 12")
    expected = sorted(t.rel_path for t in store.search(query="Title 12"))
    assert sorted(t.rel_path for t in lw.model.tracks) == expected
    assert [r.track.rel_path for r in window._resolved_by_row] == [t.rel_path for t in lw.model.tracks]
    lw.search_box.setText("")
    assert lw.model.rowCount() == 800


def test_history_includes_tracks_played_from_a_usb_drive(window, qtbot, tmp_path):
    usb = tmp_path / "stick"
    usb.mkdir()
    window.library.add_usb_store(str(usb), create=True)
    ustore = window.library.stores[str(usb)][0]
    uid = ustore.upsert_track(Track(id=None, rel_path="song.mp3", title="From USB", added_at="x"))
    window._refresh_library_view()
    ustore.record_play(uid)
    window._refresh_library_view()
    lw = window.library_widget
    assert "history:0" in lw._sidebar_rows and lw._sidebar_rows["history:0"].meta_label.text() == "1"
    lw._sidebar_rows["history:0"]._on_click()
    assert [t.title for t in lw.model.tracks] == ["From USB"]
    assert [r.store_key for r in window._resolved_by_row] == [str(usb)]


def test_analyze_all_skips_files_that_cannot_be_played_here(window, monkeypatch):
    from moum_deck.audio import decode

    monkeypatch.setattr(decode, "_ffmpeg_cached", False)
    store = window.library.stores["local"][0]
    for name in ("a.mp3", "b.m4a"):
        store.upsert_track(Track(id=None, rel_path="/" + name, title=name, added_at="x"))
    captured = {}
    monkeypatch.setattr(window, "_start_analysis", lambda gather, force: captured.update(items=gather()))
    window._on_analyze_all()
    assert [it.track.title for it in captured["items"]] == ["a.mp3"]


def test_track_load_refresh_only_touches_the_sidebar(window, monkeypatch):
    store = window.library.stores["local"][0]
    _fill_store(store, 100)
    window._refresh_library_view()
    calls = []
    monkeypatch.setattr(window, "_refresh_library_list", lambda: calls.append("list"))
    track = window.library_widget.model.tracks[0]
    resolved = window._resolve_track(track)
    assert resolved is not None and resolved.track is track
    window._refresh_library_sidebar()                                      # what a deck load now triggers
    assert calls == []
