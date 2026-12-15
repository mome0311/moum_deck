"""UI localisation (ui/i18n.py): tr() lookup / placeholders / fallback, the saved language,
live switching of the main window and Settings, dictionary coverage of every wrapped text, and
a scan for user-facing strings that were left unwrapped. Offscreen (no Japanese font there -
the screenshots are rendered separately with the real platform plugin)."""
import ast
import json
import re
from pathlib import Path

import pytest
from PySide6.QtCore import Qt

from moum_deck.config import AppSettings
from moum_deck.library import paths
from moum_deck.ui import i18n
from moum_deck.ui.i18n import tr, trn
from moum_deck.ui.i18n_ja import JA

UI_DIR = Path(__file__).resolve().parent.parent / "src" / "moum_deck" / "ui"
SRC_DIR = UI_DIR.parent


# ---- tr() ---------------------------------------------------------------------------------------
def test_english_is_the_source_text():
    assert tr("Scan folder...") == "Scan folder..."
    assert tr("Added {n} tracks", n=3) == "Added 3 tracks"
    assert i18n.language() == "en"


def test_japanese_lookup_placeholders_and_fallback():
    i18n.set_language("ja")
    # menus, headings, settings and buttons are Japanese; the names a DJ reads off the hardware stay English
    assert tr("Settings") == "設定"
    assert tr("Scan folder...") == "フォルダーをスキャン..."
    assert tr("SYNC") == "SYNC" and tr("KEY LOCK") == "KEY LOCK" and tr("HOT CUE") == "HOT CUE"
    assert tr("Waveform: {n} beats", n=16) == "波形: 16拍"
    assert tr('Added "{title}" to "{name}"', title="A", name="B") == "「A」を「B」に追加しました"
    assert tr("Changing the sample rate takes effect after a restart.") !=         "Changing the sample rate takes effect after a restart."
    # no entry: the English text, formatted - never an error
    assert tr("Totally new sentence {x}.", x=1) == "Totally new sentence 1."
    assert "Totally new sentence {x}." in i18n.missing()
    # placeholders that do not match do not raise either
    assert tr("Settings", nothing=1) == "設定"


def test_plural_helper_and_unknown_language():
    assert trn("{n} track", "{n} tracks", 1) == "1 track"
    assert trn("{n} track", "{n} tracks", 2) == "2 tracks"
    i18n.set_language("ja")
    assert trn("{n} track", "{n} tracks", 5) == "5曲"
    assert trn("{n} track will be removed from the moum deck library.",
               "{n} tracks will be removed from the moum deck library.", 5).count("5曲") == 1
    assert i18n.normalize("fr") == "en" and i18n.normalize("ja") == "ja"
    assert i18n.set_language("fr") is True and i18n.language() == "en"      # unknown -> English
    assert i18n.set_language("en") is False                                 # nothing changed


def test_tr_result_remembers_its_source():
    t = tr("Remove")
    assert isinstance(t, str) and t.src == "Remove" and t.kw == {}
    i18n.set_language("ja")
    assert tr("Remove") == "削除" and tr("Remove").src == "Remove"
    t = tr("No controllers connected.")
    assert t != "No controllers connected." and t.src == "No controllers connected."


def test_system_language_follows_the_os_locale(monkeypatch):
    from PySide6.QtCore import QLocale
    monkeypatch.setattr(QLocale, "system", staticmethod(lambda: QLocale(QLocale.Language.Japanese)))
    assert i18n.system_language() == "ja"
    monkeypatch.setattr(QLocale, "system", staticmethod(lambda: QLocale(QLocale.Language.English)))
    assert i18n.system_language() == "en"


# ---- the saved language -----------------------------------------------------------------------
def test_language_is_saved_and_old_files_stay_english():
    assert AppSettings().ui_language == "en"
    s = AppSettings()
    s.ui_language = "ja"
    s.save()
    assert AppSettings.load().ui_language == "ja"
    # a settings file written before the key existed, or with junk in it: English
    path = paths.settings_path()
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["ui_language"]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert AppSettings.load().ui_language == "en"
    data["ui_language"] = "klingon"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert AppSettings.load().ui_language == "en"


def test_first_launch_takes_the_os_language_once(monkeypatch, tmp_path):
    """main.py: only a missing settings file is seeded from the OS language."""
    from moum_deck.ui import i18n as mod
    monkeypatch.setattr(mod, "system_language", lambda: "ja")
    assert not paths.settings_path().exists()
    first = AppSettings()
    first.ui_language = mod.system_language()
    first.save()
    assert AppSettings.load().ui_language == "ja"


