"""Traktor collection.nml import (gap list item 2): tracks, key / rating / grid / hot cues /
loop, playlists with their folders, what is kept when moum deck already has its own work,
and the window's import entry."""
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from moum_deck.library import sources as src
from moum_deck.library.analysis_pipeline import IMPORTED_GRID_VERSION, grid_is_edited
from moum_deck.library.db import LibraryStore
from moum_deck.library.jobs import TRAKTOR_PLAYLISTS_META, import_rekordbox_library
from moum_deck.library.models import BeatGridRecord, CuePointRecord
from moum_deck.library.traktor_import import (TraktorLibraryError, is_traktor_nml, location_candidates,
                                              parse_traktor_nml, primary_key, traktor_key_to_camelot)


def _wav(path: Path, seconds: float = 4.0, sr: int = 22050) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(seconds * sr)
    sig = np.zeros(n, np.float32)
    for k in range(0, n, int(sr * 0.5)):                 # a click every half second (120 BPM)
        sig[k:k + 200] = np.hanning(400)[200:].astype(np.float32) * 0.8
    sf.write(str(path), sig, sr)
    return path


VOLUME = "Macintosh HD"


def _loc(path: Path) -> tuple[str, str]:
    """Traktor's DIR ("/:Users/:me/:Music/:") and FILE for a file on the start-up disk."""
    parts = path.resolve().parent.as_posix().strip("/").split("/")
    return "/:" + "/:".join(parts) + "/:", path.name


def _key(path: Path) -> str:
    d, f = _loc(path)
    return primary_key(VOLUME, d, f)


def _location(path: Path) -> str:
    d, f = _loc(path)
    return f'<LOCATION DIR="{d}" FILE="{f}" VOLUME="{VOLUME}" VOLUMEID="abc"/>'


