"""Controller Setup (v4, step-by-step calibration), driven headlessly against a
registered fake HID controller (no hardware): select a part on the diagram, follow the
steps by feeding raw reports, capture, save."""
import pytest
from PySide6.QtCore import Qt

from moum_deck.audio.engine import Mixer
from moum_deck.config import AppSettings
from moum_deck.controllers import manager as manager_module
from moum_deck.controllers.hid_driver import GenericHidDriver
from moum_deck.controllers.manager import ControllerManager
from moum_deck.controllers.midi_driver import GenericMidiDriver
from moum_deck.controllers.s2mk3 import S2Mk3Driver
from moum_deck.ui import controller_setup_dialog as dialog_module
from moum_deck.ui.controller_setup_dialog import ControllerSetupDialog, all_part_targets, build_parts


def _report(report_id=1, **bytes_at) -> bytes:
    r = bytearray(16)
    r[0] = report_id
    for k, v in bytes_at.items():
        r[int(k[1:])] = v
    return bytes(r)


@pytest.fixture
def setup(monkeypatch, qtbot):
    monkeypatch.setattr(GenericMidiDriver, "list_ports", staticmethod(lambda: []))
    monkeypatch.setattr(S2Mk3Driver, "find_device_path", staticmethod(lambda: None))
    monkeypatch.setattr(GenericHidDriver, "start", lambda self: None)
    monkeypatch.setattr(GenericHidDriver, "stop", lambda self: None)
    monkeypatch.setattr(manager_module, "find_device_path", lambda mapping: b"fake")
    monkeypatch.setattr(dialog_module, "enumerate_candidate_devices", lambda: [])
    mgr = ControllerManager(mixer=Mixer(["1", "2", "3", "4"]), settings=AppSettings())
    cid = mgr.register_hid_device({"vendor_id": 1, "product_id": 2, "interface_number": 0,
                                   "usage_page": 0xFF00, "product_string": "Test Pad"})
    dialog = ControllerSetupDialog(mgr)
    qtbot.addWidget(dialog)
    page = dialog.page
    page._test_dialog = dialog   # keep the owning window alive for the whole test
    driver = mgr.driver_for_controller(cid)
    driver.handle_report(_report())      # idle step sees the resting state...
    driver.handle_report(_report(2))
    driver._noise_until = 0               # ...and ends now instead of in 2 seconds
    page._refresh()
    return page, driver


def test_every_learnable_target_appears_exactly_once_on_the_generic_diagram():
    from moum_deck.controllers.midi_mapping import all_targets
    targets = all_part_targets("generic")
    assert len(targets) == len(set(targets))
    assert set(targets) == set(all_targets())
    assert len({p.pid for p in build_parts()}) == len(build_parts())


@pytest.mark.parametrize("layout", ["s2mk3", "ddj400"])
def test_hardware_layouts_are_consistent(layout):
    from moum_deck.controllers.midi_mapping import all_targets
    parts = build_parts(layout)
    targets = all_part_targets(layout)
    assert len(targets) == len(set(targets))            # one control per function
    assert set(targets) <= set(all_targets())
    assert len({p.pid for p in parts}) == len(parts)
    assert "deck0-play" in {p.pid for p in parts}         # the page's default selection exists


def test_s2mk3_layout_has_its_encoders_and_factory_bindings():
    from moum_deck.controllers.s2mk3 import default_s2mk3_mapping
    parts = {p.pid: p for p in build_parts("s2mk3")}
    assert parts["deck0-loop"].targets == ["0:LOOP_SIZE", "0:LOOP_ACTIVATE"]
    assert parts["deck1-move"].targets == ["1:MOVE", "1:RELOOP"]
    assert parts["deck0-browse"].targets == ["0:BROWSE", "0:LOAD"]
    factory = default_s2mk3_mapping().bindings
    for target in all_part_targets("s2mk3"):
        if target == "G:MASTER_VOLUME" or target.endswith(":ADD_TO_PLAYLIST"):
            continue   # MAIN knob / FLUX: no documented position -> learned in Controller Setup
                       # (ADD_TO_PLAYLIST works out of the box as SHIFT + browse push)
        assert target in factory, target                  # every drawn S2 control works out of the box


def test_press_test_on_an_unmapped_button_learns_it(setup):
    page, driver = setup
    page.select_part("deck0-btn3")           # SYNC
    page._on_primary()                       # Start press test
    assert driver.is_learning
    driver.handle_report(_report(b4=0x02))
    driver.handle_report(_report())
    page._poll()
    assert page._binding_text("0:SYNC") == "r01 byte 4 bit 1"
    assert page.state_pill.text() == "Press test passed"
    assert page.step == -1


def test_press_test_on_a_mapped_button_counts_the_press(setup):
    page, driver = setup
    page.select_part("deck0-btn3")
    page._on_primary()
    driver.handle_report(_report(b4=0x02))
    driver.handle_report(_report())
    page._poll()
    page._tested.clear()
    page._on_primary()                       # test again, now bound
    assert not driver.is_learning
    page._poll()
    assert page.step == 0                    # still waiting
    driver.handle_report(_report(b4=0x02))
    page._poll()
    assert page.state_pill.text() == "Press test passed"


