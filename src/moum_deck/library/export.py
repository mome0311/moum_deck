"""Library export (File menu > Export library...). Plain CSV so it opens in any
spreadsheet app; not a DJ-software interchange format, just a human-readable dump."""
from __future__ import annotations

import csv
from pathlib import Path

from .models import Track

CSV_COLUMNS = ["title", "artist", "album", "genre", "bpm", "musical_key", "rating", "duration_sec", "file_format"]


def export_tracks_csv(tracks: list[Track], path: Path):
    path = Path(path)
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(CSV_COLUMNS)
        for t in tracks:
            writer.writerow([getattr(t, col) for col in CSV_COLUMNS])
