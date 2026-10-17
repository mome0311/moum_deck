"""Update announcement / download dialog and the MainWindow wiring (no network: the check and
the downloader are replaced; every modal question is answered by a monkeypatch)."""
import hashlib
import sys
import threading
import time

import pytest
from PySide6.QtWidgets import QMessageBox

from moum_deck import updater
from moum_deck.config import AppSettings
from moum_deck.ui import i18n
from moum_deck.ui.update_dialog import UpdateChecker, UpdateDialog

REPO = "owner/moum-deck"
MZ_DIGEST = "sha256:" + hashlib.sha256(b"MZ").hexdigest()


def _release(version="1.4.0"):
    return updater.Release(version, f"v{version}", f"moum deck {version}", "## What's new\n- **Faster** scans\n- [log](https://example.com)",
                           f"https://github.com/{REPO}/releases/tag/v{version}", "2026-10-01",
                           [updater.Asset("moum-deck-win-setup.exe", 2, f"https://github.com/{REPO}/releases/download/v/s.exe", MZ_DIGEST)])


@pytest.fixture(autouse=True)
def _pick_the_windows_installer(monkeypatch):
    """The release fixtures above carry a Windows installer only, so pick installers as on
    Windows whatever OS runs the tests (on macOS nothing would be found; the macOS update
    flow is covered by test_updater.py's explicit platform="darwin" cases)."""
    pick = updater.pick_installer_asset
    monkeypatch.setattr(updater, "pick_installer_asset",
                        lambda release, platform=None, machine=None: pick(release, platform or "win32", machine))


@pytest.fixture
def window(qtbot, monkeypatch):
    monkeypatch.setenv(updater.ENV_REPO, REPO)
    from moum_deck.ui.main_window import MainWindow
    w = MainWindow()
    qtbot.addWidget(w)
    yield w
    w.close()
    w.controller_manager.stop()
    w.usb_watcher.stop()
    w.audio_engine.close()
    w.library.close_all()


def _checker(window, result, record=None):
    def fake(repo, version):
        if record is not None:
            record.append((repo, version, threading.get_ident()))
        return result
    window._update_checker._check = fake


# ---- the dialog ------------------------------------------------------------------------------
def test_dialog_shows_the_notes_the_versions_and_the_four_choices(qtbot):
    d = UpdateDialog(_release(), "1.3.0", asset=_release().assets[0])
    qtbot.addWidget(d)
    d.show()
    assert "Faster" in d.notes.toPlainText() and "What's new" in d.notes.toPlainText()
    assert "1.4.0" in d.summary.text() and "1.3.0" in d.summary.text()
    assert [b.text() for b in (d.update_button, d.later_button, d.skip_button, d.view_button)] == \
        ["Update now", "Later", "Skip this version", "View on GitHub"]
    assert not d.isModal() and not d.no_installer_note.isVisibleTo(d)


def test_dialog_builds_in_japanese_with_nothing_untranslated(qtbot):
    i18n.set_language("ja")
    i18n.clear_missing()
    d = UpdateDialog(_release(), "1.3.0", asset=None)
    qtbot.addWidget(d)
    d.show()
    assert "アップデートしますか" in d.summary.text()
    assert d.no_installer_note.isVisibleTo(d)
    d._on_failed("sha256 mismatch")
    assert not [t for t in i18n.missing() if any(c.isalpha() for c in t)], i18n.missing()


def test_dialog_without_notes_says_so(qtbot):
    rel = _release()
    rel.notes = ""
    d = UpdateDialog(rel, "1.3.0", asset=rel.assets[0])
    qtbot.addWidget(d)
    assert "No release notes" in d.notes.toPlainText()


def test_no_installer_asset_opens_the_release_page(qtbot, monkeypatch):
    opened = []
    monkeypatch.setattr(UpdateDialog, "_open_browser", staticmethod(opened.append))
    d = UpdateDialog(_release(), "1.3.0", asset=None, downloader=lambda *a: pytest.fail("must not download"))
    qtbot.addWidget(d)
    d.start_update()
    assert opened == [_release().html_url] and d.current_page() == d.PAGE_ANNOUNCE


def test_links_open_only_http_and_https(qtbot, monkeypatch):
    from PySide6.QtCore import QUrl
    opened = []
    monkeypatch.setattr(UpdateDialog, "_open_browser", staticmethod(opened.append))
    d = UpdateDialog(_release(), "1.3.0", asset=None)
    qtbot.addWidget(d)
    d._open_link(QUrl("file:///C:/Windows/system32/calc.exe"))
    d._open_link(QUrl("https://example.com/x"))
    assert opened == ["https://example.com/x"]


