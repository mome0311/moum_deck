"""GenericMidiDriver dispatch + MIDI Learn, exercised by calling `_dispatch` directly
with real `mido.Message` objects - no MIDI port/hardware needed."""
import mido

from moum_deck.controllers.actions import Action
from moum_deck.controllers.midi_driver import GenericMidiDriver
from moum_deck.controllers.midi_mapping import MidiMapping, default_mapping_for_port


def _events(driver, msg):
    events = []
    driver.on_event = events.append
    driver._dispatch(msg)
    return events


def test_note_on_fires_mapped_action():
    mapping = MidiMapping(name="test")
    mapping.set_note_binding(0, 10, "0:PLAY_PAUSE")
    driver = GenericMidiDriver("c1", "port", mapping, on_event=lambda e: None)

    events = _events(driver, mido.Message("note_on", channel=0, note=10, velocity=127))
    assert len(events) == 1
    assert events[0].action is Action.PLAY_PAUSE
    assert events[0].deck_slot == 0


def test_note_on_zero_velocity_does_not_fire_trigger_action():
    mapping = MidiMapping(name="test")
    mapping.set_note_binding(0, 10, "0:PLAY_PAUSE")
    driver = GenericMidiDriver("c1", "port", mapping, on_event=lambda e: None)

    events = _events(driver, mido.Message("note_on", channel=0, note=10, velocity=0))
    assert events == []


def test_cue_release_is_reported_for_cdj_style_preview():
    mapping = MidiMapping(name="test")
    mapping.set_note_binding(0, 10, "0:CUE")
    driver = GenericMidiDriver("c1", "port", mapping, on_event=lambda e: None)

    events = _events(driver, mido.Message("note_on", channel=0, note=10, velocity=0))
    assert [(e.action.name, e.value) for e in events] == [("CUE", -1.0)]


def test_unmapped_note_is_ignored():
    driver = GenericMidiDriver("c1", "port", MidiMapping(name="test"), on_event=lambda e: None)
    events = _events(driver, mido.Message("note_on", channel=0, note=99, velocity=127))
    assert events == []


def test_jog_touch_fires_on_both_press_and_release():
    mapping = MidiMapping(name="test")
    mapping.set_note_binding(0, 10, "0:JOG_TOUCH")
    driver = GenericMidiDriver("c1", "port", mapping, on_event=lambda e: None)

    events = []
    driver.on_event = events.append
    driver._dispatch(mido.Message("note_on", channel=0, note=10, velocity=127))
    driver._dispatch(mido.Message("note_off", channel=0, note=10, velocity=0))
    assert [e.value for e in events] == [1.0, 0.0]


def test_pad_press_carries_pad_index_as_value():
    mapping = MidiMapping(name="test")
    mapping.set_note_binding(0, 42, "0:PAD_PRESS:5")
    driver = GenericMidiDriver("c1", "port", mapping, on_event=lambda e: None)

    events = _events(driver, mido.Message("note_on", channel=0, note=42, velocity=127))
    assert events[0].action is Action.PAD_PRESS
    assert events[0].value == 5.0


def test_cc_bipolar_scales_to_minus_one_to_one():
    mapping = MidiMapping(name="test")
    mapping.set_cc_binding(0, 3, "0:FILTER")
    driver = GenericMidiDriver("c1", "port", mapping, on_event=lambda e: None)

    events = _events(driver, mido.Message("control_change", channel=0, control=3, value=127))
    assert abs(events[0].value - 1.0) < 0.02
    events = _events(driver, mido.Message("control_change", channel=0, control=3, value=0))
    assert abs(events[0].value + 1.0) < 0.02


def test_cc_relative_centers_at_64():
    mapping = MidiMapping(name="test")
    mapping.set_cc_binding(0, 26, "0:JOG_MOVE")
    driver = GenericMidiDriver("c1", "port", mapping, on_event=lambda e: None)

    events = _events(driver, mido.Message("control_change", channel=0, control=26, value=64))
    assert events[0].value == 0.0
    events = _events(driver, mido.Message("control_change", channel=0, control=26, value=127))
    assert events[0].value > 0


def test_cc_trigger_only_fires_on_positive_value():
    mapping = MidiMapping(name="test")
    mapping.set_cc_binding(0, 13, "0:PFL_TOGGLE")
    driver = GenericMidiDriver("c1", "port", mapping, on_event=lambda e: None)

    assert _events(driver, mido.Message("control_change", channel=0, control=13, value=0)) == []
    events = _events(driver, mido.Message("control_change", channel=0, control=13, value=127))
    assert len(events) == 1
    assert events[0].action is Action.PFL_TOGGLE


def test_learn_captures_next_note_and_calls_callback():
    driver = GenericMidiDriver("c1", "port", MidiMapping(name="test"), on_event=lambda e: None)
    learned = []
    driver.on_learned = learned.append

    driver.start_learning("1:CUE")
    assert driver.is_learning
    driver._dispatch(mido.Message("note_on", channel=1, note=55, velocity=100))

    assert not driver.is_learning
    assert learned == ["1:CUE"]
    assert driver.mapping.note_map[(1, 55)] == "1:CUE"


def test_learn_captures_next_cc():
    driver = GenericMidiDriver("c1", "port", MidiMapping(name="test"), on_event=lambda e: None)
    driver.start_learning("0:FILTER")
    driver._dispatch(mido.Message("control_change", channel=0, control=7, value=64))
    assert driver.mapping.cc_map[(0, 7)] == "0:FILTER"


def test_cancel_learning_stops_capture():
    driver = GenericMidiDriver("c1", "port", MidiMapping(name="test"), on_event=lambda e: None)
    driver.start_learning("0:CUE")
    driver.cancel_learning()
    driver._dispatch(mido.Message("note_on", channel=0, note=1, velocity=127))
    assert driver.mapping.note_map == {}


def test_ddj400_default_mapping_plays_deck_via_dispatch():
    mapping = default_mapping_for_port("DDJ-400")
    driver = GenericMidiDriver("c1", "port", mapping, on_event=lambda e: None)
    events = _events(driver, mido.Message("note_on", channel=0, note=0x0B, velocity=127))
    assert events[0].action is Action.PLAY_PAUSE
    assert events[0].deck_slot == 0
