"""The app icon is shipped in every size and as a multi-size Windows .ico."""
import struct

from moum_deck.ui import app_icon as ai


def test_icon_files_and_qicon(qapp):
    for s in ai.SIZES:
        assert (ai.ICON_DIR / f"moum_icon_{s}.png").exists()
    icon = ai.app_icon()
    assert not icon.isNull()
    assert icon.pixmap(32, 32).width() == 32


def test_ico_has_every_windows_size():
    data = ai.ICO_PATH.read_bytes()
    reserved, kind, count = struct.unpack("<HHH", data[:6])
    assert (reserved, kind) == (0, 1) and count == 7
    sizes = sorted((data[6 + 16 * i] or 256) for i in range(count))
    assert sizes == [16, 24, 32, 48, 64, 128, 256]
    for i in range(count):                       # each entry points at a PNG inside the file
        size, offset = struct.unpack("<II", data[6 + 16 * i + 8: 6 + 16 * i + 16])
        assert data[offset:offset + 8] == b"\x89PNG\r\n\x1a\n" and offset + size <= len(data)