def test_update_now_downloads_then_offers_install(qtbot, tmp_path):
    f = tmp_path / "setup.exe"
    f.write_bytes(b"MZ")
    seen_thread = []

    def downloader(asset, dest, progress, cancel):
        seen_thread.append(threading.get_ident())
        progress(500, 1000)
        progress(1000, 1000)
        return f

    installed = []
    d = UpdateDialog(_release(), "1.3.0", asset=_release().assets[0], downloader=downloader,
                     on_install=lambda p: installed.append(p) or True)
    qtbot.addWidget(d)
    d.show()
    d.start_update()
    qtbot.waitUntil(lambda: d.current_page() == d.PAGE_READY, timeout=3000)
    assert seen_thread[0] != threading.get_ident()          # off the GUI thread
    d.install_now()
    assert installed == [f]


def test_cancel_returns_to_the_announcement(qtbot):
    def downloader(asset, dest, progress, cancel):
        while not cancel():
            time.sleep(0.01)
        raise updater.DownloadCancelled()

    d = UpdateDialog(_release(), "1.3.0", asset=_release().assets[0], downloader=downloader)
    qtbot.addWidget(d)
    d.show()
    d.start_update()
    assert d.current_page() == d.PAGE_DOWNLOAD
    d.cancel_download()
    qtbot.waitUntil(lambda: d.current_page() == d.PAGE_ANNOUNCE, timeout=3000)
    assert d.cancel_button.isEnabled()


def test_a_failed_download_shows_the_error_page(qtbot):
    def downloader(asset, dest, progress, cancel):
        raise updater.UpdateError("sha256 mismatch")

    d = UpdateDialog(_release(), "1.3.0", asset=_release().assets[0], downloader=downloader)
    qtbot.addWidget(d)
    d.start_update()
    qtbot.waitUntil(lambda: d.current_page() == d.PAGE_ERROR, timeout=3000)
    assert "sha256 mismatch" in d.error_label.text() and "Nothing was installed" in d.error_label.text()


def test_update_now_asks_first_while_a_set_is_live(qtbot, monkeypatch):
    asked = []
    answers = iter([QMessageBox.No, QMessageBox.Yes])
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: asked.append(a[2]) or next(answers)))
    started = []

    def downloader(asset, dest, progress, cancel):
        started.append(1)
        return None

    d = UpdateDialog(_release(), "1.3.0", asset=_release().assets[0], downloader=downloader,
                     live_check=lambda: "A deck is playing.")
    qtbot.addWidget(d)
    d.start_update()                                  # "No": nothing happens
    assert d.current_page() == d.PAGE_ANNOUNCE and not started and "A deck is playing." in asked[0]
    d.start_update()                                  # "Yes": the download starts
    assert d.current_page() == d.PAGE_DOWNLOAD
    qtbot.waitUntil(lambda: bool(started), timeout=3000)


def test_install_asks_again_and_a_failed_launch_is_reported(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.No))
    installed = []
    d = UpdateDialog(_release(), "1.3.0", asset=_release().assets[0], live_check=lambda: "A recording is running.",
                     on_install=lambda p: installed.append(p) or True)
    qtbot.addWidget(d)
    d.installer_path = tmp_path / "setup.exe"
    d.installer_path.write_bytes(b"MZ")
    d.install_now()
    assert installed == []                                                       # refused: a recording runs
    d._live_check = None
    d._on_install = lambda p: False
    d.install_now()
    assert d.current_page() == d.PAGE_ERROR


def test_skip_reports_the_version(qtbot):
    skipped = []
    d = UpdateDialog(_release(), "1.3.0", asset=None, on_skip=skipped.append)
    qtbot.addWidget(d)
    d.show()
    d.skip_version()
    assert skipped == ["1.4.0"] and not d.isVisible()


# ---- the background check ------------------------------------------------------------------------
def test_the_check_runs_off_the_gui_thread_and_reports_on_it(qtbot):
    ran = []
    checker = UpdateChecker(check=lambda repo, v: ran.append(threading.get_ident()) or updater.CheckResult("current"))
    got = []
    checker.finished.connect(lambda r: got.append((r.status, threading.get_ident())))
    checker.start(REPO, "1.3.0")
    qtbot.waitUntil(lambda: bool(got), timeout=3000)
    assert ran[0] != threading.get_ident() and got[0] == ("current", threading.get_ident())