def _nml(tmp_path: Path, a: Path, b: Path, playlists: str | None = None) -> Path:
    gone = tmp_path / "elsewhere" / "gone.wav"
    if playlists is None:
        playlists = f"""
    <NODE TYPE="FOLDER" NAME="$ROOT"><SUBNODES COUNT="5">
      <NODE TYPE="FOLDER" NAME="Gigs"><SUBNODES COUNT="1">
        <NODE TYPE="PLAYLIST" NAME="Friday"><PLAYLIST ENTRIES="4" TYPE="LIST" UUID="1">
          <ENTRY><PRIMARYKEY TYPE="TRACK" KEY="{_key(b)}"/></ENTRY>
          <ENTRY><PRIMARYKEY TYPE="TRACK" KEY="{_key(a)}"/></ENTRY>
          <ENTRY><PRIMARYKEY TYPE="TRACK" KEY="{_key(b)}"/></ENTRY>
          <ENTRY><PRIMARYKEY TYPE="TRACK" KEY="{_key(gone)}"/></ENTRY>
        </PLAYLIST></NODE>
      </SUBNODES></NODE>
      <NODE TYPE="PLAYLIST" NAME="_LOOPS"><PLAYLIST ENTRIES="0" TYPE="LIST" UUID="2"></PLAYLIST></NODE>
      <NODE TYPE="PLAYLIST" NAME="_RECORDINGS"><PLAYLIST ENTRIES="0" TYPE="LIST" UUID="3"></PLAYLIST></NODE>
      <NODE TYPE="SMARTLIST" NAME="Techno 130+"><SMARTLIST UUID="4"><SEARCH_EXPRESSION VERSION="1"
            QUERY="$GENRE % &quot;Techno&quot;"/></SMARTLIST></NODE>
      <NODE TYPE="PLAYLIST" NAME="Warm up"><PLAYLIST ENTRIES="1" TYPE="LIST" UUID="5">
          <ENTRY><PRIMARYKEY TYPE="TRACK" KEY="{_key(a)}"/></ENTRY>
      </PLAYLIST></NODE>
    </SUBNODES></NODE>"""
    text = f"""<?xml version="1.0" encoding="UTF-8" standalone="no" ?>
<NML VERSION="19"><HEAD COMPANY="www.native-instruments.com" PROGRAM="Traktor"></HEAD>
<MUSICFOLDERS></MUSICFOLDERS>
<COLLECTION ENTRIES="4">
<ENTRY MODIFIED_DATE="2024/1/2" TITLE="Alpha &amp; Co" ARTIST="Artist A">
  {_location(a)}
  <ALBUM TRACK="3" TITLE="LP"></ALBUM>
  <MODIFICATION_INFO AUTHOR_TYPE="user"></MODIFICATION_INFO>
  <INFO BITRATE="352000" GENRE="House" LABEL="Label" COMMENT="nice" KEY="8A" PLAYTIME="4"
        PLAYTIME_FLOAT="4.000" RANKING="204" IMPORT_DATE="2023/5/6" RELEASE_DATE="2021/1/1"></INFO>
  <TEMPO BPM="120.000000" BPM_QUALITY="100.000000"></TEMPO>
  <LOUDNESS PEAK_DB="-0.5" PERCEIVED_DB="0" ANALYZED_DB="0"></LOUDNESS>
  <MUSICAL_KEY VALUE="21"></MUSICAL_KEY>
  <CUE_V2 NAME="AutoGrid" DISPL_ORDER="0" TYPE="4" START="620.0" LEN="0" REPEATS="-1" HOTCUE="0"></CUE_V2>
  <CUE_V2 NAME="Drop" DISPL_ORDER="0" TYPE="0" START="1120.0" LEN="0" REPEATS="-1" HOTCUE="1"></CUE_V2>
  <CUE_V2 NAME="n.n." DISPL_ORDER="0" TYPE="0" START="2000.0" LEN="0" REPEATS="-1" HOTCUE="-1"></CUE_V2>
  <CUE_V2 NAME="n.n." DISPL_ORDER="0" TYPE="3" START="100.0" LEN="0" REPEATS="-1" HOTCUE="-1"></CUE_V2>
  <CUE_V2 NAME="Roll" DISPL_ORDER="0" TYPE="5" START="2620.0" LEN="500.0" REPEATS="-1" HOTCUE="3"></CUE_V2>
  <CUE_V2 NAME="Saved" DISPL_ORDER="0" TYPE="5" START="1000.0" LEN="2000.0" REPEATS="-1" HOTCUE="-1"></CUE_V2>
</ENTRY>
<ENTRY TITLE="Beta" ARTIST="Artist B">
  {_location(b)}
  <INFO PLAYTIME="4" KEY="1d"></INFO>
  <TEMPO BPM="128.000000"></TEMPO>
  <CUE_V2 NAME="AutoGrid" TYPE="4" START="50.0" LEN="0" HOTCUE="-1"></CUE_V2>
  <CUE_V2 NAME="Beat" TYPE="4" START="1783.0" LEN="0" HOTCUE="-1"></CUE_V2>
</ENTRY>
<ENTRY TITLE="Gone">{_location(gone)}<INFO PLAYTIME="200"></INFO></ENTRY>
<ENTRY TITLE="Video">{_location(tmp_path / "music" / "clip.mov")}</ENTRY>
</COLLECTION>
<SETS ENTRIES="0"></SETS>
<PLAYLISTS>{playlists}
</PLAYLISTS>
<INDEXING></INDEXING>
</NML>
"""
    path = tmp_path / "collection.nml"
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


def _no_tags(path):
    from moum_deck.library.models import Track
    return Track(id=None, rel_path="", title=path.stem, file_format=path.suffix.lstrip("."), has_artwork=True)


def _import(store, lib, nml, **kw):
    return import_rekordbox_library(store, lib, xml_path=str(nml), read_tags=_no_tags,
                                    playlists_meta=TRAKTOR_PLAYLISTS_META, **kw)


# ---- reading the file ------------------------------------------------------------------------
@pytest.mark.parametrize("value, text, code", [
    ("21", None, "8A"), ("0", None, "8B"), ("9", None, "11B"), ("18", None, "11A"), ("23", None, "10A"),
    ("11", None, "1B"), ("12", None, "5A"), (None, "8A", "8A"), (None, "Am", "8A"), (None, "1d", "8B"),
    (None, "1m", "8A"), (None, "6d", "1B"), (None, "12m", "7A"), (None, "13m", ""), ("24", None, ""),
    (None, None, ""), ("x", "F#m", "11A"),
])
def test_traktor_keys_become_our_camelot_code(value, text, code):
    assert traktor_key_to_camelot(value, text) == code


def test_locations_on_windows_and_macos():
    assert str(location_candidates("C:", "/:Users/:me/:Music/:", "a.mp3")[0]) == "C:\\Users\\me\\Music\\a.mp3"
    mac = [p.as_posix() for p in location_candidates("Macintosh HD", "/:Users/:me/:", "a.mp3")]
    assert mac == ["/Users/me/a.mp3", "/Volumes/Macintosh HD/Users/me/a.mp3"]   # start-up disk, then a drive
    assert primary_key("Macintosh HD", "/:Users/:me/:", "a.mp3") == "Macintosh HD/:Users/:me/:a.mp3"