def test_fader_steps_min_max_learn_and_save_calibration(setup):
    page, driver = setup
    page.select_part("ch0-fader")
    page._on_primary()                       # Start calibration -> step "min"
    assert page.step == 0 and driver.is_learning
    for v in (40, 30, 20, 10):               # move down
        driver.handle_report(_report(2, b6=v))
    page._on_primary()                       # Capture min
    assert page.step == 1
    for v in range(10, 250, 8):              # all the way up
        driver.handle_report(_report(2, b6=v))
    page._on_primary()                       # Capture max -> learning finished -> saved at once
    assert page.step == -1 and not driver.is_learning
    cal = driver.mapping.calibrations["0:CHANNEL_VOLUME"]
    assert cal["raw_min"] == 10 and cal["raw_max"] == 242   # last value fed by range(10, 250, 8)
    assert cal["dead_zone"] == 0.01 and cal["reversed"] is False
    assert page.state_pill.text() == "Calibrated"
    assert page.instruction_label.text() == "Calibration saved."
    assert page.primary_button.text() == "Recalibrate"


def test_capture_with_endpoints_too_close_is_rejected(setup):
    page, driver = setup
    page.select_part("ch0-fader")
    page._on_primary()
    for v in range(0, 256, 8):               # full sweep so the binding learns 0..248
        driver.handle_report(_report(2, b6=v))
    driver.handle_report(_report(2, b6=100))
    page._on_primary()                       # min = 100
    driver.handle_report(_report(2, b6=120))
    page._on_primary()                       # max = 120 -> learned, auto-save rejected (20 < 50% of 248)
    assert "too close" in page.instruction_label.text()
    assert "0:CHANNEL_VOLUME" not in driver.mapping.calibrations
    assert page.step == 0


def test_knob_three_steps_with_centre(setup):
    page, driver = setup
    page.select_part("ch1-eq_mid")
    page._on_primary()
    for v in (5, 3, 0):
        driver.handle_report(_report(2, b8=v))
    page._on_primary()                       # min 0
    for v in range(0, 130, 10):
        driver.handle_report(_report(2, b8=v))
    page._on_primary()                       # ctr 120
    for v in range(120, 256, 15):
        driver.handle_report(_report(2, b8=v))
    page._on_primary()                       # max 255 -> learned -> saved
    cal = driver.mapping.calibrations["1:EQ_MID"]
    assert cal["raw_min"] == 0 and cal["raw_center"] == 120 and cal["raw_max"] == 255
    assert cal["detent"] == 0.02


def test_option_change_on_calibrated_part_applies_immediately(setup):
    page, driver = setup
    driver.mapping.calibrations["0:CHANNEL_VOLUME"] = {"kind": "fader", "raw_min": 0, "raw_max": 200,
                                                        "dead_zone": 0.01, "reversed": False}
    page.select_part("ch0-fader")
    page.option_segments["reversed"].buttons["True"].click()
    assert driver.mapping.calibrations["0:CHANNEL_VOLUME"]["reversed"] is True


def test_reset_to_default_clears_binding_and_calibration(setup):
    page, driver = setup
    page.select_part("deck1-cue")
    page._on_primary()
    driver.handle_report(_report(b9=0x01))
    driver.handle_report(_report())
    page._poll()
    assert page._binding_text("1:CUE")
    page._on_secondary()                     # Reset to default
    assert page._binding_text("1:CUE") is None


def test_clicking_on_the_diagram_selects_that_part(setup, qtbot):
    page, driver = setup
    diagram = page.diagram
    diagram.resize(1228, 640)
    play = diagram.by_id["deck0-cue"]
    qtbot.mouseClick(diagram, Qt.LeftButton, pos=diagram.canvas_to_widget(play.x, play.y).toPoint())
    assert page.sel == "deck0-cue"


def test_clicks_are_ignored_while_measuring_idle(setup, qtbot):
    page, driver = setup
    driver.start_noise_capture(5.0)
    page._refresh()
    diagram = page.diagram
    diagram.resize(1228, 640)
    part = diagram.by_id["deck0-pad3"]
    qtbot.mouseClick(diagram, Qt.LeftButton, pos=diagram.canvas_to_widget(part.x + 5, part.y + 5).toPoint())
    assert page.sel != "deck0-pad3"
    page._on_primary()
    assert page.step == -1                   # can't start while measuring idle


def test_last_capture_saves_and_persists_without_a_save_press(setup):
    """Users kept forgetting the separate Save press: the last capture saves (and the
    manager persists it through on_learned)."""
    page, driver = setup
    persisted = []
    previous = driver.on_learned
    driver.on_learned = lambda t: (persisted.append(t), previous and previous(t))
    page.select_part("ch0-fader")
    page._on_primary()
    for v in range(0, 256, 8):
        driver.handle_report(_report(2, b6=v))
    driver.handle_report(_report(2, b6=0))
    page._on_primary()                       # min
    driver.handle_report(_report(2, b6=248))
    page._on_primary()                       # max -> saved
    assert "0:CHANNEL_VOLUME" in driver.mapping.calibrations
    assert "0:CHANNEL_VOLUME" in persisted
    page.select_part("ch1-fader")            # moving on keeps it
    assert "0:CHANNEL_VOLUME" in driver.mapping.calibrations
    assert page.instruction_label.text() != "Calibration saved."
