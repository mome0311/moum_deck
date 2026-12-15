"""Read-only import from a Traktor collection file, "collection.nml" (gap list item 2).

Traktor Pro keeps its whole library in collection.nml (Documents/Native Instruments/
Traktor <version>/collection.nml); "Export Playlist" writes the same format for a part of it.
Like the rekordbox and iTunes imports, the file is only read, never changed.

The result is the same RbLibrary shape the rekordbox import gives, so the one importer
(library/jobs.import_rekordbox_library) applies both with the same rules: a beat grid,
hot cues or a loop already set in moum deck stay as they are.

What is taken over:
- tags (title, artist, album, genre, comment, label year, track number), BPM, key (the
  MUSICAL_KEY value, else the INFO KEY text: "8A", "Am" or Open Key "1m"/"1d"), rating
  (RANKING 0-255 -> 0-5 stars) and the date the track was added;
- the beat grid: BPM and the first grid marker (Traktor's beat 1). A track with several
  grid markers that do not sit on one grid keeps the first part only (gap list item 14);
- hot cues 1-8 (HOTCUE 0-7, cue / fade / load / loop markers; Traktor stores no colour, so
  the pad colours are used) and the first saved loop. Cues not on a hot cue are counted
  as memory cues (no counterpart in moum deck yet);
- playlists, folder names joined into the playlist name ("Folder / Playlist") until moum
  deck has playlist folders (gap list item 4). Smart lists and Traktor's own _LOOPS /
  _RECORDINGS lists are left out.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from ..audio.analysis import _CAMELOT
from ..audio.decode import SUPPORTED_EXTENSIONS
from .rekordbox_import import (MAX_HOT_CUES, PLAYLIST_SEPARATOR, RbCue, RbLibrary, RbPlaylist, RbTrack, _float,
                               _int, key_to_camelot)

SKIPPED_PLAYLISTS = {"_LOOPS", "_RECORDINGS"}   # Traktor's own lists of its loop / recording files
_GRID_TOLERANCE_SEC = 0.010                      # a later marker this close to the grid is the same grid

CUE_TYPE_CUE, CUE_TYPE_FADE_IN, CUE_TYPE_FADE_OUT, CUE_TYPE_LOAD, CUE_TYPE_GRID, CUE_TYPE_LOOP = range(6)


class TraktorLibraryError(Exception):
    pass


# ---- locations --------------------------------------------------------------------------
def _dir_parts(directory: str) -> list[str]:
    """Traktor writes folders as "/:Users/:me/:Music/:" (":" escapes the separator)."""
    return [p for p in (directory or "").split("/:") if p]


def primary_key(volume: str, directory: str, file: str) -> str:
    """The key playlists use to point at a collection entry: VOLUME + DIR + FILE as written."""
    return f"{volume or ''}{directory or ''}{file or ''}"


def location_candidates(volume: str, directory: str, file: str) -> list[Path]:
    """Where the file may be on this computer, most likely first. Windows: "C:" + folders.
    macOS: the start-up disk (Traktor writes its name as the volume) or /Volumes/<name>."""
    parts = _dir_parts(directory)
    if re.fullmatch(r"[A-Za-z]:", volume or ""):
        return [Path(volume + "\\" + "\\".join([*parts, file]))]
    out = [Path("/" + "/".join([*parts, file]))]
    if volume:
        out.append(Path("/Volumes/" + volume + "/" + "/".join([*parts, file])))
    return out


def _resolve(volume: str, directory: str, file: str) -> tuple[Path, bool]:
    cands = location_candidates(volume, directory, file)
    for c in cands:
        try:
            if c.is_file():
                return c, True
        except OSError:
            continue
    return cands[0], False


# ---- values -----------------------------------------------------------------------------
_OPEN_KEY_RE = re.compile(r"^0?(\d{1,2})\s*([dmDM])$")


def traktor_key_to_camelot(value, text: str | None = None) -> str:
    """MUSICAL_KEY VALUE (0-11 = C..B major, 12-23 = C..B minor) -> "8A" style code; without
    a value, the INFO KEY text (Camelot, a key name or Open Key "1m" / "1d")."""
    v = _int(value)
    if v is not None and 0 <= v <= 23:
        return _CAMELOT[(v % 12, v < 12)]
    if not text:
        return ""
    m = _OPEN_KEY_RE.match(text.strip())
    if m:
        n = int(m.group(1))
        if not 1 <= n <= 12:
            return ""
        return f"{(n + 6) % 12 + 1}{'B' if m.group(2).lower() == 'd' else 'A'}"   # 1d = C major = 8B
    return key_to_camelot(text)


def _rating(text) -> int:
    v = _int(text)
    if not v or v <= 0:
        return 0
    return min(5, max(0, round(v / 51)))          # 51, 102, 153, 204, 255 -> 1-5


def _date(text) -> str:
    """"2021/3/4" -> "2021-03-04T00:00:00+00:00"; "" when unreadable."""
    m = re.match(r"^\s*(\d{4})/(\d{1,2})/(\d{1,2})\s*$", text or "")
    if not m:
        return ""
    y, mo, d = (int(g) for g in m.groups())
    if not (1 <= mo <= 12 and 1 <= d <= 31):
        return ""
    return f"{y:04d}-{mo:02d}-{d:02d}T00:00:00+00:00"


def _year(text) -> int | None:
    m = re.match(r"^\s*(\d{4})", text or "")
    if not m:
        return None
    y = int(m.group(1))
    return y if 1000 <= y <= 9999 else None


def _grid(bpm: float | None, markers: list[float]) -> tuple[float | None, float | None, bool]:
    """(bpm, first beat folded into the first bar, several grids?) from TEMPO and the grid markers."""
    if bpm is None or not 20 <= bpm <= 999:
        return None, None, False
    period = 60.0 / bpm
    if not markers:
        return round(bpm, 3), None, False
    first = markers[0]
    changes = False
    for m in markers[1:]:
        off = (m - first) % period
        if min(off, period - off) > _GRID_TOLERANCE_SEC:
            changes = True
            break
    return round(bpm, 3), round(first % (4 * period), 4), changes


def _entry(el) -> tuple[RbTrack | None, str, str]:
    """One COLLECTION/ENTRY -> (RbTrack or None, why not: "" / "unsupported" / "missing", path)."""
    loc = el.find("LOCATION")
    if loc is None or not loc.get("FILE"):
        return None, "unsupported", ""
    volume, directory, file = loc.get("VOLUME") or "", loc.get("DIR") or "", loc.get("FILE") or ""
    path, found = _resolve(volume, directory, file)
    if Path(file).suffix.lower() not in SUPPORTED_EXTENSIONS:
        return None, "unsupported", str(path)
    if not found:
        return None, "missing", str(path)
    info = el.find("INFO")
    info = info if info is not None else ET.Element("INFO")
    album = el.find("ALBUM")
    tempo = el.find("TEMPO")
    key = el.find("MUSICAL_KEY")

    hot: dict[int, RbCue] = {}
    grid_markers: list[float] = []
    saved_loop = hot_loop = None
    memory = 0
    for cue in el.findall("CUE_V2"):
        start_ms = _float(cue.get("START"))
        if start_ms is None or start_ms < 0:
            continue
        start = start_ms / 1000.0
        kind = _int(cue.get("TYPE")) or 0
        num = _int(cue.get("HOTCUE"))
        length = (_float(cue.get("LEN")) or 0.0) / 1000.0
        if kind == CUE_TYPE_GRID:
            grid_markers.append(start)
            continue
        if kind == CUE_TYPE_LOOP and length > 0:
            if num is None or num < 0:
                saved_loop = saved_loop or (start, start + length)
            else:
                hot_loop = hot_loop or (start, start + length)
        if num is None or num < 0:
            if kind == CUE_TYPE_CUE:
                memory += 1
            continue
        if num < MAX_HOT_CUES and num + 1 not in hot:
            hot[num + 1] = RbCue(index=num + 1, position_sec=start, color=None, name=cue.get("NAME") or "")
    grid_markers.sort()
    tempo_bpm = _float(tempo.get("BPM")) if tempo is not None else None
    grid_bpm, first_beat, changes = _grid(tempo_bpm, grid_markers)
    bitrate = _int(info.get("BITRATE"))
    playtime = _float(info.get("PLAYTIME_FLOAT")) or _float(info.get("PLAYTIME"))
    tn = _int(album.get("TRACK")) if album is not None else None
    title = (el.get("TITLE") or "").strip() or Path(file).stem
    return RbTrack(
        track_id=primary_key(volume, directory, file),
        location=primary_key(volume, directory, file),
        path=path,
        title=title,
        artist=el.get("ARTIST") or "",
        album=(album.get("TITLE") or "") if album is not None else "",
        genre=info.get("GENRE") or "",
        comment=info.get("COMMENT") or "",
        year=_year(info.get("RELEASE_DATE")),
        duration_sec=max(0.0, playtime) if playtime else 0.0,
        bpm=round(tempo_bpm, 2) if tempo_bpm is not None and 20 <= tempo_bpm <= 999 else None,
        musical_key=traktor_key_to_camelot(key.get("VALUE") if key is not None else None, info.get("KEY")),
        rating=_rating(info.get("RANKING")),
        bitrate=(bitrate // 1000 if bitrate > 10000 else bitrate) if bitrate else None,   # Traktor: bits/s
        track_number=tn if tn else None,
        date_added=_date(info.get("IMPORT_DATE")),
        grid_bpm=grid_bpm if first_beat is not None else None,
        grid_first_beat_sec=first_beat,
        hot_cues=[hot[i] for i in sorted(hot)],
        loop=saved_loop or hot_loop,
        memory_cues=memory,
        tempo_changes=changes,
    ), "", str(path)


def _playlists(node, folders: list[str], out: list[RbPlaylist], skipped: list[int]):
    subnodes = node.find("SUBNODES")
    if subnodes is None:
        return
    for child in subnodes.findall("NODE"):
        kind = (child.get("TYPE") or "").upper()
        name = (child.get("NAME") or "").strip()
        if kind == "FOLDER":
            _playlists(child, [*folders, name] if name else folders, out, skipped)
        elif kind == "PLAYLIST":
            if not folders and name in SKIPPED_PLAYLISTS:
                continue
            pl = child.find("PLAYLIST")
            keys = []
            if pl is not None:
                for entry in pl.findall("ENTRY"):
                    pk = entry.find("PRIMARYKEY")
                    if pk is not None and (pk.get("TYPE") or "TRACK").upper() == "TRACK" and pk.get("KEY"):
                        keys.append(pk.get("KEY"))
            out.append(RbPlaylist(name=PLAYLIST_SEPARATOR.join([*folders, name or "Playlist"]), track_keys=keys))
        elif kind == "SMARTLIST":
            skipped[0] += 1


def is_traktor_nml(path) -> bool:
    """The file starts like a Traktor collection (its root element is NML)."""
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
    except OSError:
        return False
    return b"<NML" in head


def parse_traktor_nml(nml_path) -> RbLibrary:
    nml_path = Path(nml_path)
    if not nml_path.exists():
        raise TraktorLibraryError(f"collection file not found: {nml_path}")
    lib = RbLibrary()
    root_seen = collection_seen = False
    smart = [0]
    try:
        depth = 0
        for event, el in ET.iterparse(str(nml_path), events=("start", "end")):
            if event == "start":
                depth += 1
                if depth == 1:
                    if el.tag != "NML":
                        raise TraktorLibraryError(f"{nml_path.name} is not a Traktor collection (no NML)")
                    root_seen = True
                elif depth == 2 and el.tag == "COLLECTION":
                    collection_seen = True
                continue
            depth -= 1
            if depth == 2 and el.tag == "ENTRY":          # COLLECTION/ENTRY
                track, why, where = _entry(el)
                if track is not None:
                    lib.tracks.append(track)
                elif why == "missing":
                    lib.missing_files.append(where)
                else:
                    lib.unsupported += 1
                el.clear()
            elif depth == 1 and el.tag == "PLAYLISTS":
                root_node = el.find("NODE")
                if root_node is not None:
                    _playlists(root_node, [], lib.playlists, smart)
                el.clear()
    except TraktorLibraryError:
        raise
    except Exception as exc:  # noqa: BLE001 - surfaced as a single, user-facing error type
        raise TraktorLibraryError(f"could not read/parse {nml_path.name}: {exc}") from exc
    if not root_seen or not collection_seen:
        raise TraktorLibraryError(f"{nml_path.name} has no track list (not a Traktor collection?)")
    lib.smart_playlists = smart[0]
    return lib
