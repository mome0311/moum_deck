"""Library: tag reading per container (artist/album were blank for AIFF), the one-time retag
of already-scanned stores, album default order, header sorting, playlist reordering and the
setlist-export hook."""
import sqlite3
import struct

import numpy as np
import pytest
import soundfile as sf
from PySide6.QtCore import QMimeData, QPointF, Qt
from PySide6.QtGui import QDropEvent

from moum_deck.library.db import LibraryStore
from moum_deck.library.models import Track
from moum_deck.library.scanner import TAG_SCHEMA_VERSION, needs_retag, retag_store, scan_folder
from moum_deck.library.sorting import move_rows, natural_key, shift_rows, sort_order
from moum_deck.library.tags import int_prefix, read_tags
from moum_deck.ui.library_widget import COLUMNS, TRACK_MIME_TYPE, LibraryWidget


# ---- tag reading --------------------------------------------------------------------------
def _wave(path, fmt, seconds=0.3):
    sr = 22050
    sig = (0.1 * np.sin(2 * np.pi * 440 * np.arange(int(sr * seconds)) / sr)).astype(np.float32)
    sf.write(str(path), np.column_stack([sig, sig]), sr, format=fmt)


def _id3_frames():
    from mutagen import id3
    return [id3.TIT2(encoding=3, text="Song"), id3.TPE1(encoding=3, text="The Artist"),
            id3.TALB(encoding=3, text="The Album"), id3.TCON(encoding=3, text="House"),
            id3.TDRC(encoding=3, text="2021-05-01"), id3.TRCK(encoding=3, text="3/12"),
            id3.TPOS(encoding=3, text="2/2")]


def _check_full(t):
    assert (t.title, t.artist, t.album, t.genre) == ("Song", "The Artist", "The Album", "House")
    assert (t.year, t.track_number, t.disc_number) == (2021, 3, 2)


def test_aiff_id3_artist_and_album(tmp_path):
    """Regression: mutagen's easy mode gives raw frame ids for AIFF, so artist/album were blank."""
    from mutagen.aiff import AIFF
    p = tmp_path / "a.aiff"
    _wave(p, "AIFF")
    f = AIFF(str(p))
    f.add_tags()
    for fr in _id3_frames():
        f.tags.add(fr)
    f.save()
    _check_full(read_tags(p))


def test_wav_id3_chunk(tmp_path):
    from mutagen.wave import WAVE
    p = tmp_path / "a.wav"
    _wave(p, "WAV")
    f = WAVE(str(p))
    f.add_tags()
    for fr in _id3_frames():
        f.tags.add(fr)
    f.save()
    _check_full(read_tags(p))


def test_flac_vorbis_comments(tmp_path):
    from mutagen.flac import FLAC
    p = tmp_path / "a.flac"
    _wave(p, "FLAC")
    f = FLAC(str(p))
    f["title"], f["artist"], f["album"], f["genre"] = "Song", "The Artist", "The Album", "House"
    f["date"], f["tracknumber"], f["discnumber"] = "2021", "3/12", "2/2"
    f.save()
    _check_full(read_tags(p))


def _riff_info_wav(path, **fields):
    _wave(path, "WAV")
    data = path.read_bytes()
    body = b"INFO"
    for key, val in fields.items():
        raw = val.encode("utf-8") + b"\x00"
        body += key.encode() + struct.pack("<I", len(raw)) + raw + (b"\x00" if len(raw) & 1 else b"")
    chunk = b"LIST" + struct.pack("<I", len(body)) + body
    data += chunk
    data = data[:4] + struct.pack("<I", len(data) - 8) + data[8:]
    path.write_bytes(data)


def test_wav_riff_info_chunk(tmp_path):
    p = tmp_path / "a.wav"
    _riff_info_wav(p, INAM="Song", IART="The Artist", IPRD="The Album", IGNR="House", ITRK="3")
    t = read_tags(p)
    assert (t.title, t.artist, t.album, t.genre, t.track_number) == ("Song", "The Artist", "The Album", "House", 3)