def test_parse_reads_tracks_grid_cues_and_playlists(tmp_path, files):
    a, b = files
    lib = parse_traktor_nml(_nml(tmp_path, a, b))
    assert [t.title for t in lib.tracks] == ["Alpha & Co", "Beta"]
    assert len(lib.missing_files) == 1 and lib.missing_files[0].endswith("gone.wav")
    assert lib.unsupported == 1 and lib.smart_playlists == 1
    alpha, beta = lib.tracks
    assert alpha.path == a.resolve()
    assert (alpha.artist, alpha.album, alpha.genre, alpha.comment) == ("Artist A", "LP", "House", "nice")
    assert (alpha.year, alpha.track_number, alpha.bitrate, alpha.rating) == (2021, 3, 352, 4)
    assert alpha.musical_key == "8A" and alpha.bpm == 120.0
    assert alpha.date_added == "2023-05-06T00:00:00+00:00"
    assert alpha.grid_bpm == 120.0 and alpha.grid_first_beat_sec == pytest.approx(0.62)
    # the grid marker on pad 1 is no hot cue; the loop on pad 4 is (at its start)
    assert [(c.index, round(c.position_sec, 3), c.name) for c in alpha.hot_cues] == [(2, 1.12, "Drop"), (4, 2.62, "Roll")]
    assert all(c.color is None for c in alpha.hot_cues)          # pad colours are used
    assert alpha.loop == (1.0, 3.0)                              # the saved loop wins over the hot loop
    assert alpha.memory_cues == 1                                # a plain cue; the load marker is not counted
    assert not alpha.tempo_changes
    assert beta.musical_key == "8B"                              # Open Key "1d"
    assert beta.tempo_changes                                    # a second marker off the first grid
    assert beta.grid_first_beat_sec == pytest.approx(0.05)
    assert [p.name for p in lib.playlists] == ["Gigs / Friday", "Warm up"]   # no _LOOPS, _RECORDINGS, smart list
    assert lib.playlists[0].track_keys[:2] == [_key(b), _key(a)]


def test_a_grid_marker_on_the_same_grid_is_no_tempo_change(tmp_path):
    from moum_deck.library.traktor_import import _grid
    bpm, first, changes = _grid(120.0, [0.25, 0.25 + 16 * 0.5 + 0.004])
    assert (bpm, first, changes) == (120.0, 0.25, False)
    assert _grid(120.0, [])[1] is None
    assert _grid(None, [1.0]) == (None, None, False)


def test_not_a_traktor_file_is_refused(tmp_path):
    other = tmp_path / "other.xml"
    other.write_text('<?xml version="1.0"?><plist><dict/></plist>', encoding="utf-8")
    with pytest.raises(TraktorLibraryError):
        parse_traktor_nml(other)
    assert not is_traktor_nml(other)
    broken = tmp_path / "broken.nml"
    broken.write_text("<NML><COLLECTION><ENTRY", encoding="utf-8")
    with pytest.raises(TraktorLibraryError):
        parse_traktor_nml(broken)
    with pytest.raises(TraktorLibraryError):
        parse_traktor_nml(tmp_path / "missing.nml")
    empty = tmp_path / "empty.nml"
    empty.write_text('<NML VERSION="19"><HEAD/></NML>', encoding="utf-8")
    with pytest.raises(TraktorLibraryError):
        parse_traktor_nml(empty)


# ---- writing it into the library -------------------------------------------------------------
def test_import_writes_tracks_grid_cues_loop_and_playlists(tmp_path, files, store):
    a, b = files
    nml = _nml(tmp_path, a, b)
    result = _import(store, parse_traktor_nml(nml), nml)
    assert (result.imported, result.grids, result.cues, result.playlists) == (2, 2, 1, 2)
    assert result.app == "traktor" and result.smart_playlists == 1 and result.missing == 1
    alpha = store.get_track_by_path(str(a.resolve()))
    assert alpha.rating == 4 and alpha.musical_key == "8A"
    grid = store.get_beatgrid(alpha.id)
    assert grid.analysis_version == IMPORTED_GRID_VERSION and grid_is_edited(grid)
    assert grid.first_beat_sec == pytest.approx(0.62)
    assert [c.index for c in store.get_cue_points(alpha.id)] == [2, 4]
    assert [(lp.start_sec, lp.end_sec) for lp in store.get_loops(alpha.id)] == [(1.0, 3.0)]
    friday = next(p for p in store.list_playlists() if p.name == "Gigs / Friday")
    beta = store.get_track_by_path(str(b.resolve()))
    assert list(store.get_playlist(friday.id).track_ids) == [beta.id, alpha.id]