# ---- dictionary coverage ----------------------------------------------------------------------
def _wrapped_keys() -> dict[str, str]:
    keys = {}
    for f in sorted(SRC_DIR.rglob("*.py")):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
                if name in ("tr", "trn") and node.args:
                    for a in node.args[:2 if name == "trn" else 1]:
                        if isinstance(a, ast.Constant) and isinstance(a.value, str):
                            keys.setdefault(a.value, f.name)
    return keys


def test_every_wrapped_text_has_a_japanese_translation():
    missing = [(f, k) for k, f in _wrapped_keys().items() if k not in JA and re.search(r"[A-Za-z]{2}", k)]
    assert not missing, missing


def test_translations_keep_their_placeholders():
    for en, ja in JA.items():
        assert sorted(re.findall(r"\{\w+\}", en)) == sorted(re.findall(r"\{\w+\}", ja)), en


def test_texts_that_reach_tr_through_a_variable_are_translated_too():
    from moum_deck.controllers import calibration as calib
    from moum_deck.ui.key_config import ACTION_LABELS
    from moum_deck.ui.library_widget import COLUMNS
    from moum_deck.ui.onboarding import STEPS
    from moum_deck.ui.setlist_image import FORMATS
    texts = list(ACTION_LABELS.values()) + [h for _k, h, _w in COLUMNS if h] + list(STEPS)
    texts += [label for label, _h in FORMATS.values()]
    for value in calib.STEP_TEXT.values():
        for pair in (value.values() if isinstance(value, dict) else [value]):
            texts += list(pair)
    for options in calib.OPTIONS.values():
        for _key, label, choices, _default in options:
            texts += [label] + [t for _v, t in choices]
    for text in texts:
        assert text in JA or not re.search(r"[A-Za-z]{2}", text), text
    for text in ("Calibrating…", "Ready to save", "Mapped", "Not mapped", "Testing…", "Press test passed",
                 "Not tested", "Calibrated", "Not calibrated", "Both end points are needed.",
                 "Minimum and maximum are the same value - the control did not move.",
                 "The centre value is outside the captured range - capture it again.",
                 "Too few ticks counted - turn one full revolution and capture again."):
        assert text in JA, text


# ---- unwrapped strings --------------------------------------------------------------------------
# Texts that are deliberately language-independent: names / hardware labels, symbols.
_KEEP = {"moum deck", "USB", "MIDI", "HID", "A", "B", "C", "D", "IN", "OUT", "Q", "CUE", "PLAY", "PAUSE", "CH A",
         "CH B", "TRIM", "CFX", "BPM", "FX", "PC", "AM", "PM", "HI", "MID", "LOW", "REV", "FLUX", "SHIFT"}
_TEXT_CALLS = {"label", "small_label", "Pill", "CircleButton", "TwoLineHeading", "_heading", "_para", "_body",
               "_tile_heading", "QLabel", "QPushButton", "QCheckBox", "setText", "setToolTip", "setWindowTitle",
               "setPlaceholderText", "showMessage", "addAction", "addMenu", "addItem", "information", "warning",
               "question", "getExistingDirectory", "getOpenFileName", "getSaveFileName", "getText", "getItem"}


_DIALOG_CALLS = {"information", "warning", "question", "getExistingDirectory", "getOpenFileName",
                 "getSaveFileName", "getText", "getItem"}      # (parent, title, text, ...)
_TWO_TEXT_CALLS = {"TwoLineHeading", "_heading", "_tile_heading"}


def _looks_like_words(text: str) -> bool:
    return bool(re.search(r"[A-Za-z]{3}", text)) and text not in _KEEP and not text.startswith(("#", "color:", "Q"))


def _unwrapped_in(path: Path) -> list[tuple[int, str]]:
    found = []
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        name = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
        if name not in _TEXT_CALLS:
            continue
        picks = (slice(1, 3) if name in _DIALOG_CALLS else slice(0, 2) if name in _TWO_TEXT_CALLS else slice(0, 1))
        for arg in node.args[picks]:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and _looks_like_words(arg.value):
                found.append((node.lineno, arg.value))
            elif isinstance(arg, ast.JoinedStr):
                text = "".join(v.value for v in arg.values if isinstance(v, ast.Constant))
                if _looks_like_words(text):
                    found.append((node.lineno, text))
    return found


@pytest.mark.parametrize("name", ["main_window.py", "header_widget.py", "deck_widget.py", "mixer_widget.py",
                                  "library_widget.py", "settings_dialog.py", "onboarding.py",
                                  "controller_setup_dialog.py", "setlist_image.py", "key_config_dialog.py",
                                  "update_dialog.py"])
