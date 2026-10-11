"""Built-in Pioneer DDJ-FLX4 / DDJ-400 mappings: table sanity, port-name detection, raw
mido messages -> ControllerEvents, and LED output - all without a MIDI device (the driver's
`_dispatch` is fed real `mido.Message`s, LEDs go to a fake output port)."""
import mido
import pytest

from moum_deck.audio.engine import Mixer
from moum_deck.config import AppSettings
from moum_deck.controllers import manager as mgr
from moum_deck.controllers.actions import Action
from moum_deck.controllers.led_state import DeckLedState, HotCueLed
from moum_deck.controllers.midi_driver import GenericMidiDriver
from moum_deck.controllers.midi_mapping import (
    KNOWN_DEVICE_MAPPINGS, MidiMapping, default_mapping_for_port, is_known_device, is_valid_target,
)
from moum_deck.ui import theme
from moum_deck.ui.controller_setup_dialog import layout_for_controller
from moum_deck.ui.onboarding import four_channel_hint_for, is_supported_label, suggest_output

FLX4_PORT_NAMES = ["DDJ-FLX4", "DDJ-FLX4 0", "DDJ-FLX4 MIDI 1", "DDJ-FLX4:DDJ-FLX4 MIDI 1 20:0", "Pioneer DDJ-FLX4"]
MODELS = {"DDJ-FLX4": "DDJ-FLX4 0", "DDJ-400": "DDJ-400 0"}


class FakeOut:
    def __init__(self):
        self.sent = []

    def send(self, msg):
        self.sent.append(msg)


def _driver(port="DDJ-FLX4 0"):
    events = []
    driver = GenericMidiDriver("midi:" + port, port, default_mapping_for_port(port), on_event=events.append)
    return driver, events


def _feed(driver, events, *msgs):
    events.clear()
    for msg in msgs:
        driver._dispatch(msg)
    return list(events)


def note(ch, n, v=127):
    return mido.Message("note_on", channel=ch, note=n, velocity=v)


def cc(ch, n, v):
    return mido.Message("control_change", channel=ch, control=n, value=v)


# ---- tables -------------------------------------------------------------------------------
@pytest.mark.parametrize("model", list(MODELS))
def test_mapping_tables_are_valid_midi(model):
    m = default_mapping_for_port(MODELS[model])
    assert m.name.startswith(model)
    keys = list(m.note_map) + list(m.cc_map) + list(m.cc_lsb) + list(m.cc_lsb.values()) + list(m.pad_note_modes)
    leds = [*m.led_play.values(), *m.led_cue.values(), *m.led_sync.values(), *m.led_pfl.values(),
            *m.led_loop.values(), *m.led_fx.values(), *m.vu_cc.values()]
    leds += [b for modes in m.led_pad_mode.values() for b in modes.values()]
    leds += [(ch, first + i) for modes in m.led_pad_layers.values() for bases in modes.values()
             for ch, first in bases for i in range(8)]
    for ch, num in keys + leds:
        assert 0 <= ch <= 15 and 0 <= num <= 127, (ch, num)
    for target in list(m.note_map.values()) + list(m.cc_map.values()):
        assert is_valid_target(target), target
    # a dict can't bind one (channel, number) twice; an LSB must never also be a plain CC
    assert not set(m.cc_lsb) & set(m.cc_map)
    for lsb_key, msb_key in m.cc_lsb.items():
        assert msb_key in m.cc_map and lsb_key[1] == msb_key[1] + 0x20
    # every pad-mode-tagged note is a pad
    for key, mode in m.pad_note_modes.items():
        assert m.note_map[key].split(":")[1] == "PAD_PRESS"
        assert mode in ("PAD_MODE_HOTCUE", "PAD_MODE_LOOP", "PAD_MODE_BEATJUMP")


