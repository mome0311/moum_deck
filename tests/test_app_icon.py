"""The app icon is shipped in every size and as a multi-size Windows .ico."""
import struct

from moum_deck.ui import app_icon as ai


def test_icon_files_and_qicon(qapp):
    for s in ai.SIZES:
        assert (ai.ICON_DIR / f"moum_icon_{s}.png").exists()
    icon = ai.app_icon()
    assert not icon.isNull()
    assert icon.pixmap(32, 32).width() == 32


def test_png_artwork_fills_the_image(qapp):
    """The 256px PNG's opaque area spans (almost) the whole image, like moum player's icon."""
    from PySide6.QtGui import QImage
    img = QImage(str(ai.ICON_DIR / "moum_icon_256.png")).convertToFormat(QImage.Format.Format_RGBA8888)
    w, h = img.width(), img.height()
    alpha = bytes(img.constBits())[3::4]
    cols = [x for x in range(w) if any(alpha[y * w + x] > 8 for y in range(h))]
    rows = [y for y in range(h) if any(alpha[y * w + x] > 8 for x in range(w))]
    assert (cols[-1] - cols[0] + 1) / w >= 0.97
    assert (rows[-1] - rows[0] + 1) / h >= 0.97


def test_ico_has_every_windows_size():
    data = ai.ICO_PATH.read_bytes()
    reserved, kind, count = struct.unpack("<HHH", data[:6])
    assert (reserved, kind) == (0, 1) and count == 7
    sizes = sorted((data[6 + 16 * i] or 256) for i in range(count))
    assert sizes == [16, 24, 32, 48, 64, 128, 256]
    for i in range(count):                       # each entry points at a PNG inside the file
        size, offset = struct.unpack("<II", data[6 + 16 * i + 8: 6 + 16 * i + 16])
        assert data[offset:offset + 8] == b"\x89PNG\r\n\x1a\n" and offset + size <= len(data)


def test_relaunch_command_runs_moum_deck_not_bare_python(monkeypatch, tmp_path):
    import sys
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert ai.relaunch_command().endswith("-m moum_deck.main")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert ai.relaunch_command() == f'"{sys.executable}"'


def test_taskbar_relaunch_properties_on_a_real_window(qapp):
    """Windows only: the taskbar's right-click menu offers "moum deck" with our icon."""
    import sys
    import pytest
    if sys.platform != "win32":
        pytest.skip("Windows taskbar only")
    import ctypes
    user32 = ctypes.windll.user32
    user32.CreateWindowExW.restype = ctypes.c_void_p
    user32.CreateWindowExW.argtypes = [ctypes.c_ulong, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_ulong,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                       ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    hwnd = user32.CreateWindowExW(0, "STATIC", "moum test", 0, 0, 0, 10, 10, None, None, None, None)
    assert hwnd                                   # a real (hidden) top-level window
    assert ai.set_window_relaunch_info(hwnd) is True
    assert ai.read_window_property(hwnd, ai._PID_RELAUNCH_NAME) == "moum deck"
    assert ai.read_window_property(hwnd, ai._PID_ID) == "moum.deck"
    assert ai.read_window_property(hwnd, ai._PID_RELAUNCH_ICON).endswith("moum_deck.ico,0")
    assert "moum_deck.main" in ai.read_window_property(hwnd, ai._PID_RELAUNCH_COMMAND)
    user32.DestroyWindow.argtypes = [ctypes.c_void_p]
    user32.DestroyWindow(hwnd)
    assert ai.set_window_relaunch_info(0) is False
