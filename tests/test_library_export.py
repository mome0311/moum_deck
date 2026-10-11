import csv

from moum_deck.library.export import export_tracks_csv
from moum_deck.library.models import Track


def test_export_writes_header_and_rows(tmp_path):
    tracks = [
        Track(id=1, rel_path="a.mp3", title="Song A", artist="Artist A", bpm=128.0, musical_key="8A", rating=4),
        Track(id=2, rel_path="b.mp3", title="Song B", artist="Artist B", bpm=124.0, musical_key="5A", rating=3),
    ]
    out = tmp_path / "library.csv"
    export_tracks_csv(tracks, out)

    with open(out, newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))

    assert rows[0][0] == "title"
    assert rows[1][0] == "Song A"
    assert rows[1][4] == "128.0"
    assert rows[2][0] == "Song B"


def test_export_handles_empty_list(tmp_path):
    out = tmp_path / "empty.csv"
    export_tracks_csv([], out)
    with open(out, encoding="utf-8") as f:
        content = f.read()
    assert "title" in content