def test_no_user_facing_literal_is_left_unwrapped(name):
    offenders = [(line, text) for line, text in _unwrapped_in(UI_DIR / name)
                 if not text.startswith(("application/", "XML ", "CSV ", "WAV ", "PNG image", "moum_deck_"))]
    assert not offenders, offenders


# ---- live switching ---------------------------------------------------------------------------
@pytest.fixture
def window(qtbot):
    from moum_deck.ui.main_window import MainWindow
    w = MainWindow()
    yield w
    w.close()
    w.controller_manager.stop()
    w.usb_watcher.stop()
    w.audio_engine.close()
    w.library.close_all()


def _menu_titles(w):
    return [a.text() for a in w.menuBar().actions()]


def test_switching_the_language_updates_the_main_window_live(window):
    w = window
    assert w.header.settings_button.toolTip() == "Settings"
    assert _menu_titles(w)[0] == "&File"
    deck = w.deck_widgets["1"]
    assert deck.sync_toggle.text() == "SYNC" and deck.keylock_toggle.text() in ("KEY LOCK", "KEY")

    w._set_ui_language("ja")
    assert i18n.language() == "ja"
    # menus, headings and buttons are Japanese; DJ names and the library's column headers stay English ...
    assert w.header.settings_button.toolTip() == "設定"
    assert _menu_titles(w)[0] == "ファイル(&F)"
    assert deck.sync_toggle.text() == "SYNC"
    assert deck.mode_segment.buttons["loop"].text() in ("LOOP", "Loop")
    assert w.mixer_widget.limiter_button.text() in ("LIMITER", "Limiter")
    assert w.library_widget.analyze_all_button.text() == "すべて解析"
    assert w.library_widget.heading._l1 == "コレクション"
    assert w.library_widget.model.headerData(2, Qt.Horizontal) in ("TITLE", "Title")
    # ... descriptions (hints, tooltips, empty states) are Japanese
    assert w.library_widget.search_box.placeholderText().startswith("タイトル")
    assert deck.sync_toggle.toolTip() != "Follow the master deck's tempo and beat (the deck that has played the longest)"
    assert AppSettings.load().ui_language == "ja"                # persisted

    w._set_ui_language("en")
    assert w.header.settings_button.toolTip() == "Settings"
    assert _menu_titles(w)[0] == "&File"
    assert deck.sync_toggle.text() == "SYNC"
    assert w.library_widget.heading._l1 == "Collection"
    assert AppSettings.load().ui_language == "en"


def test_the_language_menu_and_the_saved_choice_start_the_window_in_that_language(qtbot):
    from moum_deck.ui.main_window import MainWindow
    s = AppSettings()
    s.ui_language = "ja"
    s.save()
    w = MainWindow()
    try:
        assert i18n.language() == "ja"
        assert w.library_widget.search_box.placeholderText().startswith("タイトル")
        assert w.language_actions["ja"].isChecked() and not w.language_actions["en"].isChecked()
    finally:
        w.close()
        w.controller_manager.stop()
        w.usb_watcher.stop()
        w.audio_engine.close()
        w.library.close_all()


def test_the_settings_language_segment_switches_the_window_and_rebuilds_settings(window, qtbot):
    w = window
    w._open_settings_dialog()
    page = w.settings_page
    assert page.language_segment.current() == "en"
    page.language_segment.buttons["ja"].click()
    qtbot.wait(50)                                        # the page rebuilds on the next event-loop turn
    assert i18n.language() == "ja" and w.settings.ui_language == "ja"
    assert page.done_button.text() == "完了"
    assert page.language_segment.current() == "ja"
    # pages that are not on screen are rebuilt in the new language the next time they open
    assert w.onboarding_page is None and w.setup_page is None
    w.show_onboarding()
    assert w.onboarding_page.skip_button.text() == "セットアップをスキップ"


def test_run_time_texts_are_made_in_the_live_language(window):
    w = window
    w._set_ui_language("ja")
    w.statusBar().clearMessage()
    deck = w.deck_widgets["1"]
    deck.set_loop_info(8, True)
    assert deck.loop_status_label.text() == "Loop 8拍 · オン"
    w._refresh_deck_ui()
    from moum_deck.library.sources import LibrarySource, RemovalPlan
    plan = RemovalPlan(LibrarySource(1, "folder", "x", "", 3), [1, 2, 3], 0, 1)
    text = w.removal_message(plan)
    assert "3曲" in text and "プレイリスト" in text