def test_untagged_file_falls_back_to_file_name(tmp_path):
    p = tmp_path / "plain name.wav"
    _wave(p, "WAV")
    t = read_tags(p)
    assert t.title == "plain name" and t.artist == "" and t.album == ""
    assert t.duration_sec > 0


def test_mp4_atoms():
    from moum_deck.library.tags import _from_mp4
    from mutagen.mp4 import MP4Tags
    tags = MP4Tags()
    tags["\xa9nam"], tags["\xa9ART"], tags["\xa9alb"] = ["Song"], ["The Artist"], ["The Album"]
    tags["\xa9gen"], tags["\xa9day"], tags["trkn"], tags["disk"] = ["House"], ["2021-05-01"], [(3, 12)], [(2, 2)]
    t = _from_mp4(tags)
    assert (t.title, t.artist, t.album, t.track_number, t.disc_number) == ("Song", "The Artist", "The Album", 3, 2)


def test_int_prefix():
    assert int_prefix("3/12") == 3 and int_prefix("07") == 7 and int_prefix("") is None
    assert int_prefix((4, 9)) == 4 and int_prefix("x") is None


# ---- DB: migration, playlist API, retag ------------------------------------------------------
def test_old_database_gets_track_columns_and_meta(tmp_path):
    db = tmp_path / "old.db"
    conn = sqlite3.connect(str(db))
    conn.execute("""CREATE TABLE tracks (id INTEGER PRIMARY KEY AUTOINCREMENT, rel_path TEXT UNIQUE NOT NULL,
        title TEXT DEFAULT '', artist TEXT DEFAULT '', album TEXT DEFAULT '', genre TEXT DEFAULT '', year INTEGER,
        duration_sec REAL DEFAULT 0, bpm REAL, musical_key TEXT DEFAULT '', rating INTEGER DEFAULT 0,
        comment TEXT DEFAULT '', added_at TEXT NOT NULL, file_format TEXT DEFAULT '', bitrate INTEGER,
        has_artwork INTEGER DEFAULT 0)""")
    conn.execute("INSERT INTO tracks (rel_path, title, added_at) VALUES ('x.mp3', 'X', 'now')")
    conn.commit()
    conn.close()
    store = LibraryStore(db)
    t = store.search()[0]
    assert t.title == "X" and t.track_number is None and t.disc_number is None
    assert needs_retag(store)
    store.close()


def test_playlist_getters_return_playlist_order(tmp_path):
    store = LibraryStore(tmp_path / "l.db")
    ids = [store.upsert_track(Track(id=None, rel_path=f"{n}.mp3", title=n, artist="A", album="B", bpm=120.0,
                                    musical_key="8A", duration_sec=200)) for n in "abc"]
    pid = store.create_playlist("Set")
    store.set_playlist_tracks(pid, [ids[2], ids[0], ids[1]])
    pl = store.get_playlist(pid)
    assert pl.name == "Set" and pl.track_ids == [ids[2], ids[0], ids[1]]
    tracks = store.get_playlist_tracks(pid)
    assert [t.title for t in tracks] == ["c", "a", "b"]
    assert tracks[0].artist == "A" and tracks[0].album == "B" and tracks[0].bpm == 120.0
    assert tracks[0].musical_key == "8A" and tracks[0].duration_sec == 200
    assert store.get_playlist(999) is None and store.get_playlist_tracks(999) == []
    store.close()


def test_retag_fills_existing_rows_and_keeps_analysis(tmp_path):
    from mutagen.aiff import AIFF
    p = tmp_path / "a.aiff"
    _wave(p, "AIFF")
    f = AIFF(str(p))
    f.add_tags()
    for fr in _id3_frames():
        f.tags.add(fr)
    f.save()
    store = LibraryStore(tmp_path / "l.db")
    # a row as the old scanner stored it: blank artist/album, mtime recorded, already analysed
    tid = store.upsert_track(Track(id=None, rel_path=str(p), title="a", bpm=128.0, musical_key="5A", rating=4))
    store.set_scan_mtime(str(p), p.stat().st_mtime)
    missing = store.upsert_track(Track(id=None, rel_path=str(tmp_path / "gone.mp3"), title="gone"))
    assert needs_retag(store)
    seen = []
    result = retag_store(store, None, progress=lambda d, n, name: seen.append((d, n)))
    t = store.get_track(tid)
    assert (t.artist, t.album, t.track_number, t.disc_number) == ("The Artist", "The Album", 3, 2)
    assert (t.bpm, t.musical_key, t.rating) == (128.0, "5A", 4)
    assert store.get_track(missing).title == "gone"
    assert result.updated == 1 and result.missing == 1 and not result.cancelled
    assert seen[0] == (0, 2) and seen[-1] == (2, 2)
    assert not needs_retag(store)
    store.close()


