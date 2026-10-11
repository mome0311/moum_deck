import pytest

from moum_deck.library.db import LibraryStore
from moum_deck.library.models import BeatGridRecord, CuePointRecord, LoopRecord, Track


@pytest.fixture
def store(tmp_path):
    s = LibraryStore(tmp_path / "library.db")
    yield s
    s.close()


def _track(rel_path="a.mp3", title="A") -> Track:
    return Track(id=None, rel_path=rel_path, title=title, artist="Artist", added_at="")


def test_upsert_and_search(store):
    tid = store.upsert_track(_track())
    results = store.search()
    assert len(results) == 1
    assert results[0].id == tid
    assert results[0].title == "A"


def test_upsert_is_idempotent_on_rel_path(store):
    store.upsert_track(_track(title="A"))
    store.upsert_track(_track(title="A renamed"))
    results = store.search()
    assert len(results) == 1
    assert results[0].title == "A renamed"


def test_search_filters_by_query(store):
    store.upsert_track(_track(rel_path="1.mp3", title="House Anthem"))
    store.upsert_track(_track(rel_path="2.mp3", title="Techno Banger"))
    results = store.search(query="house")
    assert len(results) == 1
    assert results[0].title == "House Anthem"


def test_cue_points_round_trip(store):
    tid = store.upsert_track(_track())
    store.set_cue_points(tid, [CuePointRecord(index=1, position_sec=1.5, color="#ff0000", name="drop")])
    cues = store.get_cue_points(tid)
    assert len(cues) == 1
    assert cues[0].position_sec == 1.5
    assert cues[0].name == "drop"


def test_deleting_track_cascades_to_cues(store):
    tid = store.upsert_track(_track())
    store.set_cue_points(tid, [CuePointRecord(index=1, position_sec=1.0, color="#fff", name="")])
    store.delete_track(tid)
    assert store.get_cue_points(tid) == []


def test_beatgrid_round_trip(store):
    tid = store.upsert_track(_track())
    store.set_beatgrid(tid, BeatGridRecord(bpm=128.0, first_beat_sec=0.05))
    grid = store.get_beatgrid(tid)
    assert grid.bpm == 128.0


def test_loops_round_trip(store):
    tid = store.upsert_track(_track())
    store.set_loops(tid, [LoopRecord(start_sec=1.0, end_sec=3.0, name="build")])
    loops = store.get_loops(tid)
    assert loops[0].end_sec == 3.0


def test_playlist_crud(store):
    tid1 = store.upsert_track(_track(rel_path="1.mp3"))
    tid2 = store.upsert_track(_track(rel_path="2.mp3"))
    pid = store.create_playlist("My Set")
    store.set_playlist_tracks(pid, [tid1, tid2])
    playlists = store.list_playlists()
    assert len(playlists) == 1
    assert playlists[0].track_ids == [tid1, tid2]
    store.rename_playlist(pid, "Renamed")
    assert store.list_playlists()[0].name == "Renamed"
    store.delete_playlist(pid)
    assert store.list_playlists() == []


def test_play_history(store):
    tid = store.upsert_track(_track())
    store.record_play(tid)
    history = store.get_history()
    assert history[0][0] == tid


def test_persistence_across_reopen(tmp_path):
    db_path = tmp_path / "lib.db"
    s1 = LibraryStore(db_path)
    tid = s1.upsert_track(_track())
    s1.set_cue_points(tid, [CuePointRecord(index=1, position_sec=2.0, color="#abc", name="x")])
    s1.close()

    s2 = LibraryStore(db_path)
    cues = s2.get_cue_points(tid)
    assert cues[0].position_sec == 2.0
    s2.close()


def test_old_beatgrids_are_flagged_for_reanalysis(tmp_path):
    from moum_deck.library.analysis_pipeline import ANALYSIS_VERSION, needs_analysis
    from moum_deck.library.db import LibraryStore
    from moum_deck.library.models import BeatGridRecord, Track

    store = LibraryStore(tmp_path / "lib.db")
    tid = store.upsert_track(Track(id=None, rel_path="a.wav", title="a"))
    store.set_beatgrid(tid, BeatGridRecord(bpm=71.78, first_beat_sec=0.0))   # version 1 (old)
    assert needs_analysis(store.get_beatgrid(tid))
    store.set_beatgrid(tid, BeatGridRecord(bpm=143.6, first_beat_sec=0.0, analysis_version=ANALYSIS_VERSION))
    assert not needs_analysis(store.get_beatgrid(tid))
    assert needs_analysis(None)
