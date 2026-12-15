"""rekordbox.xml import (gap list item 1): tracks, key / rating / grid / hot cues / loop,
playlists with their folders, what is kept when moum deck already has its own work, and the
imported grid surviving the analysis that fills in the waveform."""
import time
from pathlib import Path
from urllib.parse import quote

import numpy as np
import pytest
import soundfile as sf

from moum_deck.library import sources as src
from moum_deck.library.analysis_pipeline import (IMPORTED_GRID_VERSION, analyze_and_store,
                                                 grid_is_edited, needs_analysis)
from moum_deck.library.db import LibraryStore
from moum_deck.library.jobs import AnalysisItem, collect_unanalysed, import_rekordbox_library
from moum_deck.library.models import BeatGridRecord, CuePointRecord
from moum_deck.library.rekordbox_import import (RekordboxLibraryError, is_rekordbox_xml, key_to_camelot,
                                                parse_rekordbox_xml)


def _wav(path: Path, seconds: float = 4.0, sr: int = 22050) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(seconds * sr)
    sig = np.zeros(n, np.float32)
    for k in range(0, n, int(sr * 0.5)):                 # a click every half second (120 BPM)
        sig[k:k + 200] = np.hanning(400)[200:].astype(np.float32) * 0.8
    sf.write(str(path), sig, sr)
    return path


def _url(path: Path) -> str:
    """rekordbox writes file://localhost/ + the percent-encoded path."""
    return "file://localhost" + quote(path.resolve().as_posix(), safe="/:")


def _xml(tmp_path: Path, a: Path, b: Path, extra_tracks: str = "", playlists: str | None = None) -> Path:
    if playlists is None:
        playlists = f"""
    <NODE Type="0" Name="ROOT" Count="2">
      <NODE Name="Gigs" Type="0" Count="1">
        <NODE Name="Friday" Type="1" KeyType="0" Entries="3">
          <TRACK Key="2"/><TRACK Key="1"/><TRACK Key="2"/><TRACK Key="99"/>
        </NODE>
      </NODE>
      <NODE Name="By path" Type="1" KeyType="1" Entries="1"><TRACK Key="{_url(a)}"/></NODE>
      <NODE Name="Empty" Type="1" KeyType="0" Entries="0"/>
    </NODE>"""
    text = f"""<?xml version="1.0" encoding="UTF-8"?>
<DJ_PLAYLISTS Version="1.0.0">
  <PRODUCT Name="rekordbox" Version="6.8.5" Company="AlphaTheta"/>
  <COLLECTION Entries="4">
    <TRACK TrackID="1" Name="Alpha &amp; Co" Artist="Artist A" Album="LP" Genre="House" Kind="WAV File"
           TotalTime="4" Year="2021" AverageBpm="120.00" DateAdded="2023-05-06" BitRate="352" Comments="nice"
           Rating="204" Tonality="Am" TrackNumber="3" Location="{_url(a)}">
      <TEMPO Inizio="0.120" Bpm="120.00" Metro="4/4" Battito="2"/>
      <TEMPO Inizio="60.120" Bpm="121.00" Metro="4/4" Battito="1"/>
      <POSITION_MARK Name="" Type="0" Start="0.120" Num="-1"/>
      <POSITION_MARK Name="" Type="0" Start="2.000" Num="-1"/>
      <POSITION_MARK Name="Drop" Type="0" Start="1.120" Num="0" Red="40" Green="226" Blue="20"/>
      <POSITION_MARK Name="" Type="0" Start="2.620" Num="2"/>
      <POSITION_MARK Name="" Type="4" Start="1.000" End="3.000" Num="-1"/>
    </TRACK>
    <TRACK TrackID="2" Name="Beta" Artist="Artist B" TotalTime="4" AverageBpm="0.00" Rating="0"
           Tonality="08B" Location="{_url(b)}">
      <TEMPO Inizio="0.050" Bpm="128.00" Metro="4/4" Battito="1"/>
      <POSITION_MARK Name="" Type="4" Start="0.500" End="1.437" Num="1"/>
    </TRACK>
    <TRACK TrackID="3" Name="Gone" TotalTime="200" Location="{_url(tmp_path / 'elsewhere' / 'gone.wav')}"/>
    <TRACK TrackID="4" Name="Stream" Location="https://example.com/track/1"/>
    {extra_tracks}
  </COLLECTION>
  <PLAYLISTS>{playlists}
  </PLAYLISTS>
</DJ_PLAYLISTS>
"""
    path = tmp_path / "rekordbox.xml"
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def files(tmp_path):
    return _wav(tmp_path / "music" / "alpha #1.wav"), _wav(tmp_path / "music" / "beta.wav")


@pytest.fixture
def store(tmp_path):
    s = LibraryStore(tmp_path / "lib.db")
    yield s
    s.close()


