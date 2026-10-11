"""Preferences > Library: where the tracks come from - recording scanned folders / imports,
reconstructing the list for libraries built before it existed, removing a source (tracks leave
the library, files on disk stay) and the Settings page that shows and drives all of it."""
import plistlib
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from moum_deck.library import sources as src
from moum_deck.library.db import LibraryStore
from moum_deck.library.jobs import import_itunes_tracks
from moum_deck.library.models import CuePointRecord, Track
from moum_deck.library.scanner import scan_folder


def _wav(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    sr = 8000
    t = np.arange(sr // 2) / sr
    sf.write(str(path), (0.2 * np.sin(2 * np.pi * 440 * t)).astype(np.float32), sr)
    return path


@pytest.fixture
def two_folders(tmp_path):
    a = tmp_path / "music" / "House"
    b = tmp_path / "music" / "Techno"
    for folder, names in ((a, ["h1.wav", "h2.wav"]), (b, ["t1.wav"])):
        for n in names:
            _wav(folder / n)
    return a, b


@pytest.fixture
def store(tmp_path):
    s = LibraryStore(tmp_path / "lib.db")
    yield s
    s.close()


def _scan_and_record(store, folder):
    sid = src.record_folder(store, folder)
    scan_folder(store, folder, None)
    src.finish_source(store, sid)
    return sid


# ---- recording / listing -------------------------------------------------------------------
def test_record_folder_is_idempotent_and_counts_tracks(store, two_folders):
    a, b = two_folders
    sid = _scan_and_record(store, a)
    assert src.record_folder(store, a) == sid                    # same folder, same source
    _scan_and_record(store, b)
    listed = {s.path: s for s in src.list_sources(store)}
    assert set(listed) == {str(a), str(b)}
    assert listed[str(a)].track_count == 2 and listed[str(b)].track_count == 1
    assert listed[str(a)].last_scanned and src.format_when(listed[str(a)].last_scanned)
    assert listed[str(a)].available and listed[str(a)].kind == src.KIND_FOLDER


def test_unfinished_scan_keeps_no_timestamp(store, two_folders):
    a, _ = two_folders
    sid = src.record_folder(store, a)
    scan_folder(store, a, None, should_cancel=lambda: True)      # cancelled before anything was read
    assert [s.last_scanned for s in src.list_sources(store)] == [""]
    assert sid


def test_folder_prefix_does_not_match_sibling_with_same_start(store, tmp_path):
    _wav(tmp_path / "m" / "Rock" / "a.wav")
    _wav(tmp_path / "m" / "Rock2" / "b.wav")
    _scan_and_record(store, tmp_path / "m" / "Rock")
    _scan_and_record(store, tmp_path / "m" / "Rock2")
    assert sorted(s.track_count for s in src.list_sources(store)) == [1, 1]


def test_itunes_import_records_its_tracks(store, tmp_path):
    from moum_deck.library.itunes_import import ITunesTrack
    xml = tmp_path / "Library.xml"
    xml.write_text("x")
    sid = src.record_itunes(store, xml)
    tracks = [ITunesTrack(tmp_path / f"i{i}.mp3", f"t{i}", "", "", "", None, 1.0, None, 0) for i in range(3)]
    res = import_itunes_tracks(store, tracks, source_id=sid)
    src.finish_source(store, sid)
    assert res.imported == 3
    (only,) = src.list_sources(store)
    assert only.kind == src.KIND_ITUNES and only.track_count == 3 and only.path == str(xml)


# ---- libraries from before sources were recorded -----------------------------------------------
def test_derive_roots_groups_by_common_folder(tmp_path):
    files = [str(tmp_path / "m" / "House" / "a.wav"), str(tmp_path / "m" / "House" / "x" / "b.wav"),
             str(tmp_path / "m" / "Techno" / "c.wav")]
    assert src.derive_roots(files[:2]) == [str(tmp_path / "m" / "House")]
    assert src.derive_roots(files) == [str(tmp_path / "m")]
    assert src.derive_roots([]) == []


def test_session_roots_split_scans_that_happened_apart(tmp_path):
    p = lambda *parts: str(tmp_path.joinpath(*parts))  # noqa: E731
    entries = [("2026-01-01T10:00:00+00:00", p("m", "House", "a.wav")),
               ("2026-01-01T10:00:05+00:00", p("m", "House", "x", "b.wav")),
               ("2026-01-01T12:00:00+00:00", p("m", "Techno", "c.wav")),
               # a later rescan added one file deeper inside the first folder: not a new source
               ("2026-02-01T09:00:00+00:00", p("m", "House", "x", "new.wav"))]
    assert src.derive_session_roots(entries) == [p("m", "House"), p("m", "Techno")]
    assert src.derive_session_roots([]) == []


def test_ensure_sources_reconstructs_an_old_library(store, two_folders, tmp_path):
    from moum_deck.library.itunes_import import ITunesTrack
    a, b = two_folders
    scan_folder(store, a, None)                          # as before: nothing recorded
    other = tmp_path / "elsewhere"
    _wav(other / "z.wav")
    scan_folder(store, other, None)
    for t in store.search():                             # the second scan happened hours later
        if t.rel_path.startswith(str(other)):
            store.update_track_fields(t.id, added_at="2026-01-02T10:00:00+00:00")
        else:
            store.update_track_fields(t.id, added_at="2026-01-01T10:00:00+00:00")
    imported = [ITunesTrack(tmp_path / "gone" / f"i{i}.mp3", f"i{i}", "", "", "", None, 1.0, None, 0) for i in range(2)]
    import_itunes_tracks(store, imported)                # an iTunes import: no scan cache rows
    assert src.list_sources(store) == []

    assert src.ensure_sources(store, known_folders=[], itunes_xml_path="") is True
    listed = {(s.kind, s.path): s.track_count for s in src.list_sources(store)}
    assert listed[(src.KIND_FOLDER, str(a))] == 2
    assert listed[(src.KIND_FOLDER, str(other))] == 1
    assert listed[(src.KIND_ITUNES, "")] == 2
    assert sum(listed.values()) == store.track_count() == 5    # every track belongs to a source
    assert src.ensure_sources(store) is False             # only once
    assert len(src.list_sources(store)) == 3


def test_ensure_sources_keeps_the_folders_the_settings_know(store, two_folders, tmp_path):
    a, b = two_folders
    scan_folder(store, a, None)
    scan_folder(store, b, None)
    music = a.parent
    src.ensure_sources(store, known_folders=[str(music)])
    (only,) = src.list_sources(store)
    assert only.path == str(music) and only.track_count == 3


# ---- removing a source -------------------------------------------------------------------------
def test_remove_source_deletes_tracks_but_never_files(store, two_folders):
    a, b = two_folders
    sid_a = _scan_and_record(store, a)
    _scan_and_record(store, b)
    keep_track = store.get_track_by_path(str(b / "t1.wav"))
    gone = store.get_track_by_path(str(a / "h1.wav"))
    store.set_cue_points(gone.id, [CuePointRecord(1, 1.0, "#fff", "x")])
    pl = store.create_playlist("Set")
    store.set_playlist_tracks(pl, [gone.id, keep_track.id])
    store.record_play(gone.id)

    plan = src.plan_removal(store, sid_a)
    assert len(plan.remove_ids) == 2 and plan.in_playlists == 1 and plan.kept_shared == 0
    done = src.remove_source(store, sid_a)
    assert done.remove_ids == plan.remove_ids

    assert store.get_track_by_path(str(a / "h1.wav")) is None
    assert store.get_cue_points(gone.id) == [] and store.get_history() == []
    assert store.get_playlist(pl).track_ids == [keep_track.id]       # taken out of the playlist, which stays
    assert [s.path for s in src.list_sources(store)] == [str(b)]
    assert (a / "h1.wav").is_file() and (a / "h2.wav").is_file()      # music files untouched
    # the scan cache went too, so adding the folder again reads the files again
    res = scan_folder(store, a, None)
    assert len(res.added_or_updated) == 2 and store.track_count() == 3


def test_remove_keeps_tracks_another_source_still_covers(store, two_folders):
    a, b = two_folders
    parent = a.parent
    sid_parent = _scan_and_record(store, parent)       # House + Techno
    sid_a = src.record_folder(store, a)                # nested source
    plan = src.plan_removal(store, sid_a)
    assert plan.remove_ids == [] and plan.kept_shared == 2
    src.remove_source(store, sid_a)
    assert store.track_count() == 3                    # still loaded through the parent folder
    plan = src.plan_removal(store, sid_parent)
    assert len(plan.remove_ids) == 3


def test_removing_an_import_keeps_tracks_that_a_folder_covers(store, two_folders):
    from moum_deck.library.itunes_import import ITunesTrack
    a, _ = two_folders
    _scan_and_record(store, a)
    sid = src.record_itunes(store, "")
    tracks = [ITunesTrack(a / "h1.wav", "h1", "", "", "", None, 1.0, None, 0),
              ITunesTrack(a.parent / "only_in_itunes.mp3", "x", "", "", "", None, 1.0, None, 0)]
    import_itunes_tracks(store, tracks, source_id=sid)
    plan = src.plan_removal(store, sid)
    assert len(plan.remove_ids) == 1 and plan.kept_shared == 1
    src.remove_source(store, sid)
    assert store.get_track_by_path(str(a / "h1.wav")) is not None


def test_snapshot_lists_total_sources_and_usb(tmp_path, two_folders):
    a, _ = two_folders
    local = LibraryStore(tmp_path / "local.db")
    usb = LibraryStore(tmp_path / "usb.db")
    usb.upsert_track(Track(id=None, rel_path="song.mp3", title="s", added_at=""))
    _scan_and_record(local, a)
    snap = src.snapshot({"local": (local, None), str(tmp_path / "STICK"): (usb, tmp_path / "STICK")})
    assert snap.local_total == 2 and len(snap.sources) == 1
    assert [(u.name, u.track_count) for u in snap.usb] == [("STICK", 1)]
    local.close()
    usb.close()


# ---- the Settings page -------------------------------------------------------------------------
@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _page(qapp, snapshot):
    from moum_deck.config import AppSettings
    from moum_deck.ui.settings_dialog import SettingsPage
    page = SettingsPage(AppSettings(), None)
    page.library_provider = lambda: snapshot
    page.refresh_library()
    return page


def _snapshot(tmp_path, with_usb=True):
    s1 = src.LibrarySource(1, "folder", str(tmp_path / "A"), "2026-10-02T05:03:11+00:00", 12, True)
    s2 = src.LibrarySource(2, "itunes", str(tmp_path / "Library.xml"), "", 3, False)
    usb = [src.UsbInfo("E:\\", "E:\\", 40)] if with_usb else []
    return src.LibrarySnapshot(local_total=15, sources=[s1, s2], usb=usb)


def test_settings_page_lists_sources_and_emits_actions(qapp, tmp_path):
    page = _page(qapp, _snapshot(tmp_path))
    assert set(page.library_rows) == {1, 2}
    rescans, removes = [], []
    page.source_rescan_requested.connect(rescans.append)
    page.source_remove_requested.connect(removes.append)
    page.library_rows[1]["rescan"].click()
    page.library_rows[1]["remove"].click()
    page.library_rows[2]["remove"].click()
    assert rescans == [1] and removes == [1, 2]
    assert not page.library_rows[2]["rescan"].isEnabled()          # its file is gone: nothing to re-import
    texts = _all_texts(page)
    assert any("15 tracks" in t for t in texts)
    assert any("12 tracks" in t and "Last scanned" in t for t in texts)
    assert any(t == "USB" for t in texts) and any("40 tracks" in t for t in texts)
    page.deleteLater()


def _all_texts(page):
    from PySide6.QtWidgets import QAbstractButton, QLabel

    from moum_deck.ui.settings_dialog import _ElidedLabel
    out = []
    for w in page.sections.widget(1).findChildren(QLabel):
        out.append(w.text())
    for w in page.sections.widget(1).findChildren(QAbstractButton):
        out.append(w.text())
    for w in page.sections.widget(1).findChildren(_ElidedLabel):
        out.append(w.text())
    return out


def test_settings_page_shows_cancel_for_the_running_job_and_locks_the_rest(qapp, tmp_path):
    page = _page(qapp, _snapshot(tmp_path, with_usb=False))
    cancels = []
    page.job_cancel_requested.connect(lambda: cancels.append(1))
    page.set_job_state({"kind": "scan", "source_id": 1, "text": "Scanning  3 / 10", "done": 3, "total": 10})
    assert set(page.library_rows[1]) == {"cancel"}                 # the running source: Cancel only
    assert not page.library_rows[2]["remove"].isEnabled()           # others locked while a job runs
    assert not page.add_folder_button.isEnabled()
    page.library_rows[1]["cancel"].click()
    page.job_cancel_button.click()
    assert cancels == [1, 1]
    # a progress tick only moves the gauge (no rebuild)
    bar = page.job_bar
    page.set_job_state({"kind": "scan", "source_id": 1, "text": "Scanning  4 / 10", "done": 4, "total": 10})
    assert page.job_bar is bar and page.job_label.text().endswith("4 / 10")
    page.set_job_state(None)
    assert {"rescan", "remove"} <= set(page.library_rows[1])
    page.deleteLater()


# ---- the main window wiring --------------------------------------------------------------------
def _wait(qapp, cond, timeout=30.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        qapp.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def window(qapp):
    from moum_deck.ui.main_window import MainWindow
    w = MainWindow()
    yield w
    w.close()
    w.controller_manager.stop()
    w.usb_watcher.stop()
    w.audio_engine.close()
    w.library.close_all()


def test_scan_records_the_source_and_rescan_runs_a_job(qapp, window, two_folders):
    a, _ = two_folders
    w = window
    w._on_scan_folder(str(a))
    assert w._job_kind == "scan"
    assert _wait(qapp, lambda: w._job_kind is None)
    store = w.library.stores["local"][0]
    (s,) = src.list_sources(store)
    assert s.path == str(a) and s.track_count == 2 and s.last_scanned
    assert w.settings.library_folders == [str(a)]                    # mirrored into the settings

    _wav(a / "h3.wav")                                               # a new file appears
    w._on_source_rescan(s.id)
    assert w._job_kind == "scan" and w._job_source_id == s.id
    assert _wait(qapp, lambda: w._job_kind is None)
    assert src.list_sources(store)[0].track_count == 3


def test_settings_page_follows_the_job_state(qapp, window, two_folders):
    a, _ = two_folders
    w = window
    w._open_settings_dialog()
    page = w.settings_page
    w._on_scan_folder(str(a))
    assert page._job is not None and page._job["kind"] == "scan"
    assert _wait(qapp, lambda: w._job_kind is None)
    assert page._job is None
    (sid,) = page.library_rows
    assert {"rescan", "remove"} <= set(page.library_rows[sid])


def test_remove_asks_first_and_cancel_changes_nothing(qapp, window, two_folders, monkeypatch):
    a, _ = two_folders
    w = window
    w._on_scan_folder(str(a))
    assert _wait(qapp, lambda: w._job_kind is None)
    store = w.library.stores["local"][0]
    sid = src.list_sources(store)[0].id
    asked = []
    monkeypatch.setattr(w, "_confirm_remove_source", lambda plan: asked.append(plan) or False)
    w._on_source_remove(sid)
    assert len(asked) == 1 and len(asked[0].remove_ids) == 2
    assert store.track_count() == 2 and len(src.list_sources(store)) == 1


def test_removal_message_states_the_count_and_the_playlist_effect(store, two_folders):
    from moum_deck.ui.main_window import MainWindow
    a, _ = two_folders
    sid = _scan_and_record(store, a)
    pl = store.create_playlist("P")
    store.set_playlist_tracks(pl, [store.get_track_by_path(str(a / "h1.wav")).id])
    text = MainWindow.removal_message(src.plan_removal(store, sid))
    assert "2 tracks will be removed" in text
    assert "1 of them is in a playlist" in text and "taken out of it" in text
    assert "not touched" in text


def test_remove_while_a_deck_has_the_track_loaded_keeps_the_deck_working(qapp, window, two_folders, monkeypatch):
    a, _ = two_folders
    w = window
    w._on_scan_folder(str(a))
    assert _wait(qapp, lambda: w._job_kind is None)
    store = w.library.stores["local"][0]
    sid = src.list_sources(store)[0].id
    resolved = next(r for r in w.library.search_all() if r.track.title or True)
    deck = w.audio_engine.mixer.decks["1"]
    deck._resolved_track = resolved                    # as if it had been loaded onto deck A
    w._loaded_tracks["1"] = (resolved.track.id, resolved.track.rel_path)
    w._loading["2"] = (("local", resolved.track.id, resolved.track.rel_path), 7)   # a load still in flight
    monkeypatch.setattr(w, "_confirm_remove_source", lambda plan: True)

    w._on_source_remove(sid)

    assert store.track_count() == 0 and src.list_sources(store) == []
    assert deck._resolved_track is None and "1" not in w._loaded_tracks and "2" not in w._loading
    w._persist_deck_cues_and_loop("1")                 # a cue / grid edit afterwards must not fail
    w._refresh_deck_ui()
    assert w.library_widget.model.rowCount() == 0
    assert (a / "h1.wav").is_file()


def test_old_library_gets_its_sources_when_the_window_opens(qapp, tmp_path, two_folders):
    """A library scanned before sources were recorded shows up in Settings > Library."""
    from moum_deck.library.manager import LibraryManager
    from moum_deck.ui.main_window import MainWindow
    a, b = two_folders
    manager = LibraryManager()                         # (app data dir is isolated by conftest)
    scan_folder(manager.stores["local"][0], a, None)
    manager.close_all()
    w = MainWindow()
    try:
        (s,) = src.list_sources(w.library.stores["local"][0])
        assert s.path == str(a) and s.track_count == 2
        assert w.settings.library_folders == [str(a)]
    finally:
        w.close()
        w.controller_manager.stop()
        w.usb_watcher.stop()
        w.audio_engine.close()
        w.library.close_all()


def test_itunes_import_records_the_xml_as_a_source(qapp, window, tmp_path):
    w = window
    song = _wav(tmp_path / "itunes" / "s.wav")
    xml = tmp_path / "Library.xml"
    xml.write_bytes(plistlib.dumps({"Tracks": {"1": {"Name": "S", "Artist": "A",
                                                     "Location": song.resolve().as_uri()}}}))
    w._on_itunes_import(str(xml))
    assert _wait(qapp, lambda: w._job_kind is None)
    store = w.library.stores["local"][0]
    (s,) = src.list_sources(store)
    assert s.kind == src.KIND_ITUNES and s.path == str(xml) and s.track_count == 1 and s.last_scanned
    assert w.settings.itunes_xml_path == str(xml)
    w._on_source_rescan(s.id)                           # Re-import runs the import job again
    assert w._job_kind == "import"
    assert _wait(qapp, lambda: w._job_kind is None)
