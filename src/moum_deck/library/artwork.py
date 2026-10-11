"""Embedded album artwork (cover image inside the audio file's tags).

Reads the picture bytes with mutagen - ID3 APIC (mp3 / aiff / wav), MP4 `covr`
(m4a / alac), FLAC / Vorbis / Opus pictures - preferring the front cover when a file
has several. Pure Python, no Qt: decoding and scaling happen in ui/artwork_cache.py.
"""
from __future__ import annotations

import base64
from pathlib import Path

FRONT_COVER = 3  # ID3 / FLAC picture type "Cover (front)"


def _pick(pictures: list) -> bytes | None:
    if not pictures:
        return None
    front = [p for p in pictures if getattr(p, "type", None) == FRONT_COVER]
    pic = (front or pictures)[0]
    data = getattr(pic, "data", None)
    return bytes(data) if data else None


def extract_artwork(path: Path) -> bytes | None:
    """Raw image bytes (JPEG/PNG) of the embedded cover, or None. Never raises."""
    try:
        import mutagen

        audio = mutagen.File(path)
    except Exception:  # noqa: BLE001 - unreadable / unsupported file: just no artwork
        return None
    if audio is None:
        return None
    try:
        # FLAC (and anything else exposing .pictures)
        pictures = getattr(audio, "pictures", None)
        if pictures:
            return _pick(list(pictures))
        tags = audio.tags
        if tags is None:
            return None
        # MP4 / M4A / ALAC
        if "covr" in tags:
            covers = tags["covr"]
            return bytes(covers[0]) if covers else None
        # ID3 (mp3, aiff, wav)
        apics = [tags[k] for k in tags.keys() if str(k).startswith("APIC")]
        if apics:
            return _pick(apics)
        # Ogg Vorbis / Opus: base64 FLAC picture blocks in a comment
        blocks = tags.get("metadata_block_picture") if hasattr(tags, "get") else None
        if blocks:
            from mutagen.flac import Picture

            pics = []
            for b in blocks:
                try:
                    pics.append(Picture(base64.b64decode(b)))
                except Exception:  # noqa: BLE001
                    continue
            return _pick(pics)
    except Exception:  # noqa: BLE001 - odd tag layouts must never break the UI
        return None
    return None