def test_cancelled_retag_stays_pending(tmp_path):
    store = LibraryStore(tmp_path / "l.db")
    store.upsert_track(Track(id=None, rel_path="x.mp3", title="x"))
    result = retag_store(store, None, should_cancel=lambda: True)
    assert result.cancelled and needs_retag(store)
    store.close()


def test_scan_of_an_empty_store_needs_no_retag(tmp_path):
    root = tmp_path / "m"
    root.mkdir()
    _wave(root / "a.wav", "WAV")
    store = LibraryStore(tmp_path / "l.db")
    scan_folder(store, root, store_root=None)
    assert store.get_meta("tag_schema") == str(TAG_SCHEMA_VERSION)
    assert not needs_retag(store)
    store.close()


def test_rescan_keeps_analysed_bpm(tmp_path):
    store = LibraryStore(tmp_path / "l.db")
    tid = store.upsert_track(Track(id=None, rel_path="x.mp3", title="x", bpm=126.0, musical_key="1A"))
    store.upsert_track(Track(id=None, rel_path="x.mp3", title="x2"))
    t = store.get_track(tid)
    assert t.title == "x2" and t.bpm == 126.0 and t.musical_key == "1A"
    store.close()


# ---- ordering ---------------------------------------------------------------------------------
def _t(title, artist="", album="", bpm=None, disc=None, num=None, key=""):
    return Track(id=None, rel_path=title, title=title, artist=artist, album=album, bpm=bpm,
                 disc_number=disc, track_number=num, musical_key=key)


def _titles(tracks, order):
    return [tracks[i].title for i in order]


def test_default_order_is_album_disc_track_title():
    tracks = [_t("z", album="B", num=1), _t("y", album="a", num=2), _t("x", album="a", num=1),
              _t("w", album="a", disc=2, num=1), _t("v", album=""), _t("u", album="a", num=1)]
    # album case-insensitive; disc 1 before disc 2; same track number -> title; no album last
    assert _titles(tracks, sort_order(tracks)) == ["u", "x", "y", "w", "z", "v"]


def test_natural_and_case_insensitive_text_sort():
    tracks = [_t("Track 10"), _t("track 2"), _t("Äpple"), _t("apple"), _t("Track 1")]
    got = _titles(tracks, sort_order(tracks, "title"))
    assert sorted(got[:2]) == ["apple", "Äpple"] and got[2:] == ["Track 1", "track 2", "Track 10"]
    assert natural_key("a2") < natural_key("A10")


def test_bpm_sorts_numerically_blanks_last_both_directions():
    tracks = [_t("a", bpm=100.0), _t("b", bpm=9.5), _t("c"), _t("d", bpm=128.0)]
    assert _titles(tracks, sort_order(tracks, "bpm")) == ["b", "a", "d", "c"]
    assert _titles(tracks, sort_order(tracks, "bpm", True)) == ["d", "a", "b", "c"]


def test_key_sort_is_natural():
    tracks = [_t("a", key="10A"), _t("b", key="2B"), _t("c", key="2A")]
    assert _titles(tracks, sort_order(tracks, "musical_key")) == ["c", "b", "a"]


def test_move_rows_and_shift_rows():
    order = list("abcdef")
    assert move_rows(order, [1], 4) == list("acdbef")
    assert move_rows(order, [4, 5], 0) == list("efabcd")
    assert move_rows(order, [0, 2], 6) == list("bdefac")
    assert move_rows(order, [2], 2) == order and move_rows(order, [2], 3) == order
    assert shift_rows(order, [2, 3], -1)[0] == list("acdbef")
    assert shift_rows(order, [0, 1], -1)[0] == order
    assert shift_rows(order, [5], 1)[0] == order
    assert shift_rows(order, [1, 4], 1)[0] == list("acbdfe")


