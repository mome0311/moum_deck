"""ControllerManager's dynamic slot assignment, exercised without any real MIDI/HID
hardware by monkeypatching device discovery + driver start/stop (which would otherwise
try to open real ports/devices)."""
import pytest

from moum_deck.audio.engine import Mixer
from moum_deck.config import AppSettings
from moum_deck.controllers import manager as manager_module
from moum_deck.controllers.manager import ControllerManager
from moum_deck.controllers.midi_driver import GenericMidiDriver
from moum_deck.controllers.s2mk3 import S2Mk3Driver


@pytest.fixture(autouse=True)
def _stub_driver_io(monkeypatch):
    monkeypatch.setattr(GenericMidiDriver, "start", lambda self: None)
    monkeypatch.setattr(GenericMidiDriver, "stop", lambda self: None)
    monkeypatch.setattr(S2Mk3Driver, "start", lambda self: None)
    monkeypatch.setattr(S2Mk3Driver, "stop", lambda self: None)


@pytest.fixture
def mixer():
    return Mixer(["1", "2", "3", "4"])


def _manager(mixer, on_status_change=None):
    mgr = ControllerManager(mixer=mixer, settings=AppSettings(), on_status_change=on_status_change)
    # these tests are about slot handling with arbitrary port names: use every device
    # (by default an unknown MIDI port is ignored - see test_device_selection.py)
    mgr.device_enabled = lambda *_a: True
    return mgr


def test_no_devices_present_leaves_slots_empty(monkeypatch, mixer):
    monkeypatch.setattr(GenericMidiDriver, "list_ports", staticmethod(lambda: []))
    monkeypatch.setattr(S2Mk3Driver, "find_device_path", staticmethod(lambda: None))
    mgr = _manager(mixer)
    mgr._check_devices()
    assert not mgr.slot_connected("slot1")
    assert not mgr.slot_connected("slot2")


def test_one_midi_device_takes_slot1(monkeypatch, mixer):
    monkeypatch.setattr(GenericMidiDriver, "list_ports", staticmethod(lambda: ["Some Controller"]))
    monkeypatch.setattr(S2Mk3Driver, "find_device_path", staticmethod(lambda: None))
    mgr = _manager(mixer)
    mgr._check_devices()
    assert mgr.slot_connected("slot1")
    assert mgr.label_for_slot("slot1") == "Some Controller"
    assert mgr.kind_for_slot("slot1") == "midi"
    assert not mgr.slot_connected("slot2")


def test_two_devices_take_both_slots_in_discovery_order(monkeypatch, mixer):
    monkeypatch.setattr(GenericMidiDriver, "list_ports", staticmethod(lambda: ["Controller A"]))
    monkeypatch.setattr(S2Mk3Driver, "find_device_path", staticmethod(lambda: b"fake-path"))
    mgr = _manager(mixer)
    mgr._check_devices()
    assert mgr.slot_connected("slot1")
    assert mgr.slot_connected("slot2")
    kinds = {mgr.kind_for_slot("slot1"), mgr.kind_for_slot("slot2")}
    assert kinds == {"midi", "s2mk3"}


def test_third_device_is_ignored_when_both_slots_full(monkeypatch, mixer):
    monkeypatch.setattr(GenericMidiDriver, "list_ports", staticmethod(lambda: ["A", "B"]))
    monkeypatch.setattr(S2Mk3Driver, "find_device_path", staticmethod(lambda: None))
    mgr = _manager(mixer)
    mgr._check_devices()
    assert mgr.slot_connected("slot1")
    assert mgr.slot_connected("slot2")
    labels = {mgr.label_for_slot("slot1"), mgr.label_for_slot("slot2")}
    assert labels == {"A", "B"}
    assert len(mgr.connected_controllers()) == 2


def test_device_disconnecting_frees_its_slot(monkeypatch, mixer):
    ports = ["Controller A"]
    monkeypatch.setattr(GenericMidiDriver, "list_ports", staticmethod(lambda: ports))
    monkeypatch.setattr(S2Mk3Driver, "find_device_path", staticmethod(lambda: None))
    mgr = _manager(mixer)
    mgr._check_devices()
    assert mgr.slot_connected("slot1")

    ports.clear()
    mgr._check_devices()
    assert not mgr.slot_connected("slot1")


def test_reconnecting_same_device_reuses_freed_slot(monkeypatch, mixer):
    ports = ["Controller A"]
    monkeypatch.setattr(GenericMidiDriver, "list_ports", staticmethod(lambda: ports))
    monkeypatch.setattr(S2Mk3Driver, "find_device_path", staticmethod(lambda: None))
    mgr = _manager(mixer)
    mgr._check_devices()
    ports.clear()
    mgr._check_devices()
    ports.append("Controller A")
    mgr._check_devices()
    assert mgr.slot_connected("slot1")
    assert mgr.label_for_slot("slot1") == "Controller A"