def _no_tags(path):          # the tag read of a new file is not what these tests look at
    from moum_deck.library.models import Track
    return Track(id=None, rel_path="", title=path.stem, file_format=path.suffix.lstrip("."), has_artwork=True)


# ---- reading the file ------------------------------------------------------------------------
@pytest.mark.parametrize("text, code", [
    ("Am", "8A"), ("A", "11B"), ("F#m", "11A"), ("Gbm", "11A"), ("Ebm", "2A"), ("Bb", "6B"),
    ("C", "8B"), ("Cmaj", "8B"), ("C major", "8B"), ("A minor", "8A"), ("08A", "8A"), ("12B", "12B"),
    ("1a", "1A"), ("", ""), (None, ""), ("13A", ""), ("H", ""), ("weird", ""),
])
def test_key_names_and_camelot_codes_become_our_camelot_code(text, code):
    assert key_to_camelot(text) == code


def test_parse_reads_tracks_grid_cues_and_playlists(tmp_path, files):
    a, b = files
    lib = parse_rekordbox_xml(_xml(tmp_path, a, b))
    assert [t.title for t in lib.tracks] == ["Alpha & Co", "Beta"]
    t1, t2 = lib.tracks
    assert t1.path == a.resolve()                     # '#' and a space in the name survive the URL
    assert (t1.artist, t1.album, t1.genre, t1.year, t1.comment) == ("Artist A", "LP", "House", 2021, "nice")
    assert t1.bpm == 120.0 and t1.musical_key == "8A" and t1.rating == 4 and t1.track_number == 3
    assert t1.date_added == "2023-05-06T00:00:00+00:00"
    # Battito 2 at 0.12 s: the bar's 1 is one beat (0.5 s) earlier -> folded into the first bar
    assert t1.grid_bpm == 120.0 and t1.grid_first_beat_sec == pytest.approx(1.62)
    assert t1.tempo_changes                          # a second tempo: first one used, counted
    assert [(c.index, c.position_sec, c.color, c.name) for c in t1.hot_cues] == [
        (1, 1.12, "#28e214", "Drop"), (3, 2.62, None, "")]
    assert t1.loop == (1.0, 3.0) and t1.memory_cues == 2
    # no AverageBpm: the grid's tempo; a hot loop becomes the saved loop and also a hot cue
    assert t2.bpm == 128.0 and t2.musical_key == "8B" and t2.rating == 0
    assert t2.loop == (0.5, 1.437) and [c.index for c in t2.hot_cues] == [2]
    assert not t2.tempo_changes
    assert len(lib.missing_files) == 1 and lib.missing_files[0].endswith("gone.wav")
    assert lib.unsupported == 1
    assert [(p.name, p.track_keys, p.key_is_location) for p in lib.playlists] == [
        ("Gigs / Friday", ["2", "1", "2", "99"], False),
        ("By path", [_url(a)], True),
        ("Empty", [], False)]


def test_not_a_rekordbox_file_is_refused(tmp_path):
    other = tmp_path / "Library.xml"
    other.write_text('<?xml version="1.0"?><plist version="1.0"><dict/></plist>')
    assert not is_rekordbox_xml(other)
    with pytest.raises(RekordboxLibraryError):
        parse_rekordbox_xml(other)
    broken = tmp_path / "broken.xml"
    broken.write_text("<DJ_PLAYLISTS><COLLECTION><TRACK")
    assert is_rekordbox_xml(broken)
    with pytest.raises(RekordboxLibraryError):
        parse_rekordbox_xml(broken)
    with pytest.raises(RekordboxLibraryError):
        parse_rekordbox_xml(tmp_path / "missing.xml")
    no_collection = tmp_path / "empty.xml"
    no_collection.write_text("<DJ_PLAYLISTS Version='1.0.0'><PRODUCT Name='rekordbox'/></DJ_PLAYLISTS>")
    with pytest.raises(RekordboxLibraryError):
        parse_rekordbox_xml(no_collection)


# ---- writing it into the library -------------------------------------------------------------
def _import(store, xml, **kw):
    return import_rekordbox_library(store, parse_rekordbox_xml(xml), xml_path=str(xml), read_tags=_no_tags, **kw)


