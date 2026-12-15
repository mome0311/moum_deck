"""Library data model shared by db.py, scanner.py, and the UI (F-07, F-14, F-15)."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Track:
    id: int | None
    rel_path: str            # relative to the owning LibraryStore's root
    title: str = ""
    artist: str = ""
    album: str = ""
    genre: str = ""
    year: int | None = None
    duration_sec: float = 0.0
    bpm: float | None = None
    musical_key: str = ""
    rating: int = 0           # 0-5
    comment: str = ""
    added_at: str = ""
    # when the file itself was added: iTunes' "Date Added" for imported tracks, otherwise the
    # file's creation time on disk (when it was downloaded / copied here). ISO, UTC. Shown in
    # the library's ADDED column (falls back to added_at = when moum deck first saw it).
    file_added_at: str = ""
    file_format: str = ""
    bitrate: int | None = None
    has_artwork: bool = False
    track_number: int | None = None   # from the tag (e.g. TRCK "3/12" -> 3)
    disc_number: int | None = None
    # release tags (R3, also written by moum player): ID3 TPE2 / MP4 aART / Vorbis ALBUMARTIST,
    # TPUB / LABEL / ORGANIZATION, TXXX:CATALOGNUMBER / CATALOGNUMBER. Kept last: all_tracks()
    # builds Track positionally.
    album_artist: str = ""
    label: str = ""
    catalog_no: str = ""


@dataclass
class CuePointRecord:
    index: int
    position_sec: float
    color: str
    name: str


@dataclass
class LoopRecord:
    start_sec: float
    end_sec: float
    name: str = ""


@dataclass
class BeatGridRecord:
    bpm: float
    first_beat_sec: float
    analysis_version: int = 1   # which detect_bpm_and_grid produced it (see ANALYSIS_VERSION)
    # the grid as analysed, while bpm / first_beat_sec hold a hand-edited one (None = not edited)
    analysed_bpm: float | None = None
    analysed_first_beat_sec: float | None = None


@dataclass
class PlaylistInfo:
    id: int | None
    name: str
    created_at: str = ""
    track_ids: list[int] = field(default_factory=list)
    origin: str = "deck"     # 'player' = moum player's playlist (it rewrites it; read-only here)


@dataclass
class PlayHistoryEntry:
    track_id: int
    played_at: str
