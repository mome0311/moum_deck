"""Where the library's tracks come from (Preferences > Library), Qt-free.

A *source* is a scanned folder or an iTunes/Music XML import, recorded in the local
store's `library_sources` table every time one is scanned / imported. Folder membership is
by path prefix (so a rescan needs no bookkeeping); an import lists its tracks in
`source_tracks`. Libraries built before sources were recorded are reconstructed once from
the tracks already in the database (`ensure_sources`).

"Remove" = stop loading a source: the tracks that no *other* source still covers are deleted
from the library (and so from playlists / history / saved cues, through the foreign keys);
the music files on disk are never touched.
"""
from __future__ import annotations

import os
from functools import lru_cache
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path, PurePath

from .db import LibraryStore

KIND_FOLDER = "folder"
KIND_ITUNES = "itunes"
_META_DERIVED = "sources_derived"


@dataclass
class LibrarySource:
    id: int
    kind: str                 # KIND_FOLDER | KIND_ITUNES
    path: str                 # folder, or the XML file ("" for an import whose file is unknown)
    last_scanned: str         # ISO time of the last completed scan / import, "" = unknown
    track_count: int = 0
    available: bool = True    # the folder / XML file exists right now


@dataclass
class RemovalPlan:
    source: LibrarySource
    remove_ids: list[int] = field(default_factory=list)   # tracks that will be deleted
    kept_shared: int = 0                                  # tracks another source still covers
    in_playlists: int = 0                                 # of remove_ids, how many sit in a playlist


def normalise_folder(folder) -> str:
    return str(Path(folder))


@lru_cache(maxsize=200_000)
def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def _folder_prefix(folder: str) -> str:
    n = _norm(folder)
    return n if n.endswith(os.sep) else n + os.sep


def is_under(file_path: str, folder: str) -> bool:
    return _norm(file_path).startswith(_folder_prefix(folder))


# ---- recording -------------------------------------------------------------------------
def record_folder(store: LibraryStore, folder) -> int:
    """Register `folder` as a source (idempotent); returns its id."""
    return store.upsert_source(KIND_FOLDER, normalise_folder(folder))


def record_itunes(store: LibraryStore, xml_path) -> int:
    return store.upsert_source(KIND_ITUNES, str(xml_path) if xml_path else "")


def finish_source(store: LibraryStore, source_id: int):
    """A scan / import ran to the end: stamp the time (a cancelled one keeps the old stamp)."""
    store.mark_source_scanned(source_id)


# ---- reading ---------------------------------------------------------------------------
def _members(store: LibraryStore, rows: list[dict], paths: list[tuple[int, str]]) -> dict[int, set[int]]:
    out: dict[int, set[int]] = {}
    normed = [(tid, _norm(p)) for tid, p in paths]
    for row in rows:
        if row["kind"] == KIND_FOLDER:
            prefix = _folder_prefix(row["path"])
            out[row["id"]] = {tid for tid, p in normed if p.startswith(prefix)}
        else:
            out[row["id"]] = store.source_track_ids(row["id"])
    return out


def _as_source(row: dict, count: int) -> LibrarySource:
    return LibrarySource(id=row["id"], kind=row["kind"], path=row["path"],
                         last_scanned=row["last_scanned"] or "", track_count=count,
                         available=bool(row["path"]) and Path(row["path"]).exists())


def list_sources(store: LibraryStore) -> list[LibrarySource]:
    rows = store.list_source_rows()
    members = _members(store, rows, store.all_track_paths())
    return [_as_source(r, len(members[r["id"]])) for r in rows]


def plan_removal(store: LibraryStore, source_id: int) -> RemovalPlan | None:
    rows = store.list_source_rows()
    target = next((r for r in rows if r["id"] == source_id), None)
    if target is None:
        return None
    members = _members(store, rows, store.all_track_paths())
    elsewhere: set[int] = set()
    for sid, ids in members.items():
        if sid != source_id:
            elsewhere |= ids
    mine = members[source_id]
    remove = sorted(mine - elsewhere)
    return RemovalPlan(source=_as_source(target, len(mine)), remove_ids=remove,
                       kept_shared=len(mine & elsewhere),
                       in_playlists=len(store.track_ids_in_playlists(remove)))


def remove_source(store: LibraryStore, source_id: int) -> RemovalPlan | None:
    """Stop loading a source: drop the source and the tracks only it covered. Returns the
    plan that was carried out (None when the source no longer exists)."""
    plan = plan_removal(store, source_id)
    if plan is None:
        return None
    store.delete_tracks(plan.remove_ids)
    store.delete_source_row(source_id)
    return plan


