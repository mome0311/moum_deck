"""Read-only import from a rekordbox "rekordbox.xml" export (gap list item 1).

rekordbox writes this file with "File > Export Collection in xml format" (or, in recent
versions, it keeps one up to date when "Preferences > Advanced > rekordbox xml" is set).
Like the iTunes import, we only ever read the file; the source library is never modified.

What is taken over:
- the track's tags (title, artist, album, genre, year, comment, ...), its BPM, its key
  (rekordbox writes "Am" / "F#" names or Camelot codes, depending on its own setting:
  both become our Camelot code) and its rating (0-255 in steps of 51 -> 0-5 stars);
- the beat grid: the first <TEMPO> (bpm and the position of a downbeat). A track whose
  tempo changes (several <TEMPO> with different bpm) keeps its first tempo only - moum deck
  has a single bpm per track for now (gap list item 14);
- hot cues A-H (POSITION_MARK Num 0-7, with their colour and name) and the first saved
  loop. Memory cues (Num -1) have no counterpart in moum deck yet: they are counted only;
- playlists, folder names joined into the playlist name ("Folder / Playlist") until
  moum deck has playlist folders (gap list item 4).
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from ..audio.analysis import _CAMELOT
from ..audio.decode import SUPPORTED_EXTENSIONS
from .itunes_import import _file_url_to_path

PLAYLIST_SEPARATOR = " / "
MAX_HOT_CUES = 8


class RekordboxLibraryError(Exception):
    pass


@dataclass
class RbCue:
    index: int              # pad number 1-8 (rekordbox hot cue A = 1)
    position_sec: float
    color: str | None       # "#rrggbb", None = rekordbox gave none (the pad's own colour is used)
    name: str = ""


@dataclass
class RbTrack:
    track_id: str           # rekordbox TrackID (playlists refer to tracks by it)
    location: str           # the Location URL as written (playlists with KeyType 1 use it)
    path: Path
    title: str
    artist: str = ""
    album: str = ""
    genre: str = ""
    comment: str = ""
    year: int | None = None
    duration_sec: float = 0.0
    bpm: float | None = None
    musical_key: str = ""   # Camelot code ("8A"), "" = unknown
    rating: int = 0         # 0-5
    bitrate: int | None = None
    track_number: int | None = None
    disc_number: int | None = None
    date_added: str = ""    # ISO date-time, UTC
    grid_bpm: float | None = None
    grid_first_beat_sec: float | None = None   # a downbeat, folded into the first bar
    hot_cues: list[RbCue] = field(default_factory=list)
    loop: tuple[float, float] | None = None
    memory_cues: int = 0
    tempo_changes: bool = False


@dataclass
class RbPlaylist:
    name: str               # folder names joined with PLAYLIST_SEPARATOR
    track_keys: list[str]
    key_is_location: bool = False


@dataclass
class RbLibrary:
    tracks: list[RbTrack] = field(default_factory=list)
    playlists: list[RbPlaylist] = field(default_factory=list)
    missing_files: list[str] = field(default_factory=list)   # Location paths not found here
    unsupported: int = 0          # entries we cannot play (video, streaming, other formats)
    smart_playlists: int = 0      # Traktor smart lists (left out: their rules are Traktor's)


# ---- small value parsers ------------------------------------------------------------------
def _float(text) -> float | None:
    try:
        v = float(text)
    except (TypeError, ValueError):
        return None
    return v if v == v and abs(v) != float("inf") else None


def _int(text) -> int | None:
    v = _float(text)
    return int(v) if v is not None else None


_NOTE = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_CAMELOT_RE = re.compile(r"^0?(\d{1,2})\s*([ABab])$")
_NAME_RE = re.compile(r"^([A-Ga-g])\s*([#b♯♭]?)\s*(m|min|minor|maj|major|M)?$")


def key_to_camelot(text: str | None) -> str:
    """rekordbox's Tonality ("Am", "F#", "Ebm", "8A", "08A", "C major" ...) -> "8A" style
    code; "" when it cannot be read."""
    if not text:
        return ""
    t = text.strip()
    m = _CAMELOT_RE.match(t)
    if m:
        n = int(m.group(1))
        return f"{n}{m.group(2).upper()}" if 1 <= n <= 12 else ""
    m = _NAME_RE.match(t.replace(" ", "")) or _NAME_RE.match(t)
    if not m:
        return ""
    pc = _NOTE[m.group(1).upper()]
    acc = m.group(2)
    if acc in ("#", "♯"):
        pc += 1
    elif acc in ("b", "♭"):
        pc -= 1
    mode = m.group(3) or ""
    is_major = not (mode in ("m", "min", "minor"))
    return _CAMELOT[(pc % 12, is_major)]


def _rating(text) -> int:
    v = _int(text)
    if not v or v <= 0:
        return 0
    return min(5, max(0, round(v / 51)))          # 51, 102, 153, 204, 255 -> 1-5


def _date(text) -> str:
    """"2020-01-31" -> "2020-01-31T00:00:00+00:00"; "" when unreadable."""
    if not text or not re.match(r"^\d{4}-\d{2}-\d{2}$", text.strip()):
        return ""
    return text.strip() + "T00:00:00+00:00"


def _color(mark) -> str | None:
    r, g, b = (_int(mark.get(k)) for k in ("Red", "Green", "Blue"))
    if r is None or g is None or b is None:
        return None
    return "#{:02x}{:02x}{:02x}".format(*(min(255, max(0, v)) for v in (r, g, b)))


def _grid(tempos) -> tuple[float | None, float | None, bool]:
    """(bpm, first downbeat folded into the first bar, tempo changes?) from the <TEMPO> list."""
    first = None
    changes = False
    for t in tempos:
        bpm = _float(t.get("Bpm"))
        start = _float(t.get("Inizio"))
        if bpm is None or start is None or not 20 <= bpm <= 999:
            continue
        if first is None:
            first = (bpm, start, _int(t.get("Battito")) or 1)
        elif abs(bpm - first[0]) > 0.01:
            changes = True
    if first is None:
        return None, None, False
    bpm, start, beat = first
    period = 60.0 / bpm
    downbeat = start - ((beat - 1) % 4) * period     # Battito = which beat of the bar this is
    return round(bpm, 3), round(downbeat % (4 * period), 4), changes


def _track(el) -> tuple[RbTrack | None, str]:
    """One COLLECTION/TRACK -> (RbTrack or None, why not: "", "unsupported", "missing")."""
    location = el.get("Location") or ""
    path = _file_url_to_path(location)
    if path is None or path.suffix.lower() not in SUPPORTED_EXTENSIONS:
        return None, "unsupported"
    try:
        if not path.is_file():
            return None, "missing"
    except OSError:
        return None, "missing"
    marks = el.findall("POSITION_MARK")
    hot: dict[int, RbCue] = {}
    loop = None
    memory = 0
    for mark in marks:
        start = _float(mark.get("Start"))
        if start is None or start < 0:
            continue
        num = _int(mark.get("Num"))
        kind = _int(mark.get("Type")) or 0
        end = _float(mark.get("End"))
        if kind == 4 and end is not None and end > start and loop is None and num is not None and num < 0:
            loop = (start, end)                       # a saved (memory) loop
        if num is None or num < 0:
            if kind != 4:
                memory += 1
            continue
        if num < MAX_HOT_CUES and num + 1 not in hot:
            hot[num + 1] = RbCue(index=num + 1, position_sec=start, color=_color(mark), name=mark.get("Name") or "")
    if loop is None:   # no saved loop: a hot loop is still a loop worth keeping
        for mark in marks:
            start, end = _float(mark.get("Start")), _float(mark.get("End"))
            if (_int(mark.get("Type")) or 0) == 4 and start is not None and end is not None and end > start >= 0:
                loop = (start, end)
                break
    grid_bpm, first_beat, changes = _grid(el.findall("TEMPO"))
    avg = _float(el.get("AverageBpm"))
    year = _int(el.get("Year"))
    total = _float(el.get("TotalTime"))
    bitrate = _int(el.get("BitRate"))
    tn, dn = _int(el.get("TrackNumber")), _int(el.get("DiscNumber"))
    return RbTrack(
        track_id=el.get("TrackID") or "",
        location=location,
        path=path,
        title=(el.get("Name") or "").strip() or path.stem,
        artist=el.get("Artist") or "",
        album=el.get("Album") or "",
        genre=el.get("Genre") or "",
        comment=el.get("Comments") or "",
        year=year if year is not None and 1000 <= year <= 9999 else None,
        duration_sec=max(0.0, total) if total else 0.0,
        bpm=(round(avg, 2) if avg is not None and 20 <= avg <= 999 else grid_bpm),
        musical_key=key_to_camelot(el.get("Tonality")),
        rating=_rating(el.get("Rating")),
        bitrate=bitrate if bitrate else None,
        track_number=tn if tn else None,
        disc_number=dn if dn else None,
        date_added=_date(el.get("DateAdded")),
        grid_bpm=grid_bpm,
        grid_first_beat_sec=first_beat,
        hot_cues=[hot[i] for i in sorted(hot)],
        loop=loop,
        memory_cues=memory,
        tempo_changes=changes,
    ), ""


def _playlists(node, folders: list[str], out: list[RbPlaylist]):
    for child in node.findall("NODE"):
        name = (child.get("Name") or "").strip()
        if child.get("Type") == "1":            # a playlist
            keys = [t.get("Key") for t in child.findall("TRACK") if t.get("Key")]
            out.append(RbPlaylist(name=PLAYLIST_SEPARATOR.join([*folders, name or "Playlist"]),
                                  track_keys=keys, key_is_location=child.get("KeyType") == "1"))
        else:                                   # a folder
            _playlists(child, [*folders, name] if name else folders, out)


def is_rekordbox_xml(xml_path) -> bool:
    """The file starts like a rekordbox export (its root element is DJ_PLAYLISTS)."""
    try:
        with open(xml_path, "rb") as f:
            head = f.read(4096)
    except OSError:
        return False
    return b"<DJ_PLAYLISTS" in head


def parse_rekordbox_xml(xml_path) -> RbLibrary:
    xml_path = Path(xml_path)
    if not xml_path.exists():
        raise RekordboxLibraryError(f"library file not found: {xml_path}")
    lib = RbLibrary()
    root_seen = False
    collection_seen = False
    try:
        # iterparse: a big collection (tens of MB) is read track by track, not kept whole
        context = ET.iterparse(str(xml_path), events=("start", "end"))
        depth = 0
        for event, el in context:
            if event == "start":
                depth += 1
                if depth == 1:
                    if el.tag != "DJ_PLAYLISTS":
                        raise RekordboxLibraryError(
                            f"{xml_path.name} is not a rekordbox library export (no DJ_PLAYLISTS)")
                    root_seen = True
                elif depth == 2 and el.tag == "COLLECTION":
                    collection_seen = True
                continue
            depth -= 1
            if depth == 2 and el.tag == "TRACK":          # COLLECTION/TRACK
                track, why = _track(el)
                if track is not None:
                    lib.tracks.append(track)
                elif why == "missing":
                    lib.missing_files.append(str(_file_url_to_path(el.get("Location") or "")))
                else:
                    lib.unsupported += 1
                el.clear()
            elif depth == 1 and el.tag == "PLAYLISTS":
                root_node = el.find("NODE")
                if root_node is not None:
                    _playlists(root_node, [], lib.playlists)
                el.clear()
    except RekordboxLibraryError:
        raise
    except Exception as exc:  # noqa: BLE001 - surfaced as a single, user-facing error type
        raise RekordboxLibraryError(f"could not read/parse {xml_path.name}: {exc}") from exc
    if not root_seen or not collection_seen:
        raise RekordboxLibraryError(f"{xml_path.name} has no track list (not a rekordbox library export?)")
    return lib