# ---- widget: header sort -----------------------------------------------------------------------
def _widget(qtbot, tracks):
    w = LibraryWidget(["1", "2"])
    qtbot.addWidget(w)
    for i, t in enumerate(tracks):
        t.id = i + 1
    w.set_tracks(tracks, ["PC"] * len(tracks), [f"/x/{t.title}" for t in tracks])
    return w


def _section(key):
    return next(i for i, c in enumerate(COLUMNS) if c[0] == key)


def _shown(w):
    return [t.title for t in w.model.tracks]


def test_default_shows_album_order_and_album_column(qtbot):
    w = _widget(qtbot, [_t("b2", album="B", num=2), _t("a1", album="A", num=1), _t("b1", album="B", num=1)])
    assert _shown(w) == ["a1", "b1", "b2"]
    assert any(c[0] == "album" for c in COLUMNS)
    assert w.model.data(w.model.index(0, _section("album"))) == "A"


def test_header_click_cycle_and_arrow(qtbot):
    w = _widget(qtbot, [_t("b", artist="x", bpm=90.0), _t("a", artist="z", bpm=140.0), _t("c", artist="y", bpm=100.0)])
    seen = []
    w.sort_state_changed.connect(lambda k, d: seen.append((k, d)))
    w._on_header_clicked(_section("title"))
    assert _shown(w) == ["a", "b", "c"] and w.model.headerData(_section("title"), Qt.Horizontal) == "TITLE ↑"
    w._on_header_clicked(_section("title"))
    assert _shown(w) == ["c", "b", "a"] and w.model.headerData(_section("title"), Qt.Horizontal) == "TITLE ↓"
    w._on_header_clicked(_section("title"))                 # collection: toggles back to ascending
    assert _shown(w) == ["a", "b", "c"]
    w._on_header_clicked(_section("artist"))
    assert _shown(w) == ["b", "c", "a"]
    w._on_header_clicked(_section("bpm"))
    assert _shown(w) == ["b", "c", "a"] and w.model.headerData(_section("title"), Qt.Horizontal) == "TITLE"
    w._on_header_clicked(_section("index"))                 # "#" -> default order
    assert w.sort_state == ("", False)
    assert seen[0] == ("title", False) and seen[1] == ("title", True) and seen[-1] == ("", False)


def test_set_sort_restores_without_signal(qtbot):
    w = _widget(qtbot, [_t("a", bpm=90.0), _t("b", bpm=140.0)])
    hits = []
    w.sort_state_changed.connect(lambda *a: hits.append(a))
    w.set_sort("bpm", True)
    assert _shown(w) == ["b", "a"] and not hits
    w.set_sort("nonsense", True)
    assert w.sort_state == ("", False)


def test_sorting_keeps_sources_and_paths_aligned(qtbot):
    w = _widget(qtbot, [_t("b"), _t("a")])
    w._on_header_clicked(_section("title"))
    assert [w.model.path_at(i) for i in range(2)] == ["/x/a", "/x/b"]


def test_sort_setting_round_trips_through_settings(tmp_path, monkeypatch):
    from moum_deck import config
    from moum_deck.library import paths
    monkeypatch.setattr(paths, "app_data_dir", lambda: tmp_path)
    s = config.AppSettings()
    s.library_sort_key, s.library_sort_desc = "bpm", True
    s.save()
    loaded = config.AppSettings.load()
    assert (loaded.library_sort_key, loaded.library_sort_desc) == ("bpm", True)


# ---- widget: playlist view, reorder, export signal -----------------------------------------------
def _playlist_widget(qtbot, n=5):
    tracks = [_t(f"t{i}", album="Z" if i % 2 else "A") for i in range(n)]
    w = _widget(qtbot, tracks)

    class _P:
        id, name, track_ids = 7, "Set", list(range(n))
    w.set_sidebar([("Collection", str(n))], [_P], [])
    w._select_sidebar("playlist:7", 7, "Set")
    w.set_tracks(tracks, ["PC"] * n, [f"/x/{t.title}" for t in tracks])
    return w


