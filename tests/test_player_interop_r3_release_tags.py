"""R3 (moum player interop): tracks.album_artist / label / catalog_no - read from MP3 (ID3),
M4A (MP4 atoms) and FLAC (Vorbis comments), stored by scans and re-reads, added to old
databases at the end of `tracks`, and TAG_SCHEMA_VERSION 4 re-reads every store once."""
import sqlite3
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from moum_deck.library import db as dbmod
from moum_deck.library.db import LibraryStore
from moum_deck.library.models import Track
from moum_deck.library.scanner import needs_retag, retag_store, scan_folder
from moum_deck.library.sorting import sort_order
from moum_deck.library.tags import TAG_SCHEMA_VERSION, _from_mp4, read_tags


def _audio(path: Path, fmt: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    sr = 22050
    sig = (0.1 * np.sin(2 * np.pi * 440 * np.arange(sr // 2) / sr)).astype(np.float32)
    sf.write(str(path), np.column_stack([sig, sig]), sr, format=fmt)
    return path


def _mp3(path: Path) -> Path:
    from mutagen import id3
    from mutagen.mp3 import MP3
    _audio(path, "MP3")
    f = MP3(str(path))
    f.add_tags()
    for frame in (id3.TIT2(encoding=3, text="Song"), id3.TPE1(encoding=3, text="Track Artist"),
                  id3.TALB(encoding=3, text="Comp"), id3.TPE2(encoding=3, text="Various Artists"),
                  id3.TPUB(encoding=3, text="Warp"), id3.TXXX(encoding=3, desc="CATALOGNUMBER", text="WARP123")):
        f.tags.add(frame)
    f.save()
    return path


def _flac(path: Path, **tags) -> Path:
    from mutagen.flac import FLAC
    _audio(path, "FLAC")
    f = FLAC(str(path))
    for k, v in tags.items():
        f[k] = v
    f.save()
    return path


def test_mp3_id3(tmp_path):
    t = read_tags(_mp3(tmp_path / "a.mp3"))
    assert (t.artist, t.album_artist, t.label, t.catalog_no) == ("Track Artist", "Various Artists", "Warp", "WARP123")


def test_mp3_album_artist_still_stands_in_for_a_missing_artist(tmp_path):
    from mutagen.mp3 import MP3
    p = _mp3(tmp_path / "a.mp3")
    f = MP3(str(p))
    f.tags.delall("TPE1")
    f.save()
    t = read_tags(p)
    assert t.artist == "Various Artists" and t.album_artist == "Various Artists"


def test_m4a_atoms():
    from mutagen.mp4 import MP4FreeForm, MP4Tags
    tags = MP4Tags()
    tags["\xa9nam"], tags["\xa9ART"], tags["aART"] = ["Song"], ["Track Artist"], ["Various Artists"]
    tags["----:com.apple.iTunes:LABEL"] = [MP4FreeForm(b"Warp")]
    tags["----:com.apple.iTunes:CATALOGNUMBER"] = [MP4FreeForm(b"WARP123")]
    t = _from_mp4(tags)
    assert (t.artist, t.album_artist, t.label, t.catalog_no) == ("Track Artist", "Various Artists", "Warp", "WARP123")


def test_flac_vorbis(tmp_path):
    t = read_tags(_flac(tmp_path / "a.flac", title="Song", artist="Track Artist", albumartist="Various Artists",
                        label="Warp", catalognumber="WARP123"))
    assert (t.artist, t.album_artist, t.label, t.catalog_no) == ("Track Artist", "Various Artists", "Warp", "WARP123")


def test_flac_organization_is_the_label_fallback(tmp_path):
    t = read_tags(_flac(tmp_path / "a.flac", title="Song", organization="Ninja Tune"))
    assert t.label == "Ninja Tune" and t.album_artist == "" and t.catalog_no == ""


def test_untagged_file_has_empty_release_fields(tmp_path):
    t = read_tags(_audio(tmp_path / "plain.wav", "WAV"))
    assert (t.album_artist, t.label, t.catalog_no) == ("", "", "")


# ---- database ---------------------------------------------------------------------------------
def test_scan_stores_them_and_the_list_shows_them(tmp_path):
    music = tmp_path / "Music"
    _mp3(music / "a.mp3")
    _flac(music / "b.flac", title="B", albumartist="AA", label="L", catalognumber="C-1")
    s = LibraryStore(tmp_path / "lib.db")
    scan_folder(s, music, None)
    by_title = {t.title: t for t in s.all_tracks()}
    assert (by_title["Song"].album_artist, by_title["Song"].label, by_title["Song"].catalog_no) == \
        ("Various Artists", "Warp", "WARP123")
    assert (by_title["B"].album_artist, by_title["B"].label, by_title["B"].catalog_no) == ("AA", "L", "C-1")
    assert s.get_track(by_title["B"].id).catalog_no == "C-1"           # the SELECT * path too
    s.close()


def test_tag_schema_4_rereads_an_old_store_once(tmp_path):
    assert TAG_SCHEMA_VERSION == 4
    music = tmp_path / "Music"
    p = _flac(music / "b.flac", title="B", albumartist="AA", label="L", catalognumber="C-1")
    db = tmp_path / "lib.db"
    s = LibraryStore(db)
    scan_folder(s, music, None)
    tid = s.all_tracks()[0].id
    s.update_track_fields(tid, album_artist="", label="", catalog_no="", rating=5, bpm=126.0)
    s.set_meta("tag_schema", "3")                                       # scanned by the previous deck
    assert needs_retag(s)
    result = retag_store(s, None)
    assert result.updated == 1 and not needs_retag(s)
    t = s.get_track(tid)
    assert (t.album_artist, t.label, t.catalog_no, t.rating, t.bpm) == ("AA", "L", "C-1", 5, 126.0)
    assert p.exists()
    s.close()


def test_an_older_deck_inserting_rows_does_not_break(tmp_path):
    db = tmp_path / "lib.db"
    LibraryStore(db).close()
    c = sqlite3.connect(db)
    c.execute("INSERT INTO tracks (rel_path, title, artist, album, genre, year, duration_sec, bpm, musical_key, "
              "rating, comment, added_at, file_format, bitrate, has_artwork, track_number, disc_number, "
              "file_added_at) VALUES ('C:/Music/old.mp3','Old','','','',NULL,0,NULL,'',0,'',"
              "'2026-01-01T00:00:00+00:00','',NULL,0,NULL,NULL,NULL)")
    c.commit()
    assert c.execute("SELECT album_artist, label, catalog_no FROM tracks").fetchone() == ("", "", "")
    c.close()
    s = LibraryStore(db)
    (t,) = s.all_tracks()
    assert t.title == "Old" and (t.album_artist, t.label, t.catalog_no) == ("", "", "")
    s.close()


def test_null_written_by_another_app_reads_as_empty(tmp_path):
    db = tmp_path / "lib.db"
    s = LibraryStore(db)
    tid = s.upsert_track(Track(id=None, rel_path="/m/a.flac", title="a", album_artist="X"))
    c = sqlite3.connect(db)
    c.execute("UPDATE tracks SET album_artist = NULL, label = NULL WHERE id = ?", (tid,))
    c.commit()
    c.close()
    s.invalidate_track_cache()
    (t,) = s.all_tracks()
    assert (t.album_artist, t.label) == ("", "")
    assert s.get_track(tid).album_artist == ""
    s.close()


def test_columns_are_appended_after_file_added_at(tmp_path):
    db = tmp_path / "lib.db"
    LibraryStore(db).close()
    c = sqlite3.connect(db)
    cols = [r[1] for r in c.execute("PRAGMA table_info(tracks)")]
    c.close()
    assert cols[-4:] == ["file_added_at", *dbmod.RELEASE_COLUMNS]


# ---- album order -------------------------------------------------------------------------------
def test_same_album_title_by_two_album_artists_stays_apart():
    def t(i, album, aa, num, artist="x"):
        return Track(id=i, rel_path=f"/m/{i}", title=f"t{i}", artist=artist, album=album,
                     album_artist=aa, track_number=num)
    tracks = [t(1, "Greatest Hits", "Band B", 1), t(2, "Greatest Hits", "Band A", 1),
              t(3, "Greatest Hits", "Band B", 2), t(4, "Greatest Hits", "Band A", 2)]
    order = [tracks[i].id for i in sort_order(tracks)]
    assert order == [2, 4, 1, 3]


def test_a_compilation_is_not_split_by_track_artist():
    tracks = [Track(id=i, rel_path=f"/m/{i}", title=f"t{i}", artist=a, album="Comp", album_artist="Various Artists",
                    track_number=n) for i, a, n in ((1, "Zed", 1), (2, "Abe", 2), (3, "Mia", 3))]
    order = [tracks[i].id for i in sort_order(tracks)]
    assert order == [1, 2, 3]
