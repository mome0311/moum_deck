"""Entry point: `python -m moum_deck.main` (also what run_moum_deck.bat / .command call)."""
from __future__ import annotations

import gc
import logging
import os
import sys


# How long a thread waits for the GIL before asking its holder to hand it over. The default
# (5 ms) lets any Python code running on the GUI thread keep the real-time audio callback
# waiting up to 5 ms - at 256 frames that is nearly a whole buffer - and the callback has to
# re-acquire the GIL after every numpy / scipy call that releases it. Measured on Windows
# (busy GUI thread, 4 numpy/scipy calls per callback): 5 ms -> ~12 ms, 2 ms -> ~6 ms,
# 1 ms -> ~4 ms, anything below 1 ms -> ~0.1 ms (the interpreter's timed wait is in whole
# milliseconds there, so a sub-millisecond value means "ask for the GIL at once").
GIL_SWITCH_INTERVAL_SEC = 0.0005


def apply_ui_scale() -> float:
    """Interface size from Settings > Appearance (ui_scale): Qt reads QT_SCALE_FACTOR only
    when the application object is created, so this runs before it (a change takes effect
    at the next start). A QT_SCALE_FACTOR already set in the environment wins."""
    from .config import AppSettings, normalize_ui_scale
    if os.environ.get("QT_SCALE_FACTOR"):
        return 1.0
    try:
        scale = normalize_ui_scale(AppSettings.load().ui_scale)
    except Exception:  # noqa: BLE001 - a broken settings file must not stop the start
        return 1.0
    if scale != 1.0:
        os.environ["QT_SCALE_FACTOR"] = f"{scale:g}"
    return scale


def main() -> int:
    sys.setswitchinterval(GIL_SWITCH_INTERVAL_SEC)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    from PySide6.QtWidgets import QApplication

    from .ui.app_icon import app_icon, set_windows_app_id
    apply_ui_scale()                     # before QApplication (QT_SCALE_FACTOR)
    set_windows_app_id()                 # before any window: the taskbar shows our icon
    app = QApplication(sys.argv)
    app.setApplicationName("moum deck")
    app.setWindowIcon(app_icon())        # title bar, taskbar, dialogs
    from .library.paths import settings_path
    from .ui import theme
    theme.load_fonts()   # bundled Inter Tight (offline)
    # start-up splash first: everything below (numpy / scipy / audio / library) takes a
    # few seconds; artwork is swappable in ui/splash/ (see ui/splash.py)
    from .ui.splash import Splash
    splash = Splash()
    splash.show()
    splash.set_status("Loading audio engine...")
    from .ui.main_window import MainWindow
    splash.set_status("Opening library...")
    if not settings_path().exists():
        # a fresh install follows the OS language once (Japanese -> "ja"); later it is the
        # user's choice in Settings > Appearance
        from .config import AppSettings
        from .ui.i18n import system_language
        first = AppSettings()
        first.ui_language = system_language()
        first.save()
    window = MainWindow(defer_warnings=True)
    splash.set_status("Starting...")
    # the v4 layout is designed for a full 1920x1080 screen
    window.showMaximized()
    from .ui.app_icon import set_window_relaunch_info
    set_window_relaunch_info(int(window.winId()))   # taskbar menu: "moum deck", not "Python"
    splash.finish_after_min_time(window)
    # the splash is gone: now show what went wrong while starting (audio device errors were
    # queued - a box behind the always-on-top splash looked like a hang), then the first-run
    # setup guide (only when onboarding_done is not set yet)
    from PySide6.QtCore import QTimer
    QTimer.singleShot(200, window.finish_startup)
    # everything built so far lives for the whole session: take it out of the cyclic
    # collector's sight so a full collection (which holds the GIL, and with it the audio
    # callback) has far fewer objects to walk
    gc.collect()
    gc.freeze()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