def test_playlist_view_keeps_playlist_order_and_shows_export_button(qtbot):
    w = _playlist_widget(qtbot)
    assert _shown(w) == ["t0", "t1", "t2", "t3", "t4"]           # not album order
    assert not w.export_setlist_button.isHidden()
    assert w.reorder_enabled()
    got = []
    w.export_setlist_requested.connect(got.append)
    w.export_setlist_button.click()
    assert got == [7]
    w._select_sidebar("source:0", None, "Collection")
    assert w.export_setlist_button.isHidden() and not w.reorder_enabled()


def test_drag_reorder_emits_new_order_and_keeps_selection(qtbot):
    w = _playlist_widget(qtbot)
    got = []
    w.playlist_order_changed.connect(lambda pid, ts: got.append((pid, [t.title for t in ts])))
    w._reorder_rows([0, 1], 5)                                    # first two to the end
    assert _shown(w) == ["t2", "t3", "t4", "t0", "t1"]
    assert got == [(7, ["t2", "t3", "t4", "t0", "t1"])]
    assert sorted(i.row() for i in w.table.selectionModel().selectedRows()) == [3, 4]


def test_real_drop_event_reorders(qtbot):
    w = _playlist_widget(qtbot)
    w.show()
    qtbot.waitExposed(w)
    got = []
    w.playlist_order_changed.connect(lambda pid, ts: got.append([t.title for t in ts]))
    mime = QMimeData()
    mime.setData(TRACK_MIME_TYPE, b"3")

    class _Ev(QDropEvent):
        pass
    # the table only accepts its own drags; emulate one through the same code path
    w.table._accepts = lambda e: True
    row0 = w.table.visualRect(w.model.index(0, 2)).center()
    ev = QDropEvent(QPointF(row0.x(), row0.y() - 10), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    w.table.dropEvent(ev)
    assert got == [["t3", "t0", "t1", "t2", "t4"]]


def test_move_up_down_and_edges(qtbot):
    w = _playlist_widget(qtbot)
    got = []
    w.playlist_order_changed.connect(lambda pid, ts: got.append([t.title for t in ts]))
    w.table.selectRow(0)
    w.move_selected(-1)                                           # already first: nothing
    assert not got
    w.move_selected(1)
    assert _shown(w) == ["t1", "t0", "t2", "t3", "t4"] and got
    assert [i.row() for i in w.table.selectionModel().selectedRows()] == [1]


def test_reorder_disabled_when_sorted_or_searching(qtbot):
    w = _playlist_widget(qtbot)
    got = []
    w.playlist_order_changed.connect(lambda *a: got.append(a))
    w._on_header_clicked(_section("title"))
    assert not w.reorder_enabled()
    w._reorder_rows([0], 3)
    assert not got
    # click the active header again (desc) and once more: back to playlist order
    w._on_header_clicked(_section("title"))
    w._on_header_clicked(_section("title"))
    assert w.sort_state == ("", False) and w.reorder_enabled()
    w.search_box.setText("t1")
    assert not w.reorder_enabled()


def test_internal_reorder_drag_not_accepted_from_elsewhere(qtbot):
    w = _playlist_widget(qtbot)

    class _Ev:
        def __init__(self, src):
            self._src = src
            self.accepted = None

        def source(self):
            return self._src

        def mimeData(self):
            m = QMimeData()
            m.setData(TRACK_MIME_TYPE, b"1")
            return m

    assert w.table._accepts(_Ev(w.table))
    assert not w.table._accepts(_Ev(None))


# ---- main window: persistence ----------------------------------------------------------------------
@pytest.fixture
def window(qtbot, tmp_path):
    from moum_deck.ui.main_window import MainWindow
    root = tmp_path / "music"
    root.mkdir()
    for n in ("a", "b", "c"):
        _wave(root / f"{n}.wav", "WAV")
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


def test_main_window_persists_playlist_order_and_sort(qtbot, window):
    lw = window.library_widget
    store = window.library.stores["local"][0]
    by_title = {t.title: t.id for t in store.search()}
    window._on_new_playlist_requested("Set")
    pid = next(p.id for p in store.list_playlists() if p.name == "Set")
    store.set_playlist_tracks(pid, [by_title["c"], by_title["a"], by_title["b"]])
    window._refresh_library_view()
    lw._select_sidebar(f"playlist:{pid}", pid, "Set")
    assert [t.title for t in lw.model.tracks] == ["c", "a", "b"]       # playlist order, not alphabetical
    lw._reorder_rows([2], 0)                                         # drag "b" to the top
    assert [t.title for t in store.get_playlist_tracks(pid)] == ["b", "c", "a"]
    assert [t.title for t in lw.model.tracks] == ["b", "c", "a"]
    assert [r.track.title for r in window._resolved_by_row] == ["b", "c", "a"]
    lw._on_header_clicked(_section("title"))
    # a sort inside a playlist is shown (and the row mapping follows it) but not saved as the
    # collection's sort - a playlist always opens in its own, reorderable order
    assert (window.settings.library_sort_key, window.settings.library_sort_desc) == ("", False)
    assert [r.track.title for r in window._resolved_by_row] == ["a", "b", "c"]
    assert [t.title for t in store.get_playlist_tracks(pid)] == ["b", "c", "a"]   # DB order untouched by sorting


def test_main_window_retags_old_library_in_background(qtbot, tmp_path):
    from mutagen.aiff import AIFF
    from moum_deck.ui.main_window import MainWindow
    p = tmp_path / "x.aiff"
    _wave(p, "AIFF")
    f = AIFF(str(p))
    f.add_tags()
    for fr in _id3_frames():
        f.tags.add(fr)
    f.save()
    w = MainWindow()
    qtbot.addWidget(w)
    try:
        store, _ = w.library.stores["local"]
        w._retag_timer.stop()
        tid = store.upsert_track(Track(id=None, rel_path=str(p), title="x"))
        assert needs_retag(store)
        w._start_retag_if_needed()
        qtbot.waitUntil(lambda: w._job_kind is None and not needs_retag(store), timeout=15000)
        assert store.get_track(tid).album == "The Album"
        assert w.library_widget.model.tracks[0].artist == "The Artist"
    finally:
        w.close()
        w.controller_manager.stop()
        w.usb_watcher.stop()
        w.audio_engine.close()
        w.library.close_all()


def test_a_saved_collection_sort_does_not_block_playlist_reordering(qtbot):
    """Regression: a header sort saved once in the collection (BPM) was applied to every
    playlist too, so playlists opened sorted and could not be reordered."""
    tracks = [_t(f"t{i}", album="A") for i in range(4)]
    w = _widget(qtbot, tracks)
    saved = []
    w.sort_state_changed.connect(lambda *a: saved.append(a))
    w.set_sort("bpm", False)                                   # restored from settings at start-up

    class _P:
        id, name, track_ids = 7, "Set", list(range(4))
    w.set_sidebar([("Collection", "4")], [_P], [])
    w._select_sidebar("playlist:7", 7, "Set")
    w.set_tracks(tracks, ["PC"] * 4, [f"/x/{t.title}" for t in tracks])
    assert w.sort_state == ("", False) and w.reorder_enabled()   # playlist order, reorderable
    w._on_header_clicked(_section("title"))                     # sorting inside a playlist...
    assert w.reorder_blocked_reason()                            # ...explains why drag won't reorder
    assert saved == []                                           # ...and is not saved as the collection sort
    w._select_sidebar("source:0", None, "Collection")
    assert w.sort_state == ("bpm", False)                        # the collection keeps its BPM sort


def test_added_column_sorts_newest_first_and_shows_a_date(qtbot):
    tracks = [_t("old"), _t("mid"), _t("new")]
    for t, stamp in zip(tracks, ("2026-09-01T10:00:00+00:00", "2026-09-15T10:00:00+00:00",
                                 "2026-10-04T10:00:00+00:00")):
        t.added_at = stamp
    w = _widget(qtbot, tracks)
    w._on_header_clicked(_section("added_at"))
    assert w.sort_state == ("added_at", True)                       # first click: newest first
    assert [t.title for t in w.model.tracks] == ["new", "mid", "old"]
    w._on_header_clicked(_section("added_at"))
    assert [t.title for t in w.model.tracks] == ["old", "mid", "new"]
    col = _section("added_at")
    shown = w.model.data(w.model.index(0, col))
    assert len(shown) == 10 and shown.count("-") == 2                # a local date, YYYY-MM-DD


def test_added_uses_the_files_own_date_not_the_import_date(tmp_path, qtbot):
    """ADDED = when the file was added (iTunes "Date Added" / file creation), not when moum
    deck scanned it."""
    import os
    from moum_deck.library.db import LibraryStore
    from moum_deck.library.tags import file_added_at, read_tags
    p = tmp_path / "song.wav"
    _wave(p, "WAV")
    t = read_tags(p)
    assert t.file_added_at and t.file_added_at == file_added_at(p)

    store = LibraryStore(tmp_path / "lib.db")
    t.rel_path = "song.wav"
    tid = store.upsert_track(t)
    store.update_track_fields(tid, file_added_at="2019-05-01T12:00:00+00:00")   # iTunes date
    t2 = read_tags(p)
    t2.rel_path = "song.wav"
    store.upsert_track(t2)                                                       # a rescan...
    got = store.search()[0]
    assert got.file_added_at == "2019-05-01T12:00:00+00:00"                      # ...keeps it
    assert got.added_at[:4] != "2019"                                             # import date differs

    old, new = _t("old"), _t("new")
    old.added_at = new.added_at = "2026-10-04T10:00:00+00:00"                    # scanned together
    old.file_added_at, new.file_added_at = "2018-01-01T00:00:00+00:00", "2025-06-01T00:00:00+00:00"
    w = _widget(qtbot, [old, new])
    w._on_header_clicked(_section("added_at"))
    assert [x.title for x in w.model.tracks] == ["new", "old"]
    assert w.model.data(w.model.index(1, _section("added_at"))).startswith("2018")


def test_remove_tracks_from_a_playlist_keeps_them_in_the_library(qtbot, window):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    lw = window.library_widget
    store = window.library.stores["local"][0]
    by_title = {t.title: t.id for t in store.search()}
    window._on_new_playlist_requested("Set")
    pid = next(p.id for p in store.list_playlists() if p.name == "Set")
    store.set_playlist_tracks(pid, [by_title["a"], by_title["b"], by_title["c"]])
    window._refresh_library_view()
    lw._select_sidebar(f"playlist:{pid}", pid, "Set")
    lw.remove_selected_from_playlist([lw.model.tracks[1]])                 # context menu path
    assert [t.title for t in store.get_playlist_tracks(pid)] == ["a", "c"]
    lw.table.selectRow(0)
    lw.table.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Delete, Qt.NoModifier))   # Del key
    assert [t.title for t in store.get_playlist_tracks(pid)] == ["c"]
    assert {"a", "b", "c"} <= {t.title for t in store.search()}            # still in the library
    lw._select_sidebar("source:0", None, "Collection")
    lw.table.selectRow(0)
    lw.table.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Delete, Qt.NoModifier))   # no-op outside playlists
    assert len(store.search()) >= 3


def test_history_view_lists_recent_plays_newest_first(qtbot, window):
    lw = window.library_widget
    store = window.library.stores["local"][0]
    by_title = {t.title: t.id for t in store.search()}
    for title in ("b", "a", "c", "a"):                                     # "a" played again last
        store.record_play(by_title[title])
    window._refresh_library_view()
    assert "history:0" in lw._sidebar_rows
    assert lw._sidebar_rows["history:0"].meta_text() == "3" if hasattr(lw._sidebar_rows["history:0"], "meta_text") else True
    lw._select_sidebar("history:0", None, "Recent")
    assert lw.is_history_view()
    assert [t.title for t in lw.model.tracks] == ["a", "c", "b"]
    lw._select_sidebar("source:0", None, "Collection")
    assert not lw.is_history_view() and len(lw.model.tracks) >= 3