def test_ddj400_numbers_follow_the_official_list():
    m = default_mapping_for_port("DDJ-400")
    assert m.note_map[(0, 0x36)] == "0:JOG_TOUCH"          # was 0x9B (155): not a MIDI note at all
    assert m.cc_map[(0, 0x22)] == "0:JOG_MOVE" and m.cc_map[(1, 0x21)] == "1:JOG_MOVE"
    assert m.cc_map[(0, 0x00)] == "0:TEMPO_FADER"
    assert m.cc_map[(1, 0x13)] == "1:CHANNEL_VOLUME"
    assert (m.cc_map[(0, 0x07)], m.cc_map[(0, 0x0B)], m.cc_map[(0, 0x0F)]) == ("0:EQ_HIGH", "0:EQ_MID", "0:EQ_LOW")
    assert m.cc_map[(0, 0x04)] == "0:TRIM_GAIN"
    assert m.cc_map[(6, 0x17)] == "0:FILTER" and m.cc_map[(6, 0x18)] == "1:FILTER"
    assert m.cc_map[(6, 0x1F)] == "G:CROSSFADER"
    assert m.note_map[(0, 0x54)] == "0:PFL_TOGGLE"
    assert m.note_map[(0, 0x10)] == "0:LOOP_IN" and m.note_map[(0, 0x11)] == "0:LOOP_OUT"
    assert m.note_map[(0, 0x20)] == "0:PAD_MODE_BEATJUMP"
    assert m.note_map[(7, 0x00)] == "0:PAD_PRESS:0" and m.note_map[(9, 0x07)] == "1:PAD_PRESS:7"
    # numbers the old placeholder used that mean something else on the real device
    assert (0, 0x9B) not in m.note_map and (15, 0x0B) not in m.cc_map and (0, 0x1A) not in m.cc_map


# ---- detection ----------------------------------------------------------------------------
@pytest.mark.parametrize("port", FLX4_PORT_NAMES)
def test_flx4_port_names_get_the_flx4_default(port):
    assert is_known_device(port)
    m = default_mapping_for_port(port)
    assert m.name.startswith("DDJ-FLX4")
    assert m.note_map[(0, 0x0B)] == "0:PLAY_PAUSE"


def test_flx4_default_is_a_copy():
    a = default_mapping_for_port("DDJ-FLX4")
    a.note_map.clear()
    assert default_mapping_for_port("DDJ-FLX4").note_map
    assert KNOWN_DEVICE_MAPPINGS["DDJ-FLX4"].note_map


def test_flx4_labels_in_the_ui():
    assert is_supported_label("DDJ-FLX4 0")
    assert theme.short_controller_name("DDJ-FLX4 MIDI 1") == "DDJ-FLX4"
    assert theme.controller_color("DDJ-FLX4 0") == theme.DDJ
    assert layout_for_controller("midi", "DDJ-FLX4 0") == "ddj400"
    assert four_channel_hint_for("DDJ-FLX4")
    assert not four_channel_hint_for("Some Box")
    devices = [("Speakers (Realtek)", "Windows WASAPI"), ("Speakers (DDJ-FLX4)", "Windows WASAPI"),
               ("Speakers (DDJ-FLX4)", "MME")]
    assert suggest_output("DDJ-FLX4 0", devices, windows=True) == ("Speakers (DDJ-FLX4)", "Windows WASAPI")


class _FakeMidi:
    ports = []

    def __init__(self, cid, label, mapping, handle, on_learned=None):
        self.label, self.mapping, self.failed = label, mapping, False

    @staticmethod
    def list_ports():
        return _FakeMidi.ports

    def start(self):
        pass

    def stop(self):
        pass


def test_flx4_is_enabled_by_default_in_devices(monkeypatch):
    _FakeMidi.ports = ["Minifuse 2", "DDJ-FLX4 0"]
    monkeypatch.setattr(mgr, "GenericMidiDriver", _FakeMidi)
    monkeypatch.setattr(mgr.S2Mk3Driver, "find_device_path", staticmethod(lambda: None))
    settings = AppSettings()
    monkeypatch.setattr(settings, "save", lambda: None)
    m = mgr.ControllerManager(Mixer(["1", "2", "3", "4"]), settings)
    m.refresh_now()
    devices = {cid: (enabled, used) for cid, _k, _l, enabled, used in m.detected_devices()}
    assert devices["midi:DDJ-FLX4 0"] == (True, True)
    assert devices["midi:Minifuse 2"] == (False, False)
    assert m.driver_for_controller("midi:DDJ-FLX4 0").mapping.name.startswith("DDJ-FLX4")