def test_import_writes_tracks_grid_cues_loop_and_playlists(tmp_path, files, store):
    a, b = files
    xml = _xml(tmp_path, a, b)
    r = _import(store, xml)
    assert (r.imported, r.grids, r.cues, r.playlists, r.missing, r.unsupported) == (2, 2, 2, 2, 1, 1)
    assert r.memory_cues == 2 and r.tempo_changes == 1
    t1 = store.get_track_by_path(str(a.resolve()))
    assert (t1.title, t1.bpm, t1.musical_key, t1.rating, t1.comment) == ("Alpha & Co", 120.0, "8A", 4, "nice")
    assert t1.file_added_at == "2023-05-06T00:00:00+00:00" and t1.has_artwork
    grid = store.get_beatgrid(t1.id)
    assert grid.analysis_version == IMPORTED_GRID_VERSION and grid_is_edited(grid)
    assert (grid.bpm, grid.first_beat_sec) == (120.0, pytest.approx(1.62))
    cues = store.get_cue_points(t1.id)
    assert [(c.index, c.position_sec, c.color, c.name) for c in cues] == [
        (1, 1.12, "#28e214", "Drop"), (3, 2.62, "#f2c300", "")]   # no colour: the pad's own
    assert [(l.start_sec, l.end_sec) for l in store.get_loops(t1.id)] == [(1.0, 3.0)]
    t2 = store.get_track_by_path(str(b.resolve()))
    by_name = {p.name: p for p in store.list_playlists()}
    assert set(by_name) == {"Gigs / Friday", "By path"}            # an empty list is not made
    assert by_name["Gigs / Friday"].track_ids == [t2.id, t1.id]    # once each, unknown key skipped
    assert by_name["By path"].track_ids == [t1.id]
    # the imported grid still wants one analysis here (waveform, key when missing)
    assert needs_analysis(grid)
    items = [AnalysisItem("local", store, None, t) for t in (t1, t2)]
    assert len(collect_unanalysed(items)) == 2


def test_reimport_refills_its_playlists_and_keeps_moum_decks_own_work(tmp_path, files, store):
    a, b = files
    xml = _xml(tmp_path, a, b)
    _import(store, xml)
    t1 = store.get_track_by_path(str(a.resolve()))
    t2 = store.get_track_by_path(str(b.resolve()))
    # work done in moum deck afterwards: cues on track 1, a hand-edited grid on track 2, a rating
    store.set_cue_points(t1.id, [CuePointRecord(index=5, position_sec=3.3, color="#2bb673", name="mine")])
    store.set_beatgrid(t2.id, BeatGridRecord(bpm=127.5, first_beat_sec=0.2, analysis_version=5,
                                             analysed_bpm=128.0, analysed_first_beat_sec=0.05))
    store.update_track_fields(t2.id, rating=2)
    own = store.create_playlist("Gigs / Friday (mine)")
    store.set_playlist_tracks(own, [t1.id])
    pid = next(p.id for p in store.list_playlists() if p.name == "Gigs / Friday")
    store.set_playlist_tracks(pid, [t1.id])                       # changed here meanwhile

    r = _import(store, xml)
    assert r.cues_kept == 2 and r.grids_kept == 1        # cues are already here on both tracks
    assert [c.name for c in store.get_cue_points(t1.id)] == ["mine"]
    assert store.get_beatgrid(t2.id).bpm == 127.5
    assert store.get_track(t2.id).rating == 2
    names = sorted(p.name for p in store.list_playlists())
    assert names == ["By path", "Gigs / Friday", "Gigs / Friday (mine)"]      # no second copy
    assert store.get_playlist(pid).track_ids == [t2.id, t1.id]              # refilled from the file
    assert store.get_playlist(own).track_ids == [t1.id]                     # the user's own list untouched

    # a playlist of the import deleted here comes back as a new one, not as an error
    store.delete_playlist(pid)
    _import(store, xml)
    assert sorted(p.name for p in store.list_playlists()) == names


def test_import_records_a_source_that_can_be_removed_again(tmp_path, files, store):
    a, b = files
    xml = _xml(tmp_path, a, b)
    sid = src.record_rekordbox(store, xml)
    _import(store, xml, source_id=sid)
    src.finish_source(store, sid)
    (s,) = src.list_sources(store)
    assert s.kind == src.KIND_REKORDBOX and s.path == str(xml) and s.track_count == 2 and s.last_scanned
    src.remove_source(store, sid)
    assert store.is_empty()
    assert a.exists() and b.exists()                       # files are never touched


def test_cancel_stops_before_the_playlists(tmp_path, files, store):
    a, b = files
    r = _import(store, _xml(tmp_path, a, b), should_cancel=lambda: True)
    assert r.cancelled and r.imported == 0 and store.list_playlists() == []


def test_analysis_keeps_the_imported_grid_and_key_and_fills_the_analysed_copy(tmp_path, files, store):
    a, b = files
    _import(store, _xml(tmp_path, a, b))
    t1 = store.get_track_by_path(str(a.resolve()))
    analyze_and_store(store, None, t1)
    grid = store.get_beatgrid(t1.id)
    assert (grid.bpm, grid.first_beat_sec) == (120.0, pytest.approx(1.62))   # rekordbox's grid stays
    assert grid.analysis_version > IMPORTED_GRID_VERSION and grid.analysed_bpm is not None
    assert not needs_analysis(grid)                                        # done once, not again
    assert store.get_track(t1.id).musical_key == "8A"                      # rekordbox's key stays
    assert store.get_waveform(t1.id) is not None
    # the next import does not take the grid over again (it is the user's grid now)
    r = _import(store, _xml(tmp_path, a, b))
    assert r.grids_kept >= 1