def test_a_crashing_check_becomes_an_error_result(qtbot):
    def boom(repo, v):
        raise RuntimeError("x")

    checker = UpdateChecker(check=boom)
    got = []
    checker.finished.connect(got.append)
    checker.start(REPO, "1.3.0")
    qtbot.waitUntil(lambda: bool(got), timeout=3000)
    assert got[0].status == "error"


# ---- MainWindow ---------------------------------------------------------------------------------
def test_startup_check_announces_only_a_newer_release(window, qtbot):
    record = []
    _checker(window, updater.CheckResult("update", _release()), record)
    assert window.start_update_check_if_due() is True
    qtbot.waitUntil(lambda: window._update_dialog is not None, timeout=3000)
    assert record[0][0] == REPO and record[0][2] != threading.get_ident()
    assert window._update_dialog.isVisible() and window.header.update_button.isVisibleTo(window.header)
    assert window._available_release.version == "1.4.0"
    assert window.settings.last_update_check > 0

    window2_result = updater.CheckResult("current", _release("1.3.0"))
    window._update_dialog.close()
    window._update_dialog = None
    window._available_release = None
    window.header.set_update_available(None)
    window.settings.last_update_check = 0.0
    _checker(window, window2_result)
    window.start_update_check_if_due()
    qtbot.waitUntil(lambda: window.settings.last_update_check > 0, timeout=3000)
    qtbot.wait(100)
    assert window._update_dialog is None and not window.header.update_button.isVisibleTo(window.header)


def test_startup_check_runs_on_every_start_and_can_be_turned_off(window, qtbot, monkeypatch):
    _checker(window, updater.CheckResult("current"))
    window.settings.last_update_check = time.time() - 60
    assert window.start_update_check_if_due() is True                      # checked a minute ago: still asks
    qtbot.waitUntil(lambda: not window._update_checker.running, timeout=3000)
    window.settings.check_updates = False
    assert window.start_update_check_if_due() is False                     # switched off
    window.settings.check_updates = True
    monkeypatch.setattr(updater, "UPDATE_REPO", "")
    monkeypatch.delenv(updater.ENV_REPO)
    assert window.start_update_check_if_due() is False                     # no repository configured


def test_a_failed_startup_check_is_silent_and_does_not_use_up_the_12_hours(window, qtbot, monkeypatch):
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: pytest.fail("no box at start-up")))
    _checker(window, updater.CheckResult("error", message="URLError"))
    window.settings.last_update_check = 0.0
    window.start_update_check_if_due()
    qtbot.waitUntil(lambda: not window._update_checker.running, timeout=3000)
    qtbot.wait(100)
    assert window.settings.last_update_check == 0.0 and window._update_dialog is None


def test_a_skipped_version_is_not_announced_but_a_newer_one_is(window, qtbot):
    window.settings.skipped_update_version = "1.4.0"
    window._on_update_result(updater.CheckResult("update", _release("1.4.0")))
    assert window._update_dialog is None and window._available_release is None
    window._on_update_result(updater.CheckResult("update", _release("1.5.0")))
    assert window._update_dialog is not None and window._update_dialog.release.version == "1.5.0"
    window._update_dialog.skip_version()
    assert window.settings.skipped_update_version == "1.5.0"
    assert AppSettings.load().skipped_update_version == "1.5.0"
    assert not window.header.update_button.isVisibleTo(window.header)


def test_manual_check_reports_every_outcome(window, qtbot, monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: shown.append(a[2])))
    for result, expected in ((updater.CheckResult("current"), "up to date"),
                             (updater.CheckResult("error", message="x"), "Could not reach GitHub")):
        _checker(window, result)
        window.check_for_updates_now()
        qtbot.waitUntil(lambda: len(shown) > 0, timeout=3000)
        assert expected in shown.pop()
    monkeypatch.delenv(updater.ENV_REPO)
    monkeypatch.setattr(updater, "UPDATE_REPO", "")
    window.check_for_updates_now()
    assert "not set up" in shown.pop()
    # a manual check shows even a version that was skipped
    monkeypatch.setenv(updater.ENV_REPO, REPO)
    window.settings.skipped_update_version = "1.4.0"
    _checker(window, updater.CheckResult("update", _release("1.4.0")))
    window.check_for_updates_now()
    qtbot.waitUntil(lambda: window._update_dialog is not None, timeout=3000)


