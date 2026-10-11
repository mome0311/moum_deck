import os
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(autouse=True)
def _isolate_app_data_dir(tmp_path, monkeypatch):
    """`library.paths.app_data_dir()` (and everything built on it: settings.json,
    local_library.db, the analysis cache) otherwise resolves to the real, shared
    per-user app data directory - the same one the actually-installed app reads and
    writes. Without this, MainWindow() in a test reads and can write the developer's
    own real settings/library, and - discovered the hard way - a real saved output
    device in that real settings.json makes AudioEngine try to open a real hardware
    stream during a headless test run, hanging it indefinitely (see DEC-14)."""
    from moum_deck.library import paths

    def _fake_app_data_dir():
        d = tmp_path / "moum_deck_appdata"
        d.mkdir(parents=True, exist_ok=True)
        return d

    monkeypatch.setattr(paths, "app_data_dir", _fake_app_data_dir)


@pytest.fixture(autouse=True)
def _english_ui():
    """The UI language is a process-wide setting (ui/i18n.py): every test starts and ends in
    English, whatever an earlier test switched to."""
    from moum_deck.ui import i18n

    i18n.set_language("en")
    i18n.clear_missing()
    yield
    i18n.set_language("en")
