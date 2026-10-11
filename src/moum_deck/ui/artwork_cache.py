"""Album-art cache for the UI: loads embedded covers off the GUI thread, keeps small
thumbnails in memory (LRU) and on disk, and hands out rounded/circular pixmaps.

- Memory: decoded 256px QImages, LRU-bounded; rounded pixmaps per (size, shape).
- Disk: `<app data>/artwork_cache/<hash>.jpg` (and `.none` for "this file has no
  cover"), keyed by path + mtime + size, so a large library is only ever read once.
- Loading runs on a 2-thread pool; `ready(path)` fires on the GUI thread when a cover
  becomes available, so views just repaint.
"""
from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import QObject, QRectF, Qt, Signal
from PySide6.QtGui import QImage, QPainter, QPainterPath, QPixmap

THUMB_PX = 256
MAX_IMAGES = 600
MAX_PIXMAPS = 1200


class ArtworkCache(QObject):
    ready = Signal(str)            # absolute path whose cover finished loading
    _loaded = Signal(str, object)  # worker -> GUI thread: (path, QImage | None)

    def __init__(self, cache_dir: Path | None = None):
        super().__init__()
        if cache_dir is None:
            from ..library.paths import app_data_dir

            cache_dir = app_data_dir() / "artwork_cache"
        self.cache_dir = cache_dir
        self._images: OrderedDict[str, QImage | None] = OrderedDict()
        self._pixmaps: OrderedDict[tuple, QPixmap] = OrderedDict()
        self._pending: set[str] = set()
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="artwork")
        self._loaded.connect(self._on_loaded)

    # ---- public API (GUI thread) -----------------------------------------------------
    def image(self, path: str | Path | None) -> QImage | None:
        """The cover if already loaded; otherwise None (and a load is started)."""
        if not path:
            return None
        key = str(path)
        if key in self._images:
            self._images.move_to_end(key)
            return self._images[key]
        if key not in self._pending:
            self._pending.add(key)
            self._pool.submit(self._load, key)
        return None

    def pixmap(self, path: str | Path | None, size: int, radius: float | None = None,
               circle: bool = False, dpr: float = 1.0) -> QPixmap | None:
        """Square-cropped cover at `size` logical px with rounded corners (or a circle)."""
        img = self.image(path)
        if img is None or img.isNull():
            return None
        pkey = (str(path), size, radius, circle, dpr)
        pm = self._pixmaps.get(pkey)
        if pm is not None:
            self._pixmaps.move_to_end(pkey)
            return pm
        px = max(1, int(size * dpr))
        scaled = img.scaled(px, px, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        pm = QPixmap(px, px)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        clip = QPainterPath()
        if circle:
            clip.addEllipse(QRectF(0, 0, px, px))
        else:
            r = (radius or 0) * dpr
            clip.addRoundedRect(QRectF(0, 0, px, px), r, r)
        p.setClipPath(clip)
        p.drawImage(QRectF(0, 0, px, px), scaled,
                    QRectF((scaled.width() - px) / 2, (scaled.height() - px) / 2, px, px))
        p.end()
        pm.setDevicePixelRatio(dpr)
        self._pixmaps[pkey] = pm
        while len(self._pixmaps) > MAX_PIXMAPS:
            self._pixmaps.popitem(last=False)
        return pm

    def shutdown(self):
        self._pool.shutdown(wait=False, cancel_futures=True)

    # ---- worker -----------------------------------------------------
    def _disk_key(self, path: str) -> str | None:
        try:
            st = Path(path).stat()
        except OSError:
            return None
        return hashlib.sha1(f"{path}|{st.st_mtime_ns}|{st.st_size}".encode("utf-8")).hexdigest()

    def _load(self, path: str):
        img = None
        try:
            key = self._disk_key(path)
            if key is None:
                self._loaded.emit(path, None)
                return
            jpg = self.cache_dir / f"{key}.jpg"
            none_marker = self.cache_dir / f"{key}.none"
            if jpg.exists():
                img = QImage(str(jpg))
            elif not none_marker.exists():
                from ..library.artwork import extract_artwork

                data = extract_artwork(Path(path))
                if data:
                    raw = QImage.fromData(data)
                    if not raw.isNull():
                        img = raw.scaled(THUMB_PX, THUMB_PX, Qt.KeepAspectRatioByExpanding,
                                         Qt.SmoothTransformation)
                with self._lock:
                    try:
                        self.cache_dir.mkdir(parents=True, exist_ok=True)
                        if img is not None:
                            img.save(str(jpg), "JPG", 88)
                        else:
                            none_marker.touch()
                    except OSError:
                        pass  # cache is an optimisation only
        except Exception:  # noqa: BLE001 - a broken cover must never break the UI
            img = None
        self._loaded.emit(path, img if img is not None and not img.isNull() else None)

    def _on_loaded(self, path: str, img):
        self._pending.discard(path)
        self._images[path] = img
        while len(self._images) > MAX_IMAGES:
            self._images.popitem(last=False)
        if img is not None:
            self.ready.emit(path)


_instance: ArtworkCache | None = None


def artwork_cache() -> ArtworkCache:
    global _instance
    if _instance is None:
        _instance = ArtworkCache()
    return _instance