def test_saved_flx4_mapping_gets_led_extras(monkeypatch):
    _FakeMidi.ports = ["DDJ-FLX4 0"]
    monkeypatch.setattr(mgr, "GenericMidiDriver", _FakeMidi)
    monkeypatch.setattr(mgr.S2Mk3Driver, "find_device_path", staticmethod(lambda: None))
    settings = AppSettings()
    monkeypatch.setattr(settings, "save", lambda: None)
    old = MidiMapping(name="DDJ-FLX4 0")
    old.set_note_binding(0, 0x0B, "0:PLAY_PAUSE")
    settings.custom_midi_mappings["DDJ-FLX4 0"] = old.to_dict()
    m = mgr.ControllerManager(Mixer(["1", "2", "3", "4"]), settings)
    m.refresh_now()
    mapping = m.driver_for_controller("midi:DDJ-FLX4 0").mapping
    assert mapping.note_map == {(0, 0x0B): "0:PLAY_PAUSE"}     # the user's bindings stay
    assert mapping.led_sync and mapping.cc_lsb and mapping.vu_cc


def test_mapping_extras_round_trip():
    m = default_mapping_for_port("DDJ-FLX4")
    back = MidiMapping.from_dict(m.to_dict())
    for name in ("note_map", "cc_map", "cc_lsb", "pad_note_modes", "led_sync", "led_pfl", "led_loop",
                 "led_pad_mode", "led_pad_layers", "led_fx", "vu_cc", "init_sysex", "pad_dim_velocity"):
        assert getattr(back, name) == getattr(m, name), name


# ---- raw messages -> events ----------------------------------------------------------------
@pytest.mark.parametrize("model", list(MODELS))
def test_transport_buttons(model):
    d, ev = _driver(MODELS[model])
    e = _feed(d, ev, note(1, 0x0B))
    assert [(x.deck_slot, x.action) for x in e] == [(1, Action.PLAY_PAUSE)]
    e = _feed(d, ev, note(0, 0x0C), note(0, 0x0C, 0))
    assert [(x.action, x.value) for x in e] == [(Action.CUE, 0.0), (Action.CUE, -1.0)]
    assert _feed(d, ev, note(0, 0x58))[0].action is Action.SYNC
    assert _feed(d, ev, note(0, 0x60))[0].action is Action.PITCH_RANGE_CYCLE
    e = _feed(d, ev, note(1, 0x3F), note(1, 0x3F, 0))
    assert [(x.deck_slot, x.action, x.value) for x in e] == [(1, Action.SHIFT, 1.0), (1, Action.SHIFT, 0.0)]
    assert _feed(d, ev, note(0, 0x54))[0].action is Action.PFL_TOGGLE
    assert _feed(d, ev, note(0, 0x68))[0].action is Action.BPM_TAP
    assert _feed(d, ev, note(0, 0x10))[0].action is Action.LOOP_IN
    assert _feed(d, ev, note(0, 0x11))[0].action is Action.LOOP_OUT
    assert _feed(d, ev, note(0, 0x51))[0].action is Action.LOOP_HALVE
    assert _feed(d, ev, note(0, 0x53))[0].action is Action.LOOP_DOUBLE
    assert _feed(d, ev, note(0, 0x4C))[0].action is Action.LOOP_HALVE
    assert _feed(d, ev, note(0, 0x4E))[0].action is Action.LOOP_DOUBLE
    four_beat = Action.LOOP_ACTIVATE if model == "DDJ-FLX4" else Action.RELOOP
    assert _feed(d, ev, note(0, 0x4D))[0].action is four_beat


def test_jog_touch_and_rotation():
    d, ev = _driver()
    e = _feed(d, ev, note(0, 0x36), note(0, 0x36, 0))
    assert [(x.action, x.value) for x in e] == [(Action.JOG_TOUCH, 1.0), (Action.JOG_TOUCH, 0.0)]
    for jog_cc in (0x21, 0x22, 0x23, 0x29):
        cw, ccw = _feed(d, ev, cc(1, jog_cc, 0x41), cc(1, jog_cc, 0x3F))
        assert cw.action is Action.JOG_MOVE and cw.deck_slot == 1
        assert cw.value > 0 > ccw.value


