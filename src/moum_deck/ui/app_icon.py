"""The app icon (title bar, taskbar, dialogs, placeholder splash).

Source artwork: ui/icons/moum_icon.svg (copied from the design folder). The PNG sizes and
the multi-size Windows icon ui/icons/moum_deck.ico are rendered from it, drawn to fill the artwork's extent (margin: ICON_MARGIN in the tool); point the
packaging tool's exe / installer icon at moum_deck.ico. To update the icon, replace the
SVG and regenerate the PNGs and the .ico (same file names) with `python tools/render_app_icon.py`.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ICON_DIR = Path(__file__).parent / "icons"
ICO_PATH = ICON_DIR / "moum_deck.ico"
SIZES = (16, 24, 32, 48, 64, 128, 256, 512, 1024)
APP_ID = "moum.deck"
APP_NAME = "moum deck"


def app_icon():
    """QIcon with every rendered size (Qt picks the sharpest one per use)."""
    from PySide6.QtGui import QIcon

    icon = QIcon()
    for s in SIZES:
        png = ICON_DIR / f"moum_icon_{s}.png"
        if png.exists():
            icon.addFile(str(png))
    if icon.isNull():
        svg = ICON_DIR / "moum_icon.svg"
        if svg.exists():
            icon = QIcon(str(svg))
    return icon


def icon_pixmap(size: int):
    """The icon at `size` logical px (for drawing it, e.g. on the placeholder splash)."""
    return app_icon().pixmap(size, size)


def set_windows_app_id(app_id: str = APP_ID) -> None:
    """On Windows, give the process its own taskbar identity so the taskbar shows this
    icon (when run from source the taskbar would otherwise group it under python.exe)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
    except Exception:  # noqa: BLE001 - cosmetic only
        pass


# ---- taskbar jump list: "moum deck", not "Python" ------------------------------------------------
# moum deck runs inside (python|pythonw).exe, so the taskbar's right-click menu would offer
# "Python" with the Python icon to start it again. These window properties name the program
# to relaunch instead (Windows property keys System.AppUserModel.*).
_PKEY_FMTID = "{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}"
_PID_RELAUNCH_COMMAND, _PID_RELAUNCH_ICON, _PID_RELAUNCH_NAME, _PID_ID = 2, 3, 4, 5
_IID_IPROPERTYSTORE = "{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}"
_VT_LPWSTR = 31


def relaunch_command() -> str:
    """How to start moum deck again: the packaged / frozen executable, or the Python that runs
    us (its windowless pythonw.exe) with -m moum_deck.main."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    exe = Path(sys.executable)
    windowless = exe.with_name("pythonw.exe")
    if exe.name.lower() == "python.exe" and windowless.is_file():
        exe = windowless
    return f'"{exe}" -m moum_deck.main'


def set_window_relaunch_info(hwnd: int, app_id: str = APP_ID, name: str = APP_NAME) -> bool:
    """Give the window `hwnd` our identity, name, icon and relaunch command (Windows only).
    True when the properties were stored."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        return _store_window_properties(int(hwnd), {
            _PID_RELAUNCH_COMMAND: relaunch_command(),
            _PID_RELAUNCH_NAME: name,
            _PID_RELAUNCH_ICON: f"{os.fspath(ICO_PATH)},0",
            _PID_ID: app_id,          # last: the id ties the relaunch properties together
        })
    except Exception:  # noqa: BLE001 - cosmetic only, never stop the app
        return False


def read_window_property(hwnd: int, pid: int) -> str | None:
    """Read one System.AppUserModel.* string back from a window (tests / diagnostics)."""
    if sys.platform != "win32":
        return None
    import ctypes
    store, vtbl = _open_store(int(hwnd))
    try:
        key = _pkey(pid)
        pv = _PropVariant()
        get_value = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_PropertyKey),
                                       ctypes.POINTER(_PropVariant))(vtbl[5])
        if get_value(store, ctypes.byref(key), ctypes.byref(pv)) < 0 or pv.vt != _VT_LPWSTR:   # S_FALSE counts as success
            return None
        value = ctypes.wstring_at(pv.ptr)
        ctypes.windll.ole32.PropVariantClear(ctypes.byref(pv))
        return value
    finally:
        _release(store, vtbl)


def _com_types():
    import ctypes

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort), ("Data3", ctypes.c_ushort),
                    ("Data4", ctypes.c_ubyte * 8)]

    class PropertyKey(ctypes.Structure):
        _fields_ = [("fmtid", GUID), ("pid", ctypes.c_ulong)]

    class PropVariant(ctypes.Structure):
        _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort),
                    ("r3", ctypes.c_ushort), ("ptr", ctypes.c_void_p), ("pad", ctypes.c_void_p)]
    return GUID, PropertyKey, PropVariant


if sys.platform == "win32":
    _GUID, _PropertyKey, _PropVariant = _com_types()


def _guid(text: str):
    import ctypes
    g = _GUID()
    ctypes.oledll.ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(g))
    return g


def _pkey(pid: int):
    return _PropertyKey(_guid(_PKEY_FMTID), pid)


def _open_store(hwnd: int):
    import ctypes
    store = ctypes.c_void_p()
    iid = _guid(_IID_IPROPERTYSTORE)
    ctypes.oledll.shell32.SHGetPropertyStoreForWindow(ctypes.c_void_p(hwnd), ctypes.byref(iid), ctypes.byref(store))
    vtbl = ctypes.cast(ctypes.cast(store, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    return store, vtbl


def _release(store, vtbl):
    import ctypes
    ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])(store)


def _store_window_properties(hwnd: int, values: dict[int, str]) -> bool:
    import ctypes
    store, vtbl = _open_store(hwnd)
    try:
        set_value = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_PropertyKey),
                                       ctypes.POINTER(_PropVariant))(vtbl[6])
        commit = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(vtbl[7])
        ok = True
        for pid, text in values.items():
            buf = ctypes.create_unicode_buffer(text)       # SetValue copies it
            pv = _PropVariant(_VT_LPWSTR, 0, 0, 0, ctypes.cast(buf, ctypes.c_void_p), None)
            ok = set_value(store, ctypes.byref(_pkey(pid)), ctypes.byref(pv)) >= 0 and ok   # HRESULT: < 0 = error
        return commit(store) >= 0 and ok
    finally:
        _release(store, vtbl)
