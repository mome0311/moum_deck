"""Release version check (U-06 carried over, DEC-107), release-note clean-up, and where user
data lives. The installed app (mome_packager) is started directly by the bundled pythonw.exe
and updates through updater.py alone: Setup.exe /SILENT restarts moum deck by itself."""
import os

import pytest

from moum_deck import __version__, release_check, updater


def test_version_is_in_the_form_releases_are_compared():
    assert updater.release_version_problem(__version__) is None, "__version__ must be X.Y.Z"


def test_version_matches_the_release_being_packaged():
    """Before packaging: MOUM_DECK_RELEASE_VERSION=<the version typed into mome_packager>
    makes this fail when __version__ was not bumped (or run python -m moum_deck.release_check X.Y.Z)."""
    expected = os.environ.get("MOUM_DECK_RELEASE_VERSION")
    if not expected:
        pytest.skip("set MOUM_DECK_RELEASE_VERSION to the version being packaged")
    assert updater.release_version_problem(__version__, expected) is None


def test_release_version_problem_and_cli(capsys):
    assert updater.release_version_problem("2.0.0", "v2.0.0") is None
    assert "2.0.1" in updater.release_version_problem("2.0.0", "2.0.1")
    assert updater.release_version_problem("2.0", None)
    assert updater.release_version_problem("2.0.0b1", None)
    assert release_check.main([__version__]) == 0
    assert release_check.main(["0.0.1"]) == 1 and "NG" in capsys.readouterr().out


def test_hidden_packaging_comments_are_not_shown_in_the_notes(qtbot):
    from moum_deck.ui.update_dialog import UpdateDialog
    notes = "Fixed things.\n\n<!-- sha256:ff -->\n<!-- update-sha256:abc -->"
    assert updater.strip_hidden_notes(notes) == "Fixed things."
    rel = updater.Release("9.9.9", "v9.9.9", "n", notes, "https://github.com/x/y", "", [])
    d = UpdateDialog(rel, "1.0.0", asset=None)
    qtbot.addWidget(d)
    text = d.notes.toPlainText()
    assert "Fixed things." in text and "sha256" not in text


def test_the_installed_app_leaves_the_restart_to_the_installer(monkeypatch):
    """Packaged: pythonw.exe runs moum deck from source (not frozen) and Setup.exe /SILENT starts
    the app again itself - so the update helper must not start a second copy."""
    monkeypatch.delattr(updater.sys, "frozen", raising=False)
    assert updater.relaunch_target() is None
    assert "/SILENT" in updater.INNO_SILENT_ARGS


def test_user_data_lives_outside_the_install_folder():
    from moum_deck.library import paths
    import moum_deck
    pkg = os.path.dirname(moum_deck.__file__)
    for p in (paths.settings_path(), paths.local_library_db_path(), paths.analysis_cache_dir(),
              paths.update_check_cache_path()):
        assert not str(p).startswith(pkg)
    src = open(os.path.join(pkg, "ui", "main_window.py"), encoding="utf-8").read()
    assert '"moum_deck_library.csv", filter' not in src         # save dialogs start in the home folder
