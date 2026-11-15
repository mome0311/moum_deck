"""Qt-free ordering of library rows: the default album order, header-click sorting
(case-insensitive natural order, numeric BPM/time/rating, blanks always last) and the
playlist reorder helper. Everything works on `Track` objects and returns row permutations,
so the UI can apply the same permutation to its parallel lists (sources, paths)."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from functools import lru_cache

from .models import Track

DEFAULT_SORT = ""     # "" = default order: album -> disc -> track -> title (or playlist order)

# sortable column key -> kind
_TEXT_KEYS = {"title", "artist", "album", "genre", "musical_key"}
_NUM_KEYS = {"bpm", "rating", "duration_sec", "track_number", "year"}
SORT_KEYS = _TEXT_KEYS | _NUM_KEYS | {"added_at"}

_DIGITS = re.compile(r"(\d+)")


def _fold_char(c: str) -> str:
    """Latin accents fold to the base letter (a-umlaut sorts with a); everything else
    (kana with dakuten, Hangul, ...) is kept as is."""
    if c.isascii():
        return c
    base = unicodedata.normalize("NFD", c)[0]
    return base if base.isascii() else c


def natural_key(text: str | None) -> tuple:
    """Case-insensitive natural order: 'Track 2' < 'track 10'. Digit runs compare as numbers
    (they sort before letters at the same position, like most file managers)."""
    folded = "".join(_fold_char(c) for c in (text or "").casefold()).strip()
    parts = _DIGITS.split(folded)
    return tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in parts if p != "")


# ---- fast keys ----------------------------------------------------------------------------
# `natural_key` tuples are slow to build and to compare. The list sorts below use an
# equivalent single *string* key: a digit run becomes "\x02" + a length char + its digits
# (a longer number is bigger, equal-length ones compare digit by digit = numerically), a text
# run becomes "\x03" + the text. Comparing two such strings orders them like the tuples
# (digits before letters, a prefix before its extension) at C speed; each distinct text is
# converted once.
_TOKENS = re.compile(r"(\d+)|(\D+)")


def _token(m: re.Match) -> str:
    digits = m.group(1)
    if digits is not None:
        n = str(int(digits))
        return "\x02" + chr(0x20 + len(n)) + n
    return "\x03" + m.group(2)


class _FoldTable(dict):
    """str.translate table that folds each character once (see _fold_char)."""

    def __missing__(self, codepoint: int) -> str:
        folded = self[codepoint] = _fold_char(chr(codepoint))
        return folded


_FOLD = _FoldTable()
_HAS_DIGIT = re.compile(r"\d")


@lru_cache(maxsize=262144)
def natural_sort_string(text: str | None) -> str:
    """String form of `natural_key` (same ordering, see above)."""
    text = (text or "").casefold()
    if not text.isascii():
        text = text.translate(_FOLD)
    text = text.strip()
    if not text:
        return ""
    if _HAS_DIGIT.search(text) is None:
        return "" + text
    return _TOKENS.sub(_token, text)


def _blank(track: Track, key: str) -> bool:
    value = getattr(track, key, None)
    if key in _NUM_KEYS:
        return not value
    return not (value or "").strip()


def _cache(track: Track) -> dict:
    cache = track.__dict__.get("_c")
    if cache is None:
        cache = track.__dict__["_c"] = {}
    return cache


def _text_key(track: Track, field: str) -> str:
    """natural_sort_string of a text field, kept on the track and recomputed only when the
    field's value object changed (tags are patched in place by analysis / retag)."""
    value = getattr(track, field, None)
    cache = _cache(track)
    entry = cache.get(field)
    if entry is not None and entry[0] is value:
        return entry[1]
    key = natural_sort_string(value)
    cache[field] = (value, key)
    return key


def _num8(n: int) -> str:
    return f"{max(0, min(int(n), 99_999_999)):08d}"


def _default_key(track: Track) -> str:
    """album -> album artist -> disc -> track -> title -> artist as one string (blank albums
    last); cached on the track while those fields keep the same values. The album artist keeps
    two albums of the same name apart without splitting a compilation by track artist."""
    d = track.__dict__
    album = d["album"]
    album_artist = d.get("album_artist") or ""
    disc, num = d["disc_number"], d["track_number"]
    sig = (album, album_artist, d["title"], d["artist"], disc, num)
    cache = d.get("_c")
    if cache is None:
        cache = d["_c"] = {}
    entry = cache.get("default")
    if entry is not None and entry[0] == sig:
        return entry[1]
    key = ("1" if not (album or "").strip() else "0") + "" + natural_sort_string(album) + "" + natural_sort_string(album_artist) + ""         + _num8(disc or 1) + "" + _num8(num if num is not None else 10 ** 6) + ""         + natural_sort_string(d["title"]) + "" + natural_sort_string(d["artist"])
    cache["default"] = (sig, key)
    return key


