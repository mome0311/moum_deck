import plistlib
from pathlib import Path

import pytest

from moum_deck.library.itunes_import import ITunesLibraryError, parse_itunes_library


@pytest.fixture
def library_xml(tmp_path):
    track_path = tmp_path / "song.wav"
    track_path.write_bytes(b"RIFF....WAVEfmt ")  # content irrelevant; only existence matters
    data = {
        "Tracks": {
            "1": {
                "Name": "Test Song", "Artist": "Test Artist", "Album": "Test Album",
                "Genre": "House", "Year": 2020, "Total Time": 180000, "BPM": 128,
                "Rating": 80, "Location": track_path.as_uri(),
            },
            "2": {  # missing file on disk -> must be skipped, not raise
                "Name": "Missing", "Location": (tmp_path / "gone.mp3").as_uri(),
            },
        }
    }
    xml_path = tmp_path / "Library.xml"
    with open(xml_path, "wb") as f:
        plistlib.dump(data, f)
    return xml_path


def test_parses_valid_entries_and_skips_missing_files(library_xml):
    tracks = parse_itunes_library(library_xml)
    assert len(tracks) == 1
    t = tracks[0]
    assert t.title == "Test Song"
    assert t.artist == "Test Artist"
    assert t.duration_sec == 180.0
    assert t.rating == 4  # iTunes 0-100 -> 0-5


def test_missing_library_file_raises():
    with pytest.raises(ITunesLibraryError):
        parse_itunes_library(Path("/nonexistent/Library.xml"))


def test_corrupt_library_file_raises(tmp_path):
    bad = tmp_path / "Library.xml"
    bad.write_text("this is not a plist")
    with pytest.raises(ITunesLibraryError):
        parse_itunes_library(bad)