def test_help_menu_has_check_for_updates(window):
    # keep the action list referenced: with PySide6 6.9 (macOS 12) the menu wrapper dies with it
    actions = window.menuBar().actions()
    help_menu = [a for a in actions if a.text() == "&Help"][0].menu()
    assert "Check for updates..." in [a.text() for a in help_menu.actions()]


def test_live_reason_follows_playing_and_recording(window, monkeypatch):
    assert window._live_reason() is None
    deck = next(iter(window.audio_engine.mixer.decks.values()))
    deck.playing = True
    assert "playing" in window._live_reason()
    deck.playing = False
    monkeypatch.setattr(type(window.audio_engine.recorder), "is_recording", property(lambda self: True))
    assert "recording" in window._live_reason()


def test_install_saves_settings_launches_and_quits(window, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(updater, "launch_installer",
                        lambda p, d="", relaunch=None: calls.append(("launch", p)) or True)
    monkeypatch.setattr(window, "_quit_for_update", lambda: calls.append(("quit",)))
    window.settings.skipped_update_version = "0.0.1"
    from PySide6.QtCore import QTimer
    monkeypatch.setattr(QTimer, "singleShot", staticmethod(lambda ms, fn: fn()))
    assert window._install_update(tmp_path / "setup.exe") is True
    assert calls == [("launch", tmp_path / "setup.exe"), ("quit",)]
    assert AppSettings.load().skipped_update_version == "0.0.1"          # saved before the installer ran
    monkeypatch.setattr(updater, "launch_installer", lambda p, d="", relaunch=None: False)
    assert window._install_update(tmp_path / "setup.exe") is False       # failed: the app stays open


def test_settings_page_has_the_updates_tile_and_it_saves(window, qtbot):
    window._open_settings_dialog()
    page = window.settings_page
    page._show_section(3)
    seg = page.update_check_segment
    assert seg.current() == "on"
    seg._clicked("off")
    assert window.settings.check_updates is False and AppSettings.load().check_updates is False
    asked = []
    window.check_for_updates_now = lambda: asked.append(1)
    page.check_updates_now_requested.emit()
    window._on_check_updates_changed(True)
    assert AppSettings.load().check_updates is True


def test_update_settings_persist_and_old_files_get_defaults():
    s = AppSettings()
    assert s.check_updates is True and s.last_update_check == 0.0 and s.skipped_update_version == ""
    s.check_updates, s.last_update_check, s.skipped_update_version = False, 123.5, "1.4.0"
    s.save()
    loaded = AppSettings.load()
    assert (loaded.check_updates, loaded.last_update_check, loaded.skipped_update_version) == (False, 123.5, "1.4.0")


def test_closing_the_dialog_mid_download_cancels_it(qtbot):
    def downloader(asset, dest, progress, cancel):
        while not cancel():
            time.sleep(0.01)
        raise updater.DownloadCancelled()

    d = UpdateDialog(_release(), "1.3.0", asset=_release().assets[0], downloader=downloader)
    qtbot.addWidget(d)
    d.show()
    d.start_update()
    d.close()
    d._thread.join(3)
    assert not d._thread.is_alive() and d.current_page() == d.PAGE_ANNOUNCE


# ---- security review regressions -------------------------------------------------------------------
def _blocking_downloader(release_event):
    def downloader(asset, dest, progress, cancel):
        while not cancel() and not release_event.is_set():
            time.sleep(0.01)
        raise updater.DownloadCancelled()
    return downloader


def test_a_new_check_does_not_replace_a_dialog_that_is_downloading(window, qtbot):
    stop = threading.Event()
    window._on_update_result(updater.CheckResult("update", _release("1.4.0")))
    dlg = window._update_dialog
    dlg._downloader = _blocking_downloader(stop)
    dlg.start_update()
    assert dlg.busy()
    window._on_update_result(updater.CheckResult("update", _release("1.4.0")))      # Help > Check again
    window._on_update_result(updater.CheckResult("update", _release("1.5.0")))
    assert window._update_dialog is dlg and dlg.current_page() == dlg.PAGE_DOWNLOAD and not dlg._cancel.is_set()
    dlg.cancel_download()
    qtbot.waitUntil(lambda: dlg.current_page() == dlg.PAGE_ANNOUNCE, timeout=3000)
    # once idle, the same version keeps the dialog, a newer one replaces it (cancelling the old one)
    window._on_update_result(updater.CheckResult("update", _release("1.4.0")))
    assert window._update_dialog is dlg
    window._on_update_result(updater.CheckResult("update", _release("1.5.0")))
    assert window._update_dialog is not dlg and window._update_dialog.release.version == "1.5.0" and dlg._cancel.is_set()


def test_an_installer_without_a_published_checksum_is_not_downloaded(qtbot, monkeypatch):
    opened = []
    monkeypatch.setattr(UpdateDialog, "_open_browser", staticmethod(opened.append))
    rel = _release()
    rel.assets[0].digest = ""
    d = UpdateDialog(rel, "1.3.0", downloader=lambda *a: pytest.fail("must not download"))
    qtbot.addWidget(d)
    d.show()
    assert not d.can_auto_install() and d.no_installer_note.isVisibleTo(d) and "checksum" in d.no_installer_note.text()
    d.start_update()
    assert opened == [rel.html_url] and d.current_page() == d.PAGE_ANNOUNCE


def test_a_tampered_installer_is_not_launched(qtbot, tmp_path):
    installed = []
    d = UpdateDialog(_release(), "1.3.0", on_install=lambda p: installed.append(p) or True)
    qtbot.addWidget(d)
    f = tmp_path / "setup.exe"
    f.write_bytes(b"MZ-changed-after-download")
    d.installer_path = f
    d.install_now()
    assert installed == [] and d.current_page() == d.PAGE_ERROR


def test_escape_cancels_a_download_and_update_now_waits_for_the_worker(qtbot):
    stop = threading.Event()
    d = UpdateDialog(_release(), "1.3.0", downloader=_blocking_downloader(stop))
    qtbot.addWidget(d)
    d.show()
    d.start_update()
    d.reject()                                                   # what Esc does
    assert d._cancel.is_set() and d.current_page() == d.PAGE_ANNOUNCE
    d._thread.join(3)
    qtbot.waitUntil(lambda: d.update_button.isEnabled(), timeout=3000)   # re-enabled once the worker stopped


def test_update_now_is_disabled_while_a_cancelled_worker_winds_down(qtbot):
    release = threading.Event()

    def slow(asset, dest, progress, cancel):
        release.wait(3)                                          # ignores cancel for a while
        raise updater.DownloadCancelled()

    d = UpdateDialog(_release(), "1.3.0", downloader=slow)
    qtbot.addWidget(d)
    d.show()
    d.start_update()
    d.close()
    assert not d.update_button.isEnabled()
    d.start_update()                                             # no second worker starts
    assert d.current_page() == d.PAGE_ANNOUNCE
    release.set()
    qtbot.waitUntil(lambda: d.update_button.isEnabled(), timeout=3000)


def test_repository_not_found_is_silent_at_startup_and_reported_manually(window, qtbot, monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: shown.append(a[2])))
    _checker(window, updater.CheckResult("not_found", message="HTTP 404"))
    window.settings.last_update_check = 0.0
    window.start_update_check_if_due()
    qtbot.waitUntil(lambda: not window._update_checker.running, timeout=3000)
    qtbot.wait(100)
    assert shown == [] and window.settings.last_update_check == 0.0 and window._update_dialog is None
    window.check_for_updates_now()
    qtbot.waitUntil(lambda: len(shown) > 0, timeout=3000)
    assert "No release was found" in shown[0] and "up to date" not in shown[0]
    assert window.settings.last_update_check == 0.0


