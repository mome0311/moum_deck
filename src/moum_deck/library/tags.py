"""Tag reading (title / artist / album / genre / year / track + disc number / artwork flag)
for every supported container, without a full decode.

Why not mutagen's `easy=True`: the Easy* wrappers exist only for MP3, MP4 and the Vorbis
family. For AIFF (and WAV) `mutagen.File(..., easy=True)` returns the raw ID3 object, whose
keys are frame ids (TIT2, TPE1, TALB ...), so every `get("artist")` came back empty and the
library showed blank artist/album for those files. Each container's native tag object is
read here instead; WAV `LIST/INFO` and AIFF `NAME`/`AUTH` chunks (which mutagen ignores) are
a last fallback.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import mutagen
import mutagen.id3
import mutagen.mp4

from .models import Track

logger = logging.getLogger(__name__)

# Bump when the reader learns to extract more (or different) fields: every store is then
# re-read once in the background (scanner.retag_store / needs_retag).
# 2 = AIFF/WAV ID3, MP4 atoms and RIFF INFO read natively; album, track and disc number.
# 3 = file_added_at (file creation date).
# 4 = album artist, label, catalog number (moum player interop R3). moum player stores
#     meta.tag_schema in the USB stores it writes: changing this number affects it (CHANGELOG).
TAG_SCHEMA_VERSION = 4


@dataclass
class Tags:
    title: str = ""
    artist: str = ""
    album: str = ""
    genre: str = ""
    year_raw: str = ""
    track_number: int | None = None
    disc_number: int | None = None
    has_artwork: bool = False
    album_artist: str = ""
    label: str = ""
    catalog_no: str = ""


def _text(value) -> str:
    """First string of a mutagen value (frame / list / tuple / plain text), stripped."""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return _text(value[0]) if value else ""
    text = getattr(value, "text", None)       # ID3 frames
    if text is not None:
        return _text(text)
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace").strip("\x00 \t\r\n")
    return str(value).strip("\x00 \t\r\n")


MAX_TAG_TEXT = 1000   # a 10,000-character title would only make every list row / sort slower


def _cap(text: str) -> str:
    return text if len(text) <= MAX_TAG_TEXT else text[:MAX_TAG_TEXT]


def int_prefix(raw) -> int | None:
    """'3/12' -> 3, '03' -> 3, (3, 12) -> 3, '' -> None."""
    if isinstance(raw, (list, tuple)):
        raw = raw[0] if raw else ""
    digits = ""
    for ch in str(raw).strip():
        if not ch.isdecimal():
            break
        digits += ch
    return int(digits[:9]) if digits else None   # SQLite INTEGER is 64-bit; a 400-digit "track" is junk


def _from_id3(tags) -> Tags:
    def get(frame: str) -> str:
        frames = tags.getall(frame)
        return _text(frames[0]) if frames else ""
    t = Tags(title=get("TIT2"), artist=get("TPE1") or get("TPE2"), album=get("TALB"),
             genre=get("TCON"), year_raw=get("TDRC") or get("TDRL") or get("TDOR") or get("TYER"),
             track_number=int_prefix(get("TRCK")), disc_number=int_prefix(get("TPOS")),
             album_artist=get("TPE2"), label=get("TPUB"), catalog_no=get("TXXX:CATALOGNUMBER"))
    t.has_artwork = bool(tags.getall("APIC"))
    return t


# MP4 has no standard atom for these two: the iTunes freeform names Picard / moum player write
_MP4_LABEL = "----:com.apple.iTunes:LABEL"
_MP4_CATALOG = "----:com.apple.iTunes:CATALOGNUMBER"


def _from_mp4(tags) -> Tags:
    def get(key: str) -> str:
        return _text(tags.get(key))

    def num(key: str) -> int | None:
        v = tags.get(key)
        return int_prefix(v[0][0] if v and isinstance(v[0], tuple) else v)
    return Tags(title=get("\xa9nam"), artist=get("\xa9ART") or get("aART"), album=get("\xa9alb"),
                genre=get("\xa9gen"), year_raw=get("\xa9day"), track_number=num("trkn"),
                disc_number=num("disk"), has_artwork=bool(tags.get("covr")),
                album_artist=get("aART"), label=get(_MP4_LABEL), catalog_no=get(_MP4_CATALOG))


def _vorbis_comment_has_picture(tags) -> bool:
    """Ogg Vorbis / Opus cover art: a METADATA_BLOCK_PICTURE comment holding a base64 FLAC
    picture block. Only a block that decodes to some image data counts, so a broken or
    empty comment does not mark the track as having artwork."""
    import base64

    from mutagen.flac import Picture

    for value in tags.get("metadata_block_picture") or []:
        try:
            if Picture(base64.b64decode(value, validate=False)).data:
                return True
        except Exception:  # noqa: BLE001 - a malformed block is "no picture", never a failed read
            continue
    return False


def _from_vorbis(tags) -> Tags:
    def get(*keys: str) -> str:
        for k in keys:
            v = tags.get(k)
            if v:
                return _text(v)
        return ""
    return Tags(title=get("title"), artist=get("artist", "albumartist"), album=get("album"),
                genre=get("genre"), year_raw=get("date", "year"),
                track_number=int_prefix(get("tracknumber", "track")),
                disc_number=int_prefix(get("discnumber", "disc")),
                album_artist=get("albumartist", "album artist"), label=get("label", "organization"),
                catalog_no=get("catalognumber"))


def _from_easy(path: Path) -> Tags:
    easy = mutagen.File(path, easy=True)
    if easy is None:
        return Tags()

    def get(key: str) -> str:
        try:
            return _text(easy.get(key))
        except (KeyError, ValueError):     # a key this Easy* wrapper does not know
            return ""
    return Tags(title=get("title"), artist=get("artist"), album=get("album"), genre=get("genre"),
                year_raw=get("date"), track_number=int_prefix(get("tracknumber")),
                disc_number=int_prefix(get("discnumber")), album_artist=get("albumartist"),
                label=get("organization"), catalog_no=get("catalognumber"))


def _decode_chunk_text(raw: bytes) -> str:
    raw = raw.split(b"\x00", 1)[0]
    for enc in ("utf-8", "cp1252"):
        try:
            return raw.decode(enc).strip()
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1").strip()


def _from_riff_chunks(path: Path) -> Tags:
    """WAV `LIST/INFO` (INAM, IART, IPRD, IGNR, ICRD, ITRK) and AIFF NAME / AUTH chunks."""
    t = Tags()
    try:
        with open(path, "rb") as f:
            head = f.read(12)
            if len(head) < 12 or head[:4] not in (b"RIFF", b"FORM"):
                return t
            big = head[:4] == b"FORM"
            order = "big" if big else "little"
            while True:
                hdr = f.read(8)
                if len(hdr) < 8:
                    break
                cid, size = hdr[:4], int.from_bytes(hdr[4:], order)
                pad = size & 1
                if cid == b"LIST" and not big:
                    body = f.read(size + pad)
                    if body[:4] == b"INFO":
                        pos = 4
                        while pos + 8 <= len(body):
                            sid = body[pos:pos + 4]
                            ssz = int.from_bytes(body[pos + 4:pos + 8], "little")
                            val = _decode_chunk_text(body[pos + 8:pos + 8 + ssz])
                            pos += 8 + ssz + (ssz & 1)
                            if sid == b"INAM":
                                t.title = val
                            elif sid == b"IART":
                                t.artist = val
                            elif sid == b"IPRD":
                                t.album = val
                            elif sid == b"IGNR":
                                t.genre = val
                            elif sid == b"ICRD":
                                t.year_raw = val
                            elif sid == b"ITRK":
                                t.track_number = int_prefix(val)
                elif big and cid in (b"NAME", b"AUTH"):
                    val = _decode_chunk_text(f.read(size + pad))
                    if cid == b"NAME":
                        t.title = val
                    else:
                        t.artist = val
                else:
                    f.seek(size + pad, 1)
    except (OSError, ValueError):
        pass
    return t


def _extract(path: Path, audio, strict: bool = False) -> Tags:
    tags = getattr(audio, "tags", None) if audio is not None else None
    result = Tags()
    try:
        if tags is not None:
            module = audio.__class__.__module__
            if isinstance(tags, mutagen.id3.ID3):          # MP3, AIFF, WAV (id3 chunk), DSF ...
                result = _from_id3(tags)
            elif isinstance(tags, mutagen.mp4.MP4Tags):     # m4a / alac
                result = _from_mp4(tags)
            elif module.startswith(("mutagen.flac", "mutagen.ogg")):   # FLAC, Vorbis, Opus
                result = _from_vorbis(tags)
                if module.startswith("mutagen.flac"):
                    result.has_artwork = bool(getattr(audio, "pictures", None))
                else:   # Ogg Vorbis / Opus: cover art lives in METADATA_BLOCK_PICTURE comments
                    result.has_artwork = _vorbis_comment_has_picture(tags)
            else:
                result = _from_easy(path)
    except Exception:  # noqa: BLE001 - a malformed tag must not lose the whole file
        if strict:
            raise
        logger.debug("tag parse failed for %s", path.name, exc_info=True)
        result = Tags()
    if path.suffix.lower() in (".wav", ".aif", ".aiff") and not (result.title or result.artist or result.album):
        native = _from_riff_chunks(path)
        native.has_artwork = result.has_artwork
        result = native
    return result


def file_added_at(path: Path) -> str:
    """When the file arrived on this machine: its creation time (Windows / macOS birth
    time; elsewhere the modification time), ISO UTC. "" if the file can't be stat'ed."""
    from datetime import datetime, timezone
    import sys
    try:
        st = path.stat()
    except OSError:
        return ""
    stamp = getattr(st, "st_birthtime", None)
    if stamp is None:
        stamp = st.st_ctime if sys.platform == "win32" else st.st_mtime
    return datetime.fromtimestamp(stamp, tz=timezone.utc).isoformat()


def read_tags(path: Path, strict: bool = False) -> Track:
    """Read `path`'s tags into a `Track` (id / rel_path / added_at left for the caller).
    `strict`: a mutagen error, a file mutagen does not recognise (File() -> None) or a tag
    parse error is raised instead of falling back to empty tags (for callers that overwrite
    stored tags and must not replace them with nothing)."""
    # NOTE: mutagen file objects implement __len__ over their tag count, so a file with
    # no tags (e.g. a plain untagged wav) is falsy even though it loaded fine and has valid
    # `.info`. Must compare to None explicitly, not `if audio`.
    try:
        audio = mutagen.File(path)
    except Exception:  # noqa: BLE001 - unreadable tags still leave a usable file name
        if strict:
            raise
        audio = None
        # ... unless the file simply cannot be opened right now (locked by another program,
        # drive gone, permission; mutagen wraps those in its own error type): then fail, so
        # the scanner does NOT record the file as read - the next scan tries it again instead
        # of keeping an empty-tag row forever
        with open(path, "rb"):
            pass
    if strict and audio is None:
        raise ValueError(f"mutagen could not read the tags of {path.name}")
    info = audio.info if audio is not None else None
    tags = _extract(path, audio, strict=strict)

    year = None
    if tags.year_raw:
        try:
            year = int(str(tags.year_raw).strip()[:4])
        except ValueError:
            year = None
        if year is not None and not 1000 <= year <= 9999:     # "0000", "20": not a year
            year = None

    return Track(
        id=None,
        rel_path="",
        title=_cap(tags.title) or path.stem,
        artist=_cap(tags.artist),
        album=_cap(tags.album),
        genre=_cap(tags.genre),
        year=year,
        duration_sec=float(getattr(info, "length", 0.0)) if info else 0.0,
        bitrate=int(getattr(info, "bitrate", 0) / 1000) if info and hasattr(info, "bitrate") else None,
        file_format=path.suffix.lower().lstrip("."),
        has_artwork=tags.has_artwork,
        added_at="",
        file_added_at=file_added_at(path),
        track_number=tags.track_number,
        disc_number=tags.disc_number,
        album_artist=_cap(tags.album_artist),
        label=_cap(tags.label),
        catalog_no=_cap(tags.catalog_no),
    )