def test_reimport_refills_its_playlists_and_keeps_moum_decks_own_work(tmp_path, files, store):
    a, b = files
    nml = _nml(tmp_path, a, b)
    _import(store, parse_traktor_nml(nml), nml)
    alpha = store.get_track_by_path(str(a.resolve()))
    store.set_beatgrid(alpha.id, BeatGridRecord(bpm=121.0, first_beat_sec=0.1, analysis_version=6,
                                                analysed_bpm=120.0, analysed_first_beat_sec=0.62))
    store.set_cue_points(alpha.id, [CuePointRecord(index=1, position_sec=0.5, color="#ffffff", name="mine")])
    again = _import(store, parse_traktor_nml(nml), nml)
    assert again.grids_kept == 1 and again.cues_kept == 1
    assert store.get_beatgrid(alpha.id).bpm == 121.0
    assert [c.name for c in store.get_cue_points(alpha.id)] == ["mine"]
    assert sorted(p.name for p in store.list_playlists()) == ["Gigs / Friday", "Warm up"]   # not doubled


def test_rekordbox_and_traktor_playlists_of_the_same_name_are_kept_apart(tmp_path, files, store):
    from moum_deck.library.rekordbox_import import RbLibrary, RbPlaylist
    a, b = files
    nml = _nml(tmp_path, a, b)
    lib = parse_traktor_nml(nml)
    _import(store, lib, nml)
    rb = RbLibrary(tracks=lib.tracks, playlists=[RbPlaylist(name="Warm up", track_keys=[lib.tracks[1].track_id])])
    import_rekordbox_library(store, rb, xml_path=str(nml), read_tags=_no_tags)    # rekordbox's own list
    assert [p.name for p in store.list_playlists()].count("Warm up") == 2


# ---- the window ---------------------------------------------------------------------------------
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


def test_window_imports_traktor_from_either_import_entry_and_reimports(qapp, window, tmp_path, files):
    a, b = files
    nml = _nml(tmp_path, a, b)
    w = window
    w._on_itunes_import(str(nml))              # picked in the iTunes dialog: recognised as Traktor
    assert w._job_kind == "import"
    assert _wait(qapp, lambda: w._job_kind is None)
    store = w.library.stores["local"][0]
    (s,) = src.list_sources(store)
    assert s.kind == src.KIND_TRAKTOR and s.track_count == 2
    assert "Traktor import finished: 2 tracks" in w.statusBar().currentMessage()
    assert sorted(p.name for p in store.list_playlists()) == ["Gigs / Friday", "Warm up"]
    w._on_source_rescan(s.id)                  # Re-import runs the Traktor job again
    assert w._job_kind == "import"
    assert _wait(qapp, lambda: w._job_kind is None)
    assert len(store.list_playlists()) == 2


def test_settings_page_names_a_traktor_source_and_offers_its_import(qapp, tmp_path):
    from moum_deck.config import AppSettings
    from moum_deck.ui.settings_dialog import SettingsPage
    snap = src.LibrarySnapshot(local_total=2, sources=[
        src.LibrarySource(4, "traktor", str(tmp_path / "collection.nml"), "2026-12-15T01:00:00+00:00", 2, True)],
        usb=[])
    page = SettingsPage(AppSettings(), None)
    page.library_provider = lambda: snap
    page.refresh_library()
    asked = []
    page.traktor_import_requested.connect(lambda: asked.append(1))
    page.traktor_button.click()
    assert asked == [1]
    from PySide6.QtWidgets import QAbstractButton
    texts = [b.text() for b in page.sections.widget(1).findChildren(QAbstractButton)]
    assert "Traktor" in texts and "Re-import" in texts
    page.deleteLater()


def test_a_traktor_import_into_an_empty_library_is_not_re_read_later(tmp_path, files, store):
    from moum_deck.library.scanner import needs_retag
    a, b = files
    nml = _nml(tmp_path, a, b)
    _import(store, parse_traktor_nml(nml), nml)
    assert store.get_track_by_path(str(a.resolve())).artist == "Artist A"
    assert not needs_retag(store)