# ---- in-app update (DEC-97) ----------------------------------------------------------------------
def test_the_shipped_build_checks_the_projects_releases():
    assert updater.UPDATE_REPO == "mome0311/moum_deck"


def test_the_announcement_asks_whether_to_update(qtbot):
    d = UpdateDialog(_release(), "1.3.0", asset=_release().assets[0])
    qtbot.addWidget(d)
    assert d.summary.text().endswith("Update now?")
    i18n.set_language("ja")
    d2 = UpdateDialog(_release(), "1.3.0", asset=_release().assets[0])
    qtbot.addWidget(d2)
    assert "アップデートしますか" in d2.summary.text()


def _inno(tmp_path):
    f = tmp_path / "moum_deck-1.4.0-Setup.exe"
    f.write_bytes(b"MZ" + b"\0" * 64 + b"Inno Setup Setup Data (6.4.0)" + b"\0" * 16)
    return f


def test_a_silent_installer_is_installed_right_after_the_download(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "win32")
    f = _inno(tmp_path)
    installed = []
    d = UpdateDialog(_release(), "1.3.0", asset=_release().assets[0], downloader=lambda *a: f,
                     on_install=lambda p: installed.append(p) or True, auto_install=True)
    monkeypatch.setattr(updater, "verify_file", lambda p, digest: True)
    qtbot.addWidget(d)
    d.start_update()
    qtbot.waitUntil(lambda: d.current_page() == d.PAGE_READY, timeout=3000)
    assert d.silent and d.install_button.text() == "Restart and update"
    assert "start again by itself" in d.ready_label.text()
    qtbot.waitUntil(lambda: installed == [f], timeout=3000)          # no extra click


