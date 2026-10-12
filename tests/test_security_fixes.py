"""Security review fixes (DEC-108): CSV formula injection, ffmpeg protocol confusion, SQL column
names, USB paths leaving the drive, temp-folder files with fixed names, and the installer's
hash checked again right before the silent install."""
import base64
import csv
from pathlib import Path

import pytest

from moum_deck import updater
from moum_deck.audio import decode
from moum_deck.library import paths
from moum_deck.library.db import LibraryStore
from moum_deck.library.export import export_tracks_csv
from moum_deck.library.models import Track


# ---- CSV export --------------------------------------------------------------------------------
def test_csv_cells_that_would_run_as_formulas_stay_text(tmp_path):
    evil = [Track(id=1, rel_path="a.mp3", title='=HYPERLINK("http://x","click")', artist="+1+1", album="-2",
                  genre="@SUM(A1)"), Track(id=2, rel_path="b.mp3", title="Normal - Title", artist="DJ =")]
    out = tmp_path / "lib.csv"
    export_tracks_csv(evil, out)
    rows = list(csv.reader(out.open(encoding="utf-8")))
    assert rows[1][:4] == ["'=HYPERLINK(\"http://x\",\"click\")", "'+1+1", "'-2", "'@SUM(A1)"]
    assert rows[2][:2] == ["Normal - Title", "DJ ="]                # only a leading formula char


# ---- ffmpeg ------------------------------------------------------------------------------------
def test_ffmpeg_always_reads_a_local_file(monkeypatch, tmp_path):
    seen = []

    class _Done:
        stdout = b"\0" * 32
    monkeypatch.setattr(decode, "ffmpeg_available", lambda: True)
    monkeypatch.setattr(decode.subprocess, "run", lambda cmd, **kw: seen.append(cmd) or _Done())
    try:
        decode._decode_via_ffmpeg(tmp_path / "concat:evil.m4a", 44100)
    except Exception:  # noqa: BLE001 - only the command line matters here
        pass
    cmd = seen[0]
    assert cmd[cmd.index("-i") + 1].startswith("file:") and "-nostdin" in cmd


# ---- SQL ----------------------------------------------------------------------------------------
def test_update_track_fields_accepts_only_real_columns(tmp_path):
    store = LibraryStore(tmp_path / "lib.db")
    try:
        tid = store.upsert_track(Track(id=None, rel_path=str(tmp_path / "x.mp3"), title="x"))
        store.update_track_fields(tid, genre="House", rating=3)
        assert store.get_track(tid).genre == "House"
        with pytest.raises(ValueError):
            store.update_track_fields(tid, **{"genre = 'x', title": "y"})
        with pytest.raises(ValueError):
            store.update_track_fields(tid, id=99)
    finally:
        store.close()


# ---- USB tracks stay on the drive ---------------------------------------------------------------
def test_usb_paths_cannot_leave_the_drive(tmp_path):
    drive = tmp_path / "USB"
    (drive / "Music").mkdir(parents=True)
    ok = paths.track_file_path(drive, "Music/a.mp3")
    assert ok == drive / "Music" / "a.mp3"
    for bad in ("../secret.txt", "Music/../../secret.txt", str(tmp_path / "secret.txt")):
        p = paths.track_file_path(drive, bad)
        assert drive in p.parents and not p.exists() and "outside-drive" in p.name
    local = tmp_path / "anywhere" / "b.mp3"
    assert paths.track_file_path(None, str(local)) == local            # the local store: absolute paths


def test_resolved_usb_track_uses_the_guard(tmp_path):
    from moum_deck.library.manager import ResolvedTrack
    drive = tmp_path / "USB"
    drive.mkdir()
    r = ResolvedTrack("E:", None, drive, Track(id=1, rel_path="../../Windows/win.ini"))
    assert "outside-drive" in r.abs_path.name


# ---- files with fixed names in the temp folder ---------------------------------------------------
def test_stylesheet_icons_live_in_app_data():
    from moum_deck.ui import theme
    url = theme._icon_url("check", "#123456")
    assert url and Path(url).parent == paths.app_data_dir() / "ui_icons"


def test_app_data_fallback_is_private_and_stable(monkeypatch, tmp_path):
    blocked = tmp_path / "file_not_dir"
    blocked.write_text("x")
    monkeypatch.delenv("MOUM_DECK_APP_DATA_DIR", raising=False)
    monkeypatch.setattr(paths, "_default_app_data_dir", lambda: blocked / "moum_deck")
    monkeypatch.setattr(paths, "_FALLBACK_DIR", None)
    a = paths._fallback_dir()
    assert a.is_dir() and a.name.startswith("moum_deck_fallback_") and a.name != "moum_deck_fallback"
    assert paths._fallback_dir() == a                                   # one folder per session


# ---- the installer is checked again right before it runs ----------------------------------------
def test_silent_update_runs_only_the_verified_installer(tmp_path):
    inst = tmp_path / "setup.exe"
    digest = "sha256:" + "ab" * 32
    script = updater.silent_update_script(inst, 7, None, None, digest)
    assert "Get-FileHash -Algorithm SHA256" in script and ("AB" * 32) in script
    gate = script.index("Get-FileHash")
    assert script.index("Start-Process") > gate                         # nothing runs before the check


def test_launch_installer_passes_the_digest_to_the_helper(tmp_path, monkeypatch):
    import hashlib
    f = tmp_path / "moum_deck-2.0.1-Setup.exe"
    body = b"MZ" + b"\0" * 64 + b"Inno Setup Setup Data (6.4.0)"
    f.write_bytes(body)
    digest = "sha256:" + hashlib.sha256(body).hexdigest()
    monkeypatch.setattr(updater.sys, "platform", "win32")
    popen = []
    monkeypatch.setattr(updater.subprocess, "Popen", lambda cmd, **kw: popen.append(cmd))
    assert updater.launch_installer(f, digest) is True
    script = base64.b64decode(popen[0][-1]).decode("utf-16-le")
    assert hashlib.sha256(body).hexdigest().upper() in script and "Get-FileHash" in script
