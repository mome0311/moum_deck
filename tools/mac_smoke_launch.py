"""Start the real app (moum_deck.main.main) headless, pick an audio output, and quit.

Run from the repository root:

    venv/bin/python tools/mac_smoke_launch.py

- Qt runs offscreen (no window appears) unless QT_QPA_PLATFORM is already set.
- No sound: every audio stream is really opened on the device, but only zeros are sent.
- Settings live in a new temporary folder (or --data-dir); the real ones are untouched.
- Message boxes are printed instead of shown, so nothing waits for a click.
After the window is up it lists the Core Audio outputs, chooses the S2 MK3's interface
(or the first output) as the master output, checks that the stream opened, then closes
the window. Exit code 0 = launched, opened the output and quit cleanly.
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", type=Path, default=None)
    ap.add_argument("--seconds", type=float, default=4.0, help="how long the window stays up")
    args = ap.parse_args(argv)

    sys.stdout.reconfigure(line_buffering=True)
    os.environ["MOUM_DECK_APP_DATA_DIR"] = str(args.data_dir or Path(tempfile.mkdtemp(prefix="moum_deck_smoke_")))
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path[:0] = [str(REPO / "src"), str(REPO / "tests")]

    from silent_audio_plugin import _silence_sounddevice
    _silence_sounddevice()

    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QMessageBox

    for name in ("warning", "information", "critical", "question"):
        setattr(QMessageBox, name, staticmethod(
            lambda *a, _n=name, **k: print(f"[message box: {_n}] {a[1:3]}") or QMessageBox.Ok))

    result = {"ok": False}
    started = time.monotonic()

    def exercise():
        from moum_deck.config import ControllerConfig
        from moum_deck.ui.main_window import MainWindow
        from moum_deck.ui.settings_dialog import _output_devices

        windows = [w for w in QApplication.topLevelWidgets() if isinstance(w, MainWindow)]
        if not windows:
            print("NG: main window not found")
            QApplication.quit()
            return
        window = windows[0]
        print(f"main window up after {time.monotonic() - started:.1f} s")
        outputs = _output_devices()
        print("audio outputs:", outputs)
        chosen = next((d for d in outputs if "kontrol s2 mk3" in d[0].lower()), outputs[0] if outputs else None)
        if chosen is None:
            print("NG: no audio output device")
        else:
            connected = window.controller_manager.connected_controllers()
            print("controllers:", connected)
            cid = connected[0][0] if connected else "smoke:test"
            window.settings.controllers = [c for c in window.settings.controllers if c.controller_id != cid]
            window.settings.controllers.append(ControllerConfig(
                controller_id=cid, kind=connected[0][1] if connected else "midi",
                audio_device_name=chosen[0], audio_hostapi_name=chosen[1], is_master_output=True))
            opened = window._apply_output_settings()
            streams = dict(window.audio_engine._streams)
            print(f"selected {chosen}: opened={opened}, streams={list(streams)}")
            if opened and streams:
                time.sleep(0.3)
                active = all(s.active for s in streams.values())
                print(f"stream active: {active}")
                result["ok"] = active
        window.close()
        QApplication.quit()

    # main() creates the QApplication itself: hook the moment the window has finished
    # starting (a QTimer made before the QApplication exists never fires)
    from moum_deck.ui.main_window import MainWindow
    original_finish = MainWindow.finish_startup

    def finish_startup(self):
        original_finish(self)
        QTimer.singleShot(int(args.seconds * 1000), exercise)
    MainWindow.finish_startup = finish_startup

    from moum_deck.main import main as app_main
    code = app_main()
    print(f"app exited with code {code}")
    ok = result["ok"] and code == 0
    print("RESULT: OK" if ok else "RESULT: NG")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
