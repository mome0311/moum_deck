"""Read-only import from an iTunes/Music app "Library.xml" export (F-14).

Both the Windows iTunes app and macOS Music app can export this standard plist-based
XML ("File > Library > Export Library..." / for newer macOS Music, "Sharing" ->
"Share Library XML with other apps" in Advanced preferences must be enabled first -
document this in README_ja.md since it is not on by default on recent macOS). We only
ever read this file; the source library is never modified (external contract,
docs/PJ_moum_deck_04_ARCHITECTURE.md §2).
"""
from __future__ import annotations

import os
import plistlib
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

from ..audio.decode import SUPPORTED_EXTENSIONS


class ITunesLibraryError(Exception):
    pass


@dataclass
class ITunesTrack:
    path: Path
    title: str
    artist: str
    album: str
    genre: str
    year: int | None
    duration_sec: float
    bpm: float | None
    rating: int
    date_added: str = ""        # iTunes "Date Added" (ISO, UTC)


def _file_url_to_path(url: str) -> Path | None:
    """Turns POSIX URIs (file:///Users/x/track.mp3) and Windows drive-letter URIs
    (file:///C:/Users/x/track.mp3 - note the extra leading slash before the drive letter,
    L-03) into a usable path on the current platform. Neither urlparse nor url2pathname is
    used: both cut the name at an unescaped '#' / '?', which real exports contain. A network
    host (file://server/share/x.mp3) becomes a UNC path instead of being dropped."""
    if not isinstance(url, str) or not url.lower().startswith("file://"):
        return None
    host, _sep, path = url[len("file://"):].partition("/")
    path = "/" + path
    if host and host.lower() != "localhost":
        path = "//" + host + path
    text = urllib.parse.unquote(path)       # no query / fragment handling: '#' and '?' are file-name characters
    if os.name == "nt":
        if len(text) >= 3 and text[0] == "/" and text[2] in ":|" and text[1].isalpha():
            text = text[1] + ":" + text[3:]       # /C:/Music/a.mp3 -> C:/Music/a.mp3
        return Path(text)
    if not (host and host.lower() != "localhost") and text.startswith("//"):
        # file://localhost//Users/x.mp3: POSIX keeps a leading "//" as-is, which then never
        # matches the real file's path; on a local path it means plain "/"
        text = "/" + text.lstrip("/")
    return Path(text)


def _text(value, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if value == value and abs(value) != float("inf") else None


def _iso(value) -> str:
    """plistlib gives <date> as a naive UTC datetime."""
    from datetime import datetime, timezone
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()
    return ""


def parse_itunes_library(xml_path: Path) -> list[ITunesTrack]:
    xml_path = Path(xml_path)
    if not xml_path.exists():
        raise ITunesLibraryError(f"library file not found: {xml_path}")

    try:
        with open(xml_path, "rb") as f:
            data = plistlib.load(f)
    except Exception as exc:  # noqa: BLE001 - surfaced as a single, user-facing error type
        raise ITunesLibraryError(f"could not read/parse {xml_path.name}: {exc}") from exc

    tracks_dict = data.get("Tracks") if isinstance(data, dict) else None
    if not isinstance(tracks_dict, dict):
        raise ITunesLibraryError(f"{xml_path.name} has no track list (not an iTunes / Music library export?)")
    out: list[ITunesTrack] = []
    for entry in tracks_dict.values():
        if not isinstance(entry, dict):
            continue
        location = entry.get("Location")
        if not location:
            continue
        path = _file_url_to_path(location)
        if path is None or path.suffix.lower() not in SUPPORTED_EXTENSIONS:   # video, protected .m4p, PDFs ...
            continue
        try:
            if not path.exists():
                continue
        except OSError:
            continue
        year = _number(entry.get("Year"))
        bpm = _number(entry.get("BPM"))
        total_ms = _number(entry.get("Total Time"))
        rating = _number(entry.get("Rating"))
        out.append(ITunesTrack(
            path=path,
            title=_text(entry.get("Name"), path.stem) or path.stem,
            artist=_text(entry.get("Artist")),
            album=_text(entry.get("Album")),
            genre=_text(entry.get("Genre")),
            year=int(year) if year is not None and 1000 <= year <= 9999 else None,
            duration_sec=max(0.0, total_ms) / 1000.0 if total_ms else 0.0,
            bpm=bpm if bpm is not None and 20 <= bpm <= 999 else None,   # 0 = "not set" in iTunes
            rating=min(5, max(0, int(rating / 20))) if rating else 0,  # iTunes stores 0-100
            date_added=_iso(entry.get("Date Added")),
        ))
    return out