def test_tempo_fader_is_14_bit():
    d, ev = _driver()
    # the first MSB goes through at 7 bits (no LSB seen yet), then MSB + LSB pairs
    assert _feed(d, ev, cc(0, 0x00, 0))[0].value == pytest.approx(-1.0)
    e = _feed(d, ev, cc(0, 0x00, 0x40), cc(0, 0x20, 0x00))
    assert [x.value for x in e] == [0.0]                     # held MSB + LSB -> exactly centre
    e = _feed(d, ev, cc(0, 0x00, 0x40), cc(0, 0x20, 0x40))
    assert len(e) == 1 and e[0].action is Action.TEMPO_FADER
    assert e[0].value == pytest.approx(64 / 8191, abs=1e-6)   # finer than one 7-bit step
    e = _feed(d, ev, cc(0, 0x00, 0x7F), cc(0, 0x20, 0x7F))
    assert e[0].value == pytest.approx(1.0)
    assert _feed(d, ev, cc(0, 0x20, 0x10)) == []            # a stray LSB (no MSB pending) is ignored


@pytest.mark.parametrize("msb,lsb,slot,action,expected", [
    ((0, 0x13), 0x33, 0, Action.CHANNEL_VOLUME, 1.0),
    ((1, 0x04), 0x24, 1, Action.TRIM_GAIN, 1.0),
    ((0, 0x07), 0x27, 0, Action.EQ_HIGH, 1.0),
    ((0, 0x0B), 0x2B, 0, Action.EQ_MID, 1.0),
    ((1, 0x0F), 0x2F, 1, Action.EQ_LOW, 1.0),
    ((6, 0x17), 0x37, 0, Action.FILTER, 1.0),
    ((6, 0x18), 0x38, 1, Action.FILTER, 1.0),
    ((6, 0x1F), 0x3F, 0, Action.CROSSFADER, 1.0),
    ((6, 0x0C), 0x2C, 0, Action.HEADPHONE_MIX, 1.0),
])
def test_faders_and_knobs(msb, lsb, slot, action, expected):
    d, ev = _driver()
    e = _feed(d, ev, cc(msb[0], msb[1], 0x7F), cc(msb[0], lsb, 0x7F))
    assert e[-1].action is action and e[-1].deck_slot == slot
    assert e[-1].value == pytest.approx(expected)
    e = _feed(d, ev, cc(msb[0], msb[1], 0), cc(msb[0], lsb, 0))
    assert len(e) == 1 and e[0].value == pytest.approx(-1.0 if action in (Action.EQ_HIGH, Action.EQ_MID,
                                                                          Action.EQ_LOW, Action.FILTER,
                                                                          Action.CROSSFADER) else 0.0)


def test_browse_and_load():
    d, ev = _driver()
    assert [x.value for x in _feed(d, ev, cc(6, 0x40, 1), cc(6, 0x40, 127), cc(6, 0x40, 3))] == [1.0, -1.0, 3.0]
    assert _feed(d, ev, note(6, 0x41))[0].action is Action.BROWSE_PRESS
    e = _feed(d, ev, note(6, 0x46), note(6, 0x47))
    assert [(x.deck_slot, x.action) for x in e] == [(0, Action.LOAD), (1, Action.LOAD)]
    e = _feed(d, ev, note(6, 0x68), note(6, 0x7A))
    assert [(x.deck_slot, x.action) for x in e] == [(0, Action.ADD_TO_PLAYLIST), (1, Action.ADD_TO_PLAYLIST)]


def test_hot_cue_pads_and_shift_delete():
    d, ev = _driver()
    e = _feed(d, ev, note(7, 0x02), note(7, 0x02, 0))
    assert [(x.action, x.value) for x in e] == [
        (Action.PAD_MODE_HOTCUE, 0.0), (Action.PAD_PRESS, 2.0), (Action.PAD_PRESS, -3.0)]
    e = _feed(d, ev, note(10, 0x07))                         # deck 2, SHIFT layer
    assert [(x.deck_slot, x.action) for x in e][-1] == (1, Action.PAD_PRESS)
    # beat loop / beat jump pads send other notes and switch the app's pad mode with them
    assert _feed(d, ev, note(9, 0x63))[0].action is Action.PAD_MODE_LOOP
    assert _feed(d, ev, note(7, 0x25))[0].action is Action.PAD_MODE_BEATJUMP
    for button, mode in ((0x1B, Action.PAD_MODE_HOTCUE), (0x6D, Action.PAD_MODE_LOOP), (0x20, Action.PAD_MODE_BEATJUMP)):
        assert _feed(d, ev, note(0, button))[0].action is mode


