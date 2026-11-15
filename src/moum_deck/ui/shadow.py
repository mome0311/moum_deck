"""Soft drop shadow like the CSS `box-shadow: 0 Y B rgba(...)`, rendered once per size into an
image and cached (same approach as moum player's shadow module; kept separate, not imported)."""
from __future__ import annotations

from collections import OrderedDict

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter

_cache: OrderedDict[tuple, QImage] = OrderedDict()


def _box_blur(a, r: int, axis: int):
    import numpy as np          # imported here: numpy is slow to load and the splash must appear first

    if r <= 0:
        return a
    pad = [(0, 0), (0, 0)]
    pad[axis] = (r + 1, r)
    c = np.cumsum(np.pad(a, pad, mode="constant"), axis=axis, dtype=np.float64)
    n = a.shape[axis]
    hi = np.take(c, np.arange(2 * r + 1, 2 * r + 1 + n), axis=axis)
    lo = np.take(c, np.arange(0, n), axis=axis)
    return (hi - lo) / (2 * r + 1)


def shadow_image(w: float, h: float, radius: float, blur: float, rgba: tuple,
                 dpr: float = 1.0) -> tuple[QImage, float]:
    """Image of the shadow of a `w` x `h` rounded rect (logical px), plus the margin around the
    rect it covers. Draw it at (rect.x - margin, rect.y - margin + y_offset)."""
    import numpy as np          # imported here, not at module level (see _box_blur)

    key = (round(w, 1), round(h, 1), round(radius, 1), round(blur, 1), tuple(rgba), round(dpr, 3))
    img = _cache.get(key)
    margin = blur
    if img is not None:
        _cache.move_to_end(key)
        return img, margin
    s = max(0.25, min(1.0, 24.0 / max(1.0, blur))) * dpr      # work at a reduced scale: blur hides it
    W, H = int(np.ceil((w + 2 * margin) * s)) + 2, int(np.ceil((h + 2 * margin) * s)) + 2
    mask = QImage(W, H, QImage.Format.Format_Grayscale8)
    mask.fill(0)
    p = QPainter(mask)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(255, 255, 255))
    p.drawRoundedRect(QRectF(margin * s, margin * s, w * s, h * s), radius * s, radius * s)
    p.end()
    stride = mask.bytesPerLine()
    a = np.frombuffer(mask.constBits(), np.uint8, count=stride * H).reshape(H, stride)[:, :W].astype(np.float64) / 255
    sigma = blur / 2 * s                                    # CSS blur radius = 2 sigma
    r = max(0, int(round(sigma * 0.93)))                    # three box passes ~ gaussian
    for _ in range(3):
        a = _box_blur(a, r, 0)
        a = _box_blur(a, r, 1)
    red, green, blue, alpha = rgba
    out = np.zeros((H, W, 4), np.uint8)
    al = np.clip(a * alpha * 255, 0, 255)
    # premultiplied ARGB32 (little endian BGRA)
    out[..., 0] = (al * blue / 255).astype(np.uint8)
    out[..., 1] = (al * green / 255).astype(np.uint8)
    out[..., 2] = (al * red / 255).astype(np.uint8)
    out[..., 3] = al.astype(np.uint8)
    img = QImage(out.tobytes(), W, H, W * 4, QImage.Format.Format_ARGB32_Premultiplied).copy()
    img.setDevicePixelRatio(s)
    _cache[key] = img
    while len(_cache) > 16:
        _cache.popitem(last=False)
    return img, margin


def paint_shadow(p: QPainter, rect: QRectF, radius: float, spec: tuple) -> None:
    """Paint the shadow `spec` = (y offset, blur, (r, g, b, a)) of `rect` (logical px)."""
    y, blur, rgba = spec
    img, m = shadow_image(rect.width(), rect.height(), radius, blur, rgba, p.device().devicePixelRatioF())
    s = img.devicePixelRatio()
    p.drawImage(QRectF(rect.x() - m, rect.y() - m + y, img.width() / s, img.height() / s), img,
                QRectF(0, 0, img.width(), img.height()))