# ---- libraries from before sources were recorded -----------------------------------------
def derive_roots(file_paths: list[str], min_depth: int = 1) -> list[str]:
    """The folders the given files were most likely scanned from: files are grouped by
    drive, and a group's root is the deepest folder containing all of it - split further
    while that folder is only the drive root (depth < `min_depth`)."""
    dirs = {_norm(str(Path(p).parent)): PurePath(p).parent.parts for p in file_paths}
    by_anchor: dict[str, list[tuple[str, ...]]] = defaultdict(list)
    for parts in dirs.values():
        by_anchor[os.path.normcase(parts[0]) if parts else ""].append(parts)

    def common(group: list[tuple[str, ...]]) -> tuple[str, ...]:
        first = group[0]
        n = len(first)
        for other in group[1:]:
            k = 0
            while k < min(n, len(other)) and os.path.normcase(first[k]) == os.path.normcase(other[k]):
                k += 1
            n = k
        return first[:n]

    def split(group: list[tuple[str, ...]]) -> list[tuple[str, ...]]:
        lca = common(group)
        if len(lca) - 1 >= min_depth or any(len(g) == len(lca) for g in group):
            return [lca]
        sub: dict[str, list[tuple[str, ...]]] = defaultdict(list)
        for g in group:
            sub[os.path.normcase(g[len(lca)])].append(g)
        out: list[tuple[str, ...]] = []
        for g in sub.values():
            out += split(g)
        return out

    roots: list[str] = []
    for group in by_anchor.values():
        for parts in split(group):
            if parts:
                roots.append(str(Path(*parts)))
    return sorted(roots, key=_norm)


SESSION_GAP_SEC = 30.0


def derive_session_roots(entries: list[tuple[str, str]], gap_sec: float = SESSION_GAP_SEC) -> list[str]:
    """`entries` = (added_at, file path) of scanned tracks. Tracks added within `gap_sec` of
    each other came from one scan, so each such batch is reduced to its own root folder(s) -
    two folders scanned at different times stay two sources even when they share a parent.
    A root that lies inside another root is dropped (a later rescan that only added a few
    files deeper down)."""
    from datetime import datetime

    def when(text: str) -> float:
        try:
            return datetime.fromisoformat(text).timestamp()
        except (TypeError, ValueError):
            return 0.0

    ordered = sorted(((when(a), p) for a, p in entries), key=lambda e: e[0])
    sessions: list[list[str]] = []
    last = None
    for t, path in ordered:
        if last is None or t - last > gap_sec:
            sessions.append([])
        sessions[-1].append(path)
        last = t
    roots: list[str] = []
    for paths in sessions:
        for root in derive_roots(paths):
            if root not in roots:
                roots.append(root)
    return [r for r in roots
            if not any(o != r and is_under(r, o) for o in roots)]


def ensure_sources(store: LibraryStore, known_folders=(), itunes_xml_path: str = "") -> bool:
    """One-time: give a library scanned / imported before sources were recorded its source
    list. Folders from the settings are taken as they are; scanned tracks (they have a scan
    cache row) outside those are grouped into their common root folders; tracks that were
    never scanned (an iTunes / Music import) become one import source. Returns True when it
    ran (False = already done)."""
    if store.get_meta(_META_DERIVED) == "1":
        return False
    for f in known_folders:
        if f:
            record_folder(store, f)
    if itunes_xml_path:
        record_itunes(store, itunes_xml_path)

    def folder_prefixes() -> list[str]:
        return [_folder_prefix(r["path"]) for r in store.list_source_rows() if r["kind"] == KIND_FOLDER]

    paths = store.all_track_paths()
    scanned = store.get_scan_mtimes()
    added = store.track_added_times()
    prefixes = folder_prefixes()
    uncovered_scanned = [(added.get(tid, ""), p) for tid, p in paths
                         if p in scanned and not any(_norm(p).startswith(pre) for pre in prefixes)]
    for root in derive_session_roots(uncovered_scanned):
        record_folder(store, root)
    prefixes = folder_prefixes()
    imported = [tid for tid, p in paths if not any(_norm(p).startswith(pre) for pre in prefixes)]
    if imported:
        sid = record_itunes(store, itunes_xml_path)
        store.add_source_tracks(sid, imported)
    store.set_meta(_META_DERIVED, "1")
    return True


# ---- what Preferences > Library shows -----------------------------------------------------
@dataclass
class UsbInfo:
    mountpoint: str
    name: str
    track_count: int


@dataclass
class LibrarySnapshot:
    local_total: int = 0
    sources: list[LibrarySource] = field(default_factory=list)
    usb: list[UsbInfo] = field(default_factory=list)


def snapshot(stores: dict) -> LibrarySnapshot:
    """`stores` is LibraryManager.stores: "local" plus one entry per mounted USB drive."""
    local = stores["local"][0]
    snap = LibrarySnapshot(local_total=local.track_count(), sources=list_sources(local))
    for key, (store, _root) in stores.items():
        if key != "local":
            snap.usb.append(UsbInfo(mountpoint=key, name=Path(key).name or key, track_count=store.track_count()))
    return snap


def format_when(iso: str) -> str:
    """'2026-10-02T05:03:11+00:00' -> local 'YYYY-MM-DD HH:MM' ('' when unknown)."""
    from datetime import datetime
    if not iso:
        return ""
    try:
        return datetime.fromisoformat(iso).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return ""