def test_no_automatic_install_while_a_deck_plays(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    f = _inno(tmp_path)
    installed = []
    d = UpdateDialog(_release(), "1.3.0", asset=_release().assets[0], downloader=lambda *a: f,
                     on_install=lambda p: installed.append(p) or True, auto_install=True,
                     live_check=lambda: "A deck is playing.")
    qtbot.addWidget(d)
    d.start_update()                                    # "Yes" to the live question
    qtbot.waitUntil(lambda: d.current_page() == d.PAGE_READY, timeout=3000)
    qtbot.wait(1200)
    assert installed == [] and d.current_page() == d.PAGE_READY      # waits for "Restart and update"


def test_a_plain_installer_keeps_the_manual_step(qtbot, monkeypatch, tmp_path):
    f = tmp_path / "setup.exe"
    f.write_bytes(b"MZ")
    installed = []
    d = UpdateDialog(_release(), "1.3.0", asset=_release().assets[0], downloader=lambda *a: f,
                     on_install=lambda p: installed.append(p) or True, auto_install=True)
    qtbot.addWidget(d)
    d.start_update()
    qtbot.waitUntil(lambda: d.current_page() == d.PAGE_READY, timeout=3000)
    qtbot.wait(1200)
    assert installed == [] and not d.silent and d.install_button.text() == "Close moum deck and install"


def test_install_remembers_the_version_and_the_next_start_reports_it(window, qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(updater, "launch_installer", lambda p, d="", relaunch=None: True)
    monkeypatch.setattr(window, "_quit_for_update", lambda: None)
    window._available_release = _release("9.9.9")
    window._show_update_dialog()
    assert window._install_update(tmp_path / "setup.exe") is True
    assert AppSettings.load().pending_update_version == "9.9.9"
    _checker(window, updater.CheckResult("current"))
    shown = []
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: shown.append(a[2])))
    window.start_update_check_if_due()                  # still the old version: it did not take
    assert shown and "did not finish" in shown[0]
    assert AppSettings.load().pending_update_version == ""
    window.settings.pending_update_version = window._app_version()
    window.start_update_check_if_due()                  # now running the new one
    assert "Updated to moum deck" in window.statusBar().currentMessage()
    assert window.settings.pending_update_version == ""


def test_startup_announcement_waits_for_the_splash_and_the_main_window(window, qtbot):
    """The pop-up never comes up during / in front of the splash: it waits until the splash
    has closed and the main window has been up for UPDATE_POPUP_DELAY_SEC."""
    from moum_deck.ui.splash import Splash
    splash = Splash()
    splash.show()
    window._startup_done = False
    _checker(window, updater.CheckResult("update", _release()))
    window.start_update_check_if_due()
    qtbot.waitUntil(lambda: window._available_release is not None, timeout=3000)
    qtbot.wait(700)
    assert window._update_dialog is None                       # still starting: nothing yet
    splash.close()
    window.finish_startup()
    qtbot.wait(500)
    assert window._update_dialog is None                       # window just came up: give it a moment
    qtbot.waitUntil(lambda: window._update_dialog is not None and window._update_dialog.isVisible(), timeout=4000)


def test_a_manual_check_shows_at_once(window, qtbot):
    window._startup_done_at = time.monotonic()
    _checker(window, updater.CheckResult("update", _release()))
    window.check_for_updates_now()
    qtbot.waitUntil(lambda: window._update_dialog is not None and window._update_dialog.isVisible(), timeout=1000)


def test_manual_check_explains_the_github_rate_limit(window, qtbot, monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: shown.append(a[2])))
    when = time.time() + 1800
    _checker(window, updater.CheckResult("error", message="HTTP 403", rate_limited=True, retry_at=when))
    window.check_for_updates_now()
    qtbot.waitUntil(lambda: bool(shown), timeout=3000)
    assert "60" in shown[0] and time.strftime("%H:%M", time.localtime(when)) in shown[0]
    assert "internet connection" not in shown[0]
