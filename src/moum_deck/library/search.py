"""In-memory library search (Qt-free): the same fields the SQL search used (title, artist,
album, genre), matched as a case-insensitive substring. The lower-cased text of each track is
kept on the track and rebuilt only when one of the fields changes, so a keystroke over 20,000
tracks is a single `in` test per row."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TypeVar

from .models import Track

T = TypeVar("T")


def haystack(track: Track) -> str:
    """Lower-cased 'title <sep> artist <sep> album <sep> genre' (the separator keeps a query
    from matching across two fields)."""
    sig = (track.title, track.artist, track.album, track.genre)
    cache = track.__dict__.get("_c")
    if cache is None:
        cache = track.__dict__["_c"] = {}
    entry = cache.get("hay")
    if entry is not None and entry[0] == sig:
        return entry[1]
    text = "\x00".join((track.title or "", track.artist or "", track.album or "", track.genre or "")).casefold()
    cache["hay"] = (sig, text)
    return text


def matches(track: Track, query: str) -> bool:
    needle = query.casefold()
    return not needle or needle in haystack(track)


def filter_items(items: Iterable[T], query: str, track_of: Callable[[T], Track] = lambda x: x) -> list[T]:
    """`items` whose track matches `query` (all of them for an empty query), in order."""
    items = list(items)
    needle = query.casefold()
    if not needle:
        return items
    return [it for it in items if needle in haystack(track_of(it))]
