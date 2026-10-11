from moum_deck.controllers.actions import Action
from moum_deck.controllers.midi_mapping import (
    GLOBAL_SLOT, MidiMapping, all_targets, default_mapping_for_port, make_target,
    parse_target, target_label,
)


def test_make_and_parse_target_round_trip_simple():
    target = make_target("0", "PLAY_PAUSE", None)
    slot, action, payload = parse_target(target)
    assert slot == 0
    assert action is Action.PLAY_PAUSE
    assert payload == 0.0


def test_make_and_parse_target_round_trip_with_payload():
    target = make_target("1", "PAD_PRESS", 5)
    slot, action, payload = parse_target(target)
    assert slot == 1
    assert action is Action.PAD_PRESS
    assert payload == 5.0


def test_global_target_maps_to_slot_zero():
    target = make_target(GLOBAL_SLOT, "CROSSFADER", None)
    slot, action, _ = parse_target(target)
    assert slot == 0
    assert action is Action.CROSSFADER


def test_all_targets_has_no_duplicates():
    targets = all_targets()
    assert len(targets) == len(set(targets))


def test_target_label_is_readable():
    assert "Deck 1" in target_label(make_target("0", "PLAY_PAUSE", None))
    assert "Pad 4" in target_label(make_target("0", "PAD_PRESS", 3))
    assert "Deck" not in target_label(make_target(GLOBAL_SLOT, "CROSSFADER", None))


def test_default_mapping_for_known_device_name():
    mapping = default_mapping_for_port("Pioneer DDJ-400 MIDI 1")
    assert mapping.note_map  # ships with real content, not empty
    assert mapping.led_play


def test_default_mapping_for_unknown_device_is_empty():
    mapping = default_mapping_for_port("Some Random Controller")
    assert mapping.note_map == {}
    assert mapping.cc_map == {}


def test_set_note_binding_removes_old_binding_for_same_target():
    m = MidiMapping(name="test")
    m.set_note_binding(0, 10, "0:PLAY_PAUSE")
    m.set_note_binding(0, 20, "0:PLAY_PAUSE")  # relearn on a different note
    assert m.note_map == {(0, 20): "0:PLAY_PAUSE"}


def test_set_note_binding_removes_old_binding_for_same_key():
    m = MidiMapping(name="test")
    m.set_note_binding(0, 10, "0:PLAY_PAUSE")
    m.set_note_binding(0, 10, "0:CUE")  # same key, different target
    assert m.note_map == {(0, 10): "0:CUE"}


def test_binding_for_target_finds_note_and_cc():
    m = MidiMapping(name="test")
    m.set_note_binding(0, 10, "0:PLAY_PAUSE")
    m.set_cc_binding(0, 20, "0:FILTER")
    assert m.binding_for_target("0:PLAY_PAUSE") == (0, 10)
    assert m.binding_for_target("0:FILTER") == (0, 20)
    assert m.binding_for_target("0:CUE") is None


def test_mapping_to_dict_and_from_dict_round_trip():
    m = MidiMapping(name="My Controller")
    m.set_note_binding(0, 10, "0:PLAY_PAUSE")
    m.set_cc_binding(1, 20, "1:FILTER")
    m.led_play[0] = (0, 10)

    restored = MidiMapping.from_dict(m.to_dict())
    assert restored.name == "My Controller"
    assert restored.note_map == m.note_map
    assert restored.cc_map == m.cc_map
    assert restored.led_play == m.led_play
