"""When the MIDI library (python-rtmidi) cannot be loaded - moum deck started on a Python it
has no build for, such as 3.13 - MIDI controllers cannot be used at all. Settings says so in
one line instead of showing an empty device list with no reason."""
import logging

import pytest

from moum_deck.audio.engine import Mixer
from moum_deck.config import AppSettings
from moum_deck.controllers import manager as mgr
from moum_deck.controllers import midi_driver


@pytest.fixture(autouse=True)
def _reset_problem(monkeypatch):
    monkeypatch.setattr(midi_driver, "_backend_problem", None)


def _no_backend(*_a, **_k):
    raise ModuleNotFoundError("No module named 'rtmidi'")


def test_a_missing_midi_library_is_remembered_and_logged_once(monkeypatch, caplog):
    monkeypatch.setattr(midi_driver.mido, "get_input_names", _no_backend)
    with caplog.at_level(logging.WARNING, logger=midi_driver.__name__):
        assert midi_driver.GenericMidiDriver.list_ports() == []
        assert midi_driver.GenericMidiDriver.list_ports() == []      # the next device scan
    assert "rtmidi" in midi_driver.backend_problem()
    assert sum("MIDI controllers unavailable" in r.getMessage() for r in caplog.records) == 1

    monkeypatch.setattr(midi_driver.mido, "get_input_names", lambda: ["DDJ-400 0"])
    assert midi_driver.GenericMidiDriver.list_ports() == ["DDJ-400 0"]
    assert midi_driver.backend_problem() is None                      # working again


def _manager(monkeypatch):
    monkeypatch.setattr(mgr.S2Mk3Driver, "find_device_path", staticmethod(lambda: None))
    settings = AppSettings()
    monkeypatch.setattr(settings, "save", lambda: None)
    m = mgr.ControllerManager(Mixer(["1", "2", "3", "4"]), settings)
    m.refresh_now()
    return m


def test_the_manager_reports_it_after_a_device_scan(monkeypatch):
    monkeypatch.setattr(midi_driver.mido, "get_input_names", _no_backend)
    m = _manager(monkeypatch)
    assert "rtmidi" in m.midi_unavailable()


def test_settings_says_midi_cannot_be_used(qtbot, monkeypatch):
    from moum_deck.ui.settings_dialog import SettingsPage

    monkeypatch.setattr(midi_driver.mido, "get_input_names", _no_backend)
    m = _manager(monkeypatch)
    page = SettingsPage(m.settings, m)
    qtbot.addWidget(page)
    note = page.midi_problem_label
    assert "python-rtmidi" in note.text() and "HID" in note.text()
    assert "No module named 'rtmidi'" in note.toolTip()             # the detail, for a bug report


def test_settings_shows_nothing_when_midi_works(qtbot, monkeypatch):
    from moum_deck.ui.settings_dialog import SettingsPage

    monkeypatch.setattr(midi_driver.mido, "get_input_names", lambda: [])
    m = _manager(monkeypatch)
    page = SettingsPage(m.settings, m)
    qtbot.addWidget(page)
    assert page.midi_problem_label is None


def test_another_midi_error_gets_the_general_line_not_the_python_hint(qtbot, monkeypatch):
    from moum_deck.ui.settings_dialog import SettingsPage

    def coremidi_hiccup(*_a, **_k):
        raise RuntimeError("MIDIClientCreate failed (-50)")

    monkeypatch.setattr(midi_driver.mido, "get_input_names", coremidi_hiccup)
    m = _manager(monkeypatch)
    assert m.midi_unavailable() and not m.midi_library_missing()
    page = SettingsPage(m.settings, m)
    qtbot.addWidget(page)
    text = page.midi_problem_label.text()
    assert "python-rtmidi" not in text and "3.13" not in text
    assert "tries again by itself" in text and "HID" in text
    assert "MIDIClientCreate failed" in page.midi_problem_label.toolTip()


def test_the_line_is_written_in_the_caution_colour(qtbot, monkeypatch):
    from moum_deck.ui import theme
    from moum_deck.ui.settings_dialog import SettingsPage

    monkeypatch.setattr(midi_driver.mido, "get_input_names", _no_backend)
    m = _manager(monkeypatch)
    page = SettingsPage(m.settings, m)
    qtbot.addWidget(page)
    style = page.midi_problem_label.styleSheet().lower()
    assert theme.CAUTION_TEXT.lower() in style
    assert theme.WARNING.lower() not in style        # the blue "track ending" colour