def test_imported_track_without_a_key_gets_the_analysed_one(tmp_path, store):
    c = _wav(tmp_path / "music" / "c.wav")
    xml = tmp_path / "rekordbox.xml"
    xml.write_text(f"""<DJ_PLAYLISTS Version="1.0.0"><COLLECTION Entries="1">
      <TRACK TrackID="7" Name="C" Location="{_url(c)}"><TEMPO Inizio="0" Bpm="120" Battito="1"/></TRACK>
      </COLLECTION><PLAYLISTS><NODE Type="0" Name="ROOT"/></PLAYLISTS></DJ_PLAYLISTS>""")
    _import(store, xml)
    t = store.get_track_by_path(str(c.resolve()))
    assert t.musical_key == ""
    analyze_and_store(store, None, t)
    assert store.get_track(t.id).musical_key != ""


def test_old_rows_without_a_version_still_read_as_version_1(tmp_path, store):
    t = store.upsert_track(__import__("moum_deck.library.models", fromlist=["Track"]).Track(
        id=None, rel_path=str(tmp_path / "x.wav"), title="x"))
    store.set_beatgrid(t, BeatGridRecord(bpm=120.0, first_beat_sec=0.0))
    with store._cursor() as cur:
        cur.execute("UPDATE beatgrid SET analysis_version = NULL WHERE track_id = ?", (t,))
    assert store.get_beatgrid(t).analysis_version == 1
    assert store.beatgrid_states()[t] == (1, False)


# ---- the window ------------------------------------------------------------------------------
@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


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


def _wait(qapp, cond, timeout=30.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        qapp.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_window_imports_rekordbox_from_either_import_entry_and_reimports(qapp, window, tmp_path, files):
    a, b = files
    xml = _xml(tmp_path, a, b)
    w = window
    w._on_itunes_import(str(xml))              # picked in the iTunes dialog: recognised as rekordbox
    assert w._job_kind == "import"
    assert _wait(qapp, lambda: w._job_kind is None)
    store = w.library.stores["local"][0]
    (s,) = src.list_sources(store)
    assert s.kind == src.KIND_REKORDBOX and s.track_count == 2
    assert w.settings.itunes_xml_path != str(xml)           # not mistaken for an iTunes library
    assert "rekordbox import finished: 2 tracks" in w.statusBar().currentMessage()
    assert "1 files were not found" in w.statusBar().currentMessage()
    assert sorted(p.name for p in store.list_playlists()) == ["By path", "Gigs / Friday"]
    w._on_source_rescan(s.id)                               # Re-import runs the rekordbox job again
    assert w._job_kind == "import"
    assert _wait(qapp, lambda: w._job_kind is None)
    assert len(store.list_playlists()) == 2


def test_settings_page_names_a_rekordbox_source_and_offers_its_import(qapp, tmp_path):
    from moum_deck.config import AppSettings
    from moum_deck.ui.settings_dialog import SettingsPage
    snap = src.LibrarySnapshot(local_total=2, sources=[
        src.LibrarySource(3, "rekordbox", str(tmp_path / "rekordbox.xml"), "2026-12-15T01:00:00+00:00", 2, True)],
        usb=[])
    page = SettingsPage(AppSettings(), None)
    page.library_provider = lambda: snap
    page.refresh_library()
    asked = []
    page.rekordbox_import_requested.connect(lambda: asked.append(1))
    page.rekordbox_button.click()
    assert asked == [1]
    from PySide6.QtWidgets import QAbstractButton
    texts = [b.text() for b in page.sections.widget(1).findChildren(QAbstractButton)]
    assert "rekordbox" in texts and "Re-import" in texts
    page.deleteLater()


def test_settings_lists_the_sources_on_its_first_visit(qapp, window, tmp_path, files):
    a, b = files
    w = window
    w._on_rekordbox_import(str(_xml(tmp_path, a, b)))
    assert _wait(qapp, lambda: w._job_kind is None)
    w._open_settings_section(1)                 # the first time the page is opened this session
    (sid,) = w.settings_page.library_rows
    assert {"rescan", "remove"} <= set(w.settings_page.library_rows[sid])


def test_an_import_into_an_empty_library_is_not_re_read_later(tmp_path, files, store):
    # a retag pass would replace rekordbox's titles / artists with the file's own tags
    from moum_deck.library.scanner import needs_retag
    a, b = files
    import_rekordbox_library(store, parse_rekordbox_xml(_xml(tmp_path, a, b)), read_tags=_no_tags)
    assert store.get_track_by_path(str(a.resolve())).artist == "Artist A"
    assert not needs_retag(store)
