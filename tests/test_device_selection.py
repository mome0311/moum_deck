"""Preferences > Devices: which MIDI / HID devices are used as controllers. An audio
interface's MIDI port must not be claimed as a controller by default."""
from moum_deck.audio.engine import Mixer
from moum_deck.config import AppSettings
from moum_deck.controllers import manager as mgr


class _FakeMidi:
    def __init__(self, cid, label, mapping, handle, on_learned=None):
        self.label = label
        self.failed = False

    @staticmethod
    def list_ports():
        return _FakeMidi.ports

    def start(self):
        pass

    def stop(self):
        pass


_FakeMidi.ports = []


def _manager(monkeypatch, ports, settings=None):
    _FakeMidi.ports = ports
    monkeypatch.setattr(mgr, "GenericMidiDriver", _FakeMidi)
    monkeypatch.setattr(mgr.S2Mk3Driver, "find_device_path", staticmethod(lambda: None))
    settings = settings or AppSettings()
    monkeypatch.setattr(settings, "save", lambda: None)
    m = mgr.ControllerManager(Mixer(["1", "2", "3", "4"]), settings)
    m.refresh_now()
    return m


def test_audio_interface_midi_port_is_ignored_by_default(monkeypatch):
    m = _manager(monkeypatch, ["Minifuse 2", "DDJ-400 0"])
    used = [c[0] for c in m.connected_controllers()]
    assert used == ["midi:DDJ-400 0"]                         # the known controller only
    devices = {cid: (enabled, in_use) for cid, _k, _l, enabled, in_use in m.detected_devices()}
    assert devices["midi:Minifuse 2"] == (False, False)       # listed, but ignored
    assert devices["midi:DDJ-400 0"] == (True, True)


def test_learned_midi_controller_is_used_by_default(monkeypatch):
    s = AppSettings()
    s.custom_midi_mappings["My Pad"] = {"name": "My Pad"}
    m = _manager(monkeypatch, ["My Pad"], s)
    assert [c[0] for c in m.connected_controllers()] == ["midi:My Pad"]


def test_switching_a_device_on_and_off(monkeypatch):
    m = _manager(monkeypatch, ["Minifuse 2", "DDJ-400 0"])
    m.set_device_enabled("midi:Minifuse 2", True)
    assert "midi:Minifuse 2" in [c[0] for c in m.connected_controllers()]
    m.set_device_enabled("midi:DDJ-400 0", False)
    assert [c[0] for c in m.connected_controllers()] == ["midi:Minifuse 2"]
    assert m.settings.device_enabled == {"midi:Minifuse 2": True, "midi:DDJ-400 0": False}


def test_device_choice_round_trips_through_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("MOUM_DECK_APP_DATA_DIR", str(tmp_path))
    s = AppSettings()
    s.device_enabled = {"midi:Minifuse 2": False, "hid:s2mk3": True}
    s.save()
    assert AppSettings.load().device_enabled == {"midi:Minifuse 2": False, "hid:s2mk3": True}


def test_settings_page_lists_devices_and_toggles_them(qtbot, monkeypatch):
    from moum_deck.ui.settings_dialog import SettingsPage
    m = _manager(monkeypatch, ["Minifuse 2"])
    page = SettingsPage(m.settings, m)
    qtbot.addWidget(page)
    assert page.device_segments["midi:Minifuse 2"].current() == "off"
    page._set_device_enabled("midi:Minifuse 2", True)
    assert page.device_segments["midi:Minifuse 2"].current() == "on"
    assert "midi:Minifuse 2" in [c[0] for c in m.connected_controllers()]


def test_status_callback_may_query_the_manager_during_a_gui_thread_scan(monkeypatch):
    """refresh_now() from the GUI thread calls on_status_change synchronously while the
    scan holds the lock; the handler queries the manager - that must not deadlock."""
    import threading
    seen = []
    _FakeMidi.ports = ["DDJ-400 0"]
    monkeypatch.setattr(mgr, "GenericMidiDriver", _FakeMidi)
    monkeypatch.setattr(mgr.S2Mk3Driver, "find_device_path", staticmethod(lambda: None))
    settings = AppSettings()
    monkeypatch.setattr(settings, "save", lambda: None)
    m = mgr.ControllerManager(Mixer(["1", "2", "3", "4"]), settings,
                              on_status_change=lambda slot, on, label: seen.append(m.slot_connected(slot)))
    t = threading.Thread(target=m.refresh_now, daemon=True)
    t.start()
    t.join(timeout=5)
    assert not t.is_alive() and seen == [True]