# ---- every screen renders in Japanese without a missing translation ---------------------------
def test_all_screens_build_in_japanese_with_nothing_untranslated(window, qtbot, monkeypatch):
    from moum_deck.audio.engine import Mixer
    from moum_deck.controllers import manager as manager_module
    from moum_deck.controllers.hid_driver import GenericHidDriver
    from moum_deck.controllers.manager import ControllerManager
    from moum_deck.controllers.midi_driver import GenericMidiDriver
    from moum_deck.controllers.s2mk3 import S2Mk3Driver
    from moum_deck.ui import controller_setup_dialog as dialog_module
    from moum_deck.ui.controller_setup_dialog import ControllerSetupDialog
    from moum_deck.ui.key_config import DEFAULT_BINDINGS
    from moum_deck.ui.key_config_dialog import KeyConfigDialog
    from moum_deck.ui.onboarding import OnboardingPage
    from moum_deck.ui.setlist_image import SetlistExportDialog

    w = window
    w._set_ui_language("ja")
    w._set_deck_count(4)
    w._set_ui_layout("rows")
    w._open_settings_dialog()
    for i in range(4):
        w.settings_page._show_section(i)
    w._show_main()
    page = OnboardingPage(AppSettings(), None)
    qtbot.addWidget(page)
    for step in range(6):
        page.go_to(step)
    KeyConfigDialog(dict(DEFAULT_BINDINGS)).deleteLater()
    SetlistExportDialog("Set", [{"title": "A", "artist": "B", "bpm": 120, "key": "8A", "duration": 200}]).deleteLater()

    monkeypatch.setattr(GenericMidiDriver, "list_ports", staticmethod(lambda: []))
    monkeypatch.setattr(S2Mk3Driver, "find_device_path", staticmethod(lambda: None))
    monkeypatch.setattr(GenericHidDriver, "start", lambda self: None)
    monkeypatch.setattr(GenericHidDriver, "stop", lambda self: None)
    monkeypatch.setattr(manager_module, "find_device_path", lambda mapping: b"fake")
    monkeypatch.setattr(dialog_module, "enumerate_candidate_devices", lambda: [])
    mgr = ControllerManager(mixer=Mixer(["1", "2", "3", "4"]), settings=AppSettings())
    mgr.register_hid_device({"vendor_id": 1, "product_id": 2, "interface_number": 0, "usage_page": 0xFF00,
                             "product_string": "Test Pad"})
    dialog = ControllerSetupDialog(mgr)
    qtbot.addWidget(dialog)
    for pid in ("deck0-play", "deck0-tempo", "deck0-jog", "deck0-browse", "ch0-gain"):
        if pid in dialog.page.diagram.by_id:
            dialog.page.select_part(pid)
            dialog.page._on_primary()
    dialog.page._refresh()

    untranslated = {t for t in i18n.missing() if re.search(r"[A-Za-z]{2}", t)}
    assert not untranslated, untranslated


def test_the_unwrapped_string_scan_actually_catches_things(tmp_path):
    snippet = tmp_path / "x.py"
    snippet.write_text(
        'label("Hello world", 13)\n'
        'label(tr("Hello world"), 13)\n'
        'Pill("CUE")\n'
        'self.statusBar().showMessage(f"Loaded {x} tracks")\n'
        'QMessageBox.warning(self, "Title here", "Body text here")\n'
        'combo.addItem(tr("Light"), "light")\n', encoding="utf-8")
    assert [t for _l, t in _unwrapped_in(snippet)] == ["Hello world", "Loaded  tracks", "Title here", "Body text here"]


# ---- the policy: everything is translated except the kept English names ---------------------------
def test_every_wrapped_text_is_translated_or_a_kept_english_name():
    missing = [(f, k) for k, f in _wrapped_keys().items() if i18n.needs_translation(k) and k not in JA]
    assert not missing, missing


def test_no_translation_is_just_the_english_text_copied():
    """An entry equal to its key is a translation somebody forgot: either translate it or put
    the text in KEEP_ENGLISH."""
    same = [k for k, v in JA.items() if k == v and i18n.needs_translation(k)]
    assert not same, same


def test_the_kept_english_names_are_not_translated_in_japanese():
    i18n.set_language("ja")
    for name in sorted(i18n.KEEP_ENGLISH):
        if "{" not in name:
            assert tr(name) == name, name


def test_a_missing_translation_is_reported_but_symbols_and_kept_names_are_not():
    i18n.set_language("ja")
    tr("A sentence nobody translated yet")
    tr("Nobody translated this label")
    tr("{n} / {m}", n=1, m=2)
    tr("SYNC")
    assert i18n.missing() == {"A sentence nobody translated yet", "Nobody translated this label"}
    assert not i18n.needs_translation("{ms} ms") and not i18n.needs_translation("#")
    assert i18n.needs_translation("Settings") and not i18n.needs_translation("HOT CUE")