def _column_keys(tracks: Sequence[Track], key: str) -> list:
    """The sort value of every track for column `key` (strings for text columns, floats for
    numeric ones, (date, id) for ADDED)."""
    if key in _NUM_KEYS:
        return [float(t.__dict__.get(key) or 0) for t in tracks]
    if key == "added_at":
        return [(t.file_added_at or t.added_at or "", t.id or 0) for t in tracks]
    out = []
    append = out.append
    for t in tracks:
        d = t.__dict__
        value = d.get(key)
        cache = d.get("_c")
        entry = cache.get(key) if cache is not None else None
        if entry is not None and entry[0] is value:
            append(entry[1])
        else:
            append(_text_key(t, key))
    return out


_memo: tuple | None = None      # (signature, permutation) of the last sort_order() call


def sort_order(tracks: Sequence[Track], key: str = DEFAULT_SORT, descending: bool = False) -> list[int]:
    """Row permutation (indices into `tracks`) for the requested order.

    The default order (album, disc, track number, title) is always the tie-breaker, so equal
    values (e.g. all tracks of one artist) stay grouped sensibly. Rows with a blank value in
    the sorted column go last in both directions.

    Sort keys are cached on the tracks, and the permutation of the previous call is reused
    when the keys did not change (the periodic list refresh while a scan runs)."""
    global _memo
    dkeys = [_default_key(t) for t in tracks]
    sorted_by = key in SORT_KEYS
    vkeys = _column_keys(tracks, key) if sorted_by else None
    sig = (key if sorted_by else "", bool(descending and sorted_by), dkeys, vkeys)
    memo = _memo
    if memo is not None and memo[0] == sig:
        return list(memo[1])
    idx = sorted(range(len(tracks)), key=dkeys.__getitem__)
    if not sorted_by:
        result = idx
    else:
        if key in _NUM_KEYS:
            blank = [v == 0.0 for v in vkeys]
        elif key == "added_at":
            blank = [not (t.added_at or "").strip() for t in tracks]
        else:
            blank = [not (getattr(t, key, None) or "").strip() for t in tracks]
        filled = [i for i in idx if not blank[i]]
        blanks = [i for i in idx if blank[i]]
        # reverse=True keeps equal elements in their original (default-order) sequence
        filled.sort(key=vkeys.__getitem__, reverse=descending)
        result = filled + blanks
    _memo = (sig, result)
    return list(result)


def move_rows(order: Sequence, rows: Sequence[int], insert_before: int) -> list:
    """Move the items at `rows` (any order, duplicates ignored) so that they sit, in their
    current relative order, just before the item that is at position `insert_before` of the
    original list (`len(order)` = at the end). Returns the new list."""
    n = len(order)
    moving = sorted({r for r in rows if 0 <= r < n})
    if not moving:
        return list(order)
    insert_before = max(0, min(n, insert_before))
    # target position counted among the items that stay put
    target = insert_before - sum(1 for r in moving if r < insert_before)
    staying = [x for i, x in enumerate(order) if i not in set(moving)]
    moved = [order[r] for r in moving]
    return staying[:target] + moved + staying[target:]


def shift_rows(order: Sequence, rows: Sequence[int], delta: int) -> tuple[list, list[int]]:
    """Move the selected rows one step up (delta=-1) or down (+1) as a block-aware shift:
    returns (new order, new row numbers of the moved items). Rows already at the edge stay."""
    n = len(order)
    moving = sorted({r for r in rows if 0 <= r < n})
    out = list(order)
    new_rows = list(moving)
    if not moving or delta == 0:
        return out, new_rows
    if delta < 0:
        if moving[0] == 0 and moving == list(range(len(moving))):
            return out, new_rows
        for r in moving:                      # top-down so neighbours do not collide
            if r > 0 and (r - 1) not in new_rows:
                out[r - 1], out[r] = out[r], out[r - 1]
                new_rows[new_rows.index(r)] = r - 1
    else:
        for r in reversed(moving):
            if r < n - 1 and (r + 1) not in new_rows:
                out[r + 1], out[r] = out[r], out[r + 1]
                new_rows[new_rows.index(r)] = r + 1
    return out, sorted(new_rows)