def test_shift_pad_deletes_hot_cue_through_the_session():
    from moum_deck.controllers.session import ControllerSession
    mixer = Mixer(["1", "2", "3", "4"])
    session = ControllerSession("midi:DDJ-FLX4 0", mixer, ("1", "2"))
    deck = mixer.decks["1"]
    calls = []
    deck.delete_hot_cue = lambda n: calls.append(("delete", n))
    deck.hot_cue_release = lambda n: None
    d = GenericMidiDriver("c", "DDJ-FLX4 0", default_mapping_for_port("DDJ-FLX4 0"), on_event=session.handle)
    for msg in (note(0, 0x3F), note(8, 0x03), note(8, 0x03, 0), note(0, 0x3F, 0)):
        d._dispatch(msg)
    assert calls == [("delete", 4)]


def test_beat_fx_button():
    d, ev = _driver()
    e = _feed(d, ev, note(4, 0x47))
    assert (e[0].action, e[0].value) == (Action.FX_SELECT, 0.0)


# ---- LEDs ----------------------------------------------------------------------------------
def _state(**kw):
    pads = {i: HotCueLed(lit=False) for i in range(8)}
    pads[1] = HotCueLed(lit=True)
    pads[5] = HotCueLed(lit=True, bright=False)
    base = dict(loaded=True, playing=True, cue_lit=True, keylock=False, quantize=True, loop_active=True,
                pad_mode=Action.PAD_MODE_HOTCUE, hot_cue_pads=pads, pfl=True, synced=True, vu=0.5, fx=(True,))
    base.update(kw)
    return DeckLedState(**base)


def _notes(out):
    return {(m.channel, m.note): m.velocity for m in out.sent if m.type == "note_on"}


def test_flx4_leds():
    d, _ev = _driver()
    out = FakeOut()
    d._out_port = out
    d.update_leds(0, _state())
    lit = _notes(out)
    for key in ((0, 0x0B), (0, 0x0C), (0, 0x58), (0, 0x54), (0, 0x4D), (0, 0x1B), (4, 0x47)):
        assert lit[key] == 127, key
    assert lit[(0, 0x6D)] == 0 and lit[(0, 0x20)] == 0       # the other pad mode buttons dark
    assert lit[(7, 0x01)] == 127 and lit[(8, 0x01)] == 127   # hot cue pad 2, both layers
    assert lit[(7, 0x05)] == 0x20                            # dimmed pad
    assert lit[(7, 0x00)] == 0 and lit[(7, 0x61)] == 0       # empty pad, other mode dark
    vu = [m for m in out.sent if m.type == "control_change"]
    assert [(m.channel, m.control, m.value) for m in vu] == [(0, 0x02, 64)]

    out.sent.clear()
    d.update_leds(0, _state())
    assert out.sent == []                                     # unchanged: nothing resent

    d.update_leds(0, _state(pad_mode=Action.PAD_MODE_LOOP, playing=False))
    lit = _notes(out)
    assert lit[(0, 0x0B)] == 0 and lit[(0, 0x6D)] == 127 and lit[(0, 0x1B)] == 0
    assert lit[(7, 0x61)] == 127 and lit[(7, 0x01)] == 0     # pads moved to the BEAT LOOP notes


def test_ddj400_dim_pads_stay_dark():
    d, _ev = _driver("DDJ-400")
    out = FakeOut()
    d._out_port = out
    d.update_leds(1, _state())
    lit = _notes(out)
    assert lit[(9, 0x01)] == 127 and lit[(9, 0x05)] == 0 and lit[(1, 0x58)] == 127


def test_flx4_init_sysex():
    out = FakeOut()
    d, _ev = _driver()
    d._out_port = out
    d._send_init()
    sysex = [m for m in out.sent if m.type == "sysex"]
    assert len(sysex) == 1 and list(sysex[0].data)[:3] == [0x00, 0x40, 0x05]
    d400, _ev = _driver("DDJ-400")
    out400 = FakeOut()
    d400._out_port = out400
    d400._send_init()
    assert out400.sent == []                                  # the DDJ-400 gets none