def test_status_change_callback_fires_on_connect_and_disconnect(monkeypatch, mixer):
    ports = ["Controller A"]
    monkeypatch.setattr(GenericMidiDriver, "list_ports", staticmethod(lambda: ports))
    monkeypatch.setattr(S2Mk3Driver, "find_device_path", staticmethod(lambda: None))
    calls = []
    mgr = _manager(mixer, on_status_change=lambda slot, connected, label: calls.append((slot, connected, label)))
    mgr._check_devices()
    ports.clear()
    mgr._check_devices()
    assert calls == [("slot1", True, "Controller A"), ("slot1", False, "")]


def test_known_device_name_gets_ddj400_default_mapping(monkeypatch, mixer):
    monkeypatch.setattr(GenericMidiDriver, "list_ports", staticmethod(lambda: ["Pioneer DDJ-400"]))
    monkeypatch.setattr(S2Mk3Driver, "find_device_path", staticmethod(lambda: None))
    mgr = _manager(mixer)
    mgr._check_devices()
    driver = mgr.driver_for_slot("slot1")
    assert driver.mapping.note_map  # populated from the built-in default, not empty


def test_unknown_device_gets_blank_mapping(monkeypatch, mixer):
    monkeypatch.setattr(GenericMidiDriver, "list_ports", staticmethod(lambda: ["Totally Unknown Box"]))
    monkeypatch.setattr(S2Mk3Driver, "find_device_path", staticmethod(lambda: None))
    mgr = _manager(mixer)
    mgr._check_devices()
    driver = mgr.driver_for_slot("slot1")
    assert driver.mapping.note_map == {}


def test_custom_mapping_from_settings_is_restored(monkeypatch, mixer):
    monkeypatch.setattr(GenericMidiDriver, "list_ports", staticmethod(lambda: ["My Box"]))
    monkeypatch.setattr(S2Mk3Driver, "find_device_path", staticmethod(lambda: None))
    settings = AppSettings()
    from moum_deck.controllers.midi_mapping import MidiMapping
    custom = MidiMapping(name="My Box")
    custom.set_note_binding(0, 77, "0:CUE")
    settings.custom_midi_mappings["My Box"] = custom.to_dict()

    mgr = ControllerManager(mixer=mixer, settings=settings)
    mgr._check_devices()
    driver = mgr.driver_for_slot("slot1")
    assert driver.mapping.note_map == {(0, 77): "0:CUE"}


# ---- HID controllers: calibrated mappings, registration --------------------------------
from moum_deck.controllers.hid_driver import GenericHidDriver  # noqa: E402
from moum_deck.controllers.hid_mapping import KIND_BUTTON, HidBinding, HidMapping  # noqa: E402

_SOME_HID = {"vendor_id": 0x1234, "product_id": 0x5678, "interface_number": 0,
             "usage_page": 0xFF00, "product_string": "Some HID Controller"}


def _hid_report(**bytes_at) -> bytes:
    r = bytearray(16)
    r[0] = 1
    for k, v in bytes_at.items():
        r[int(k[1:])] = v
    return bytes(r)


@pytest.fixture
def no_real_hid(monkeypatch):
    monkeypatch.setattr(GenericMidiDriver, "list_ports", staticmethod(lambda: []))
    monkeypatch.setattr(S2Mk3Driver, "find_device_path", staticmethod(lambda: None))
    monkeypatch.setattr(GenericHidDriver, "start", lambda self: None)
    monkeypatch.setattr(GenericHidDriver, "stop", lambda self: None)
    monkeypatch.setattr(manager_module, "find_device_path", lambda mapping: b"fake-hid-path")


def test_registering_a_generic_hid_device_connects_and_persists_it(no_real_hid, mixer):
    settings = AppSettings()
    mgr = ControllerManager(mixer=mixer, settings=settings)
    cid = mgr.register_hid_device(_SOME_HID)
    assert cid == "hid:1234:5678:0"
    assert mgr.kind_for_slot("slot1") == "hid"
    assert mgr.label_for_slot("slot1") == "Some HID Controller"
    assert settings.custom_hid_mappings[cid]["vendor_id"] == 0x1234


def test_learned_hid_binding_is_saved_to_settings(no_real_hid, mixer):
    settings = AppSettings()
    mgr = ControllerManager(mixer=mixer, settings=settings)
    cid = mgr.register_hid_device(_SOME_HID)
    driver = mgr.driver_for_controller(cid)
    driver.start_learning("0:SYNC")
    driver.handle_report(_hid_report())
    driver.handle_report(_hid_report(b3=0x10))
    driver.handle_report(_hid_report())
    saved = settings.custom_hid_mappings[cid]["bindings"]["0:SYNC"]
    assert (saved["byte_offset"], saved["bit"]) == (3, 4)


def test_unregistered_hid_devices_are_never_claimed(no_real_hid, mixer):
    mgr = _manager(mixer)
    mgr._check_devices()
    assert not mgr.slot_connected("slot1")


