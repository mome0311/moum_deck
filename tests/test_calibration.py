"""Manual calibration maths (controllers/calibration.py) and how the drivers apply it."""
import pytest

from moum_deck.controllers import calibration as calib
from moum_deck.controllers.actions import Action
from moum_deck.controllers.hid_driver import GenericHidDriver
from moum_deck.controllers.hid_mapping import KIND_ABSOLUTE, HidBinding, HidMapping
from moum_deck.controllers.midi_driver import GenericMidiDriver
from moum_deck.controllers.midi_mapping import MidiMapping


def test_part_kinds():
    assert calib.part_kind("0:CHANNEL_VOLUME") == calib.PART_FADER
    assert calib.part_kind("1:TEMPO_FADER") == calib.PART_FADER_CENTRE
    assert calib.part_kind("G:CROSSFADER") == calib.PART_FADER_CENTRE
    assert calib.part_kind("0:EQ_LOW") == calib.PART_KNOB
    assert calib.part_kind("0:JOG_MOVE") == calib.PART_JOG
    assert calib.part_kind("0:PAD_PRESS:3") == calib.PART_BUTTON


def test_fader_range_and_dead_zone():
    cal = calib.build_calibration(calib.PART_FADER, {"min": 100, "max": 900}, {"dead_zone": 0.0})
    assert calib.calibrated_unit(cal, 100) == 0.0
    assert calib.calibrated_unit(cal, 900) == 1.0
    assert calib.calibrated_unit(cal, 500) == pytest.approx(0.5)
    assert calib.calibrated_unit(cal, 50) == 0.0          # clamped below min
    cal["dead_zone"] = 0.04
    assert calib.calibrated_unit(cal, 100 + 0.03 * 800) == 0.0   # inside the bottom dead zone
    assert calib.calibrated_unit(cal, 900 - 0.03 * 800) == 1.0


def test_reversed_hardware_and_direction_option():
    # a fader wired upside down: captured "min" is the larger raw value
    cal = calib.build_calibration(calib.PART_FADER, {"min": 4000, "max": 100}, {"dead_zone": 0.0})
    assert calib.calibrated_unit(cal, 4000) == 0.0
    assert calib.calibrated_unit(cal, 100) == 1.0
    cal["reversed"] = True
    assert calib.calibrated_unit(cal, 4000) == 1.0


def test_centre_capture_maps_to_half_and_detent_snaps():
    cal = calib.build_calibration(calib.PART_KNOB, {"min": 0, "ctr": 300, "max": 1000}, {"detent": 0.02})
    assert calib.calibrated_unit(cal, 300) == 0.5
    assert calib.calibrated_unit(cal, 150) == pytest.approx(0.25)
    assert calib.calibrated_unit(cal, 650) == pytest.approx(0.75)
    assert calib.calibrated_unit(cal, 310) == 0.5         # within ±2% detent
    assert calib.calibrated_value(cal, 300, Action.EQ_LOW) == 0.0   # bipolar centre


def test_endpoints_too_close_rejected():
    with pytest.raises(calib.CalibrationError):
        calib.build_calibration(calib.PART_FADER, {"min": 100, "max": 150}, {}, full_range=(0, 255))
    with pytest.raises(calib.CalibrationError):
        calib.build_calibration(calib.PART_KNOB, {"min": 0, "ctr": 900, "max": 800}, {})


def test_jog_ticks_and_sensitivity():
    cal = calib.build_calibration(calib.PART_JOG, {"rev": -1024}, {"sensitivity": 2.0})
    assert cal["ticks_per_rev"] == 1024 and cal["native_negative"] is True
    assert calib.shape_relative(cal, 0.1) == pytest.approx(-0.2)
    with pytest.raises(calib.CalibrationError):
        calib.build_calibration(calib.PART_JOG, {"rev": 2}, {})


def test_hid_driver_applies_calibration():
    events = []
    mapping = HidMapping(name="t", bindings={"0:CHANNEL_VOLUME": HidBinding(2, 6, KIND_ABSOLUTE, raw_min=0, raw_max=255)})
    driver = GenericHidDriver("hid:t", b"", events.append, mapping=mapping)
    driver.handle_report(bytes([2, 0, 0, 0, 0, 0, 50] + [0] * 9))
    assert events[-1].value == pytest.approx(50 / 255)
    mapping.calibrations["0:CHANNEL_VOLUME"] = calib.build_calibration(
        calib.PART_FADER, {"min": 50, "max": 200}, {"dead_zone": 0.0})
    driver.handle_report(bytes([2, 0, 0, 0, 0, 0, 125] + [0] * 9))
    assert events[-1].value == pytest.approx(0.5)
    assert driver.live_raw("0:CHANNEL_VOLUME") == 125


def test_midi_driver_applies_calibration_and_tracks_live_values():
    import mido
    events = []
    mapping = MidiMapping(name="t", cc_map={(0, 7): "0:CHANNEL_VOLUME"})
    driver = GenericMidiDriver("midi:t", "t", mapping, events.append)
    driver._dispatch(mido.Message("control_change", channel=0, control=7, value=64))
    assert events[-1].value == pytest.approx(64 / 127)
    mapping.calibrations["0:CHANNEL_VOLUME"] = calib.build_calibration(
        calib.PART_FADER, {"min": 10, "max": 110}, {"dead_zone": 0.0, "reversed": True})
    driver._dispatch(mido.Message("control_change", channel=0, control=7, value=10))
    assert events[-1].value == pytest.approx(1.0)
    assert driver.live_raw("0:CHANNEL_VOLUME") == 10
    assert driver.hits["0:CHANNEL_VOLUME"] == 2


def test_calibrations_survive_mapping_roundtrip():
    hm = HidMapping(name="t", calibrations={"0:EQ_LOW": {"kind": "knob", "raw_min": 1, "raw_max": 9}})
    assert HidMapping.from_dict(hm.to_dict()).calibrations == hm.calibrations
    mm = MidiMapping(name="t", calibrations={"0:EQ_LOW": {"kind": "knob", "raw_min": 1, "raw_max": 9}})
    assert MidiMapping.from_dict(mm.to_dict()).calibrations == mm.calibrations