def test_saved_s2mk3_calibration_wins_and_factory_fills_the_rest(monkeypatch, mixer):
    monkeypatch.setattr(GenericMidiDriver, "list_ports", staticmethod(lambda: []))
    monkeypatch.setattr(S2Mk3Driver, "find_device_path", staticmethod(lambda: b"fake-path"))
    settings = AppSettings()
    # user put 1:SYNC on the bit the factory map uses for 1:KEYLOCK_TOGGLE
    calibrated = HidMapping(name="S2", bindings={"1:SYNC": HidBinding(1, 5, KIND_BUTTON, bit=3)})
    settings.custom_hid_mappings["hid:s2mk3"] = calibrated.to_dict()
    mgr = ControllerManager(mixer=mixer, settings=settings)
    mgr._check_devices()
    bindings = mgr.driver_for_controller("hid:s2mk3").mapping.bindings
    assert (bindings["1:SYNC"].byte_offset, bindings["1:SYNC"].bit) == (5, 3)   # user's choice kept
    assert "1:KEYLOCK_TOGGLE" not in bindings        # its factory bit is taken by the user's SYNC
    assert "0:LOOP_SIZE" in bindings and "G:CROSSFADER" in bindings   # everything else filled in


def test_device_that_fails_to_open_does_not_stop_detection(monkeypatch, mixer):
    monkeypatch.setattr(GenericMidiDriver, "list_ports", staticmethod(lambda: ["Controller A"]))
    monkeypatch.setattr(S2Mk3Driver, "find_device_path", staticmethod(lambda: b"fake-path"))

    def refuse(self):
        raise OSError("device busy")
    monkeypatch.setattr(S2Mk3Driver, "start", refuse)
    mgr = _manager(mixer)
    mgr._check_devices()  # must not raise
    assert mgr.label_for_slot("slot1") == "Controller A"
    assert "device busy" in mgr.open_errors["hid:s2mk3"]


# ---- a broken saved mapping or a failing scan must never end hotplug detection ----------------
def test_a_broken_saved_hid_mapping_skips_that_device_but_keeps_detecting(monkeypatch, mixer):
    monkeypatch.setattr(GenericMidiDriver, "list_ports", staticmethod(lambda: ["Controller A"]))
    monkeypatch.setattr(S2Mk3Driver, "find_device_path", staticmethod(lambda: None))
    mgr = _manager(mixer)
    mgr.settings.custom_hid_mappings["hid:1234:5678"] = {"name": "x", "bindings": {"1:SYNC": {"bogus": 1}}}
    mgr._check_devices()                                   # must not raise
    assert mgr.label_for_slot("slot1") == "Controller A"
    assert "hid:1234:5678" in mgr.open_errors


def test_a_broken_saved_midi_mapping_is_reported_not_raised(monkeypatch, mixer):
    monkeypatch.setattr(GenericMidiDriver, "list_ports", staticmethod(lambda: ["Controller A", "Controller B"]))
    monkeypatch.setattr(S2Mk3Driver, "find_device_path", staticmethod(lambda: None))
    mgr = _manager(mixer)
    mgr.settings.custom_midi_mappings["Controller A"] = {"note_map": {"bad": "1:SYNC"}}
    mgr._check_devices()                                   # must not raise
    assert "midi:Controller A" in mgr.open_errors
    assert mgr.label_for_slot("slot1") == "Controller B"   # the other device still gets a slot


def test_a_mapping_error_goes_away_once_the_mapping_reads_or_is_removed(monkeypatch, mixer):
    monkeypatch.setattr(GenericMidiDriver, "list_ports", staticmethod(lambda: []))
    monkeypatch.setattr(S2Mk3Driver, "find_device_path", staticmethod(lambda: None))
    monkeypatch.setattr(manager_module, "find_device_path", lambda mapping: None)   # not plugged in
    mgr = _manager(mixer)
    broken = {"name": "x", "bindings": {"1:SYNC": {"bogus": 1}}}
    mgr.settings.custom_hid_mappings["hid:1:1"] = dict(broken)
    mgr.settings.custom_hid_mappings["hid:2:2"] = dict(broken)
    mgr.open_errors["hid:9:9"] = "device busy"           # not a mapping error: left alone
    mgr._check_devices()
    assert {"hid:1:1", "hid:2:2"} <= set(mgr.open_errors)

    mgr.settings.custom_hid_mappings["hid:1:1"] = HidMapping(name="fixed").to_dict()   # reads again
    del mgr.settings.custom_hid_mappings["hid:2:2"]                                     # removed
    mgr._check_devices()
    assert "hid:1:1" not in mgr.open_errors
    assert "hid:2:2" not in mgr.open_errors
    assert mgr.open_errors["hid:9:9"] == "device busy"


def test_the_poll_thread_survives_a_failing_scan(monkeypatch, mixer):
    monkeypatch.setattr(manager_module, "POLL_INTERVAL_SEC", 0.0)
    mgr = _manager(mixer)
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("scan failed once")
        if len(calls) >= 3:
            mgr._running = False
    mgr._check_devices = flaky
    mgr._running = True
    mgr._poll_loop()                                       # returns only because flaky() stops it
    assert len(calls) == 3
