"""Regression tests for controller/config robustness: threads surviving bad events,
settings persistence, grid-mode jog, teardown release, MIDI/HID value edge cases."""
import json
import threading

import mido
import numpy as np

from moum_deck.audio.analysis import BeatGrid
from moum_deck.audio.decode import ENGINE_SAMPLERATE, LoadedTrack
from moum_deck.audio.engine import Mixer
from moum_deck.config import AppSettings, ControllerConfig
from moum_deck.controllers.actions import Action, ControllerEvent
from moum_deck.controllers.hid_driver import GenericHidDriver
from moum_deck.controllers.hid_mapping import KIND_BUTTON, HidBinding, HidMapping
from moum_deck.controllers.led_state import compute_deck_led_state
from moum_deck.controllers.midi_driver import GenericMidiDriver
from moum_deck.controllers.midi_mapping import MidiMapping
from moum_deck.controllers.session import ControllerSession
from moum_deck.library.paths import settings_path


def _mixer():
    sr = ENGINE_SAMPLERATE
    sig = (0.3 * np.sin(2 * np.pi * 440 * np.arange(sr * 3) / sr)).astype(np.float32)
    track = LoadedTrack(samples=np.column_stack([sig, sig]), samplerate=sr, duration_sec=3.0, path="x.wav")
    mixer = Mixer(["1", "2", "3", "4"])
    mixer.decks["1"].load(track, beat_grid=BeatGrid(120.0, 0.0, 0.5))
    return mixer


def _report(rid, **bytes_at):
    r = bytearray(16)
    r[0] = rid
    for k, v in bytes_at.items():
        r[int(k[1:])] = v
    return bytes(r)


def _hid(bindings, on_event=None):
    events = []
    driver = GenericHidDriver("hid:t", b"fake", on_event or events.append, HidMapping(name="t", bindings=bindings))
    return driver, events


# ---- 4: threads survive errors; unknown actions tolerated ------------------------------
def test_unknown_action_in_saved_midi_mapping_is_skipped():
    d = MidiMapping(name="x", note_map={(0, 1): "0:PLAY_PAUSE"}).to_dict()
    d["note_map"]["0:2"] = "0:REMOVED_IN_NEWER_VERSION"
    d["cc_map"]["0:3"] = "garbage"
    m = MidiMapping.from_dict(d)
    assert m.note_map == {(0, 1): "0:PLAY_PAUSE"} and m.cc_map == {}


def test_unknown_action_and_extra_fields_in_saved_hid_mapping():
    d = HidMapping(name="x", bindings={"0:CUE": HidBinding(1, 2, KIND_BUTTON, bit=1)}).to_dict()
    d["bindings"]["0:GONE"] = dict(d["bindings"]["0:CUE"])
    d["bindings"]["0:CUE"]["future_field"] = 1
    m = HidMapping.from_dict(d)
    assert list(m.bindings) == ["0:CUE"]


def test_hid_handler_exception_does_not_kill_dispatch():
    calls = []

    def boom(e):
        calls.append(e)
        raise RuntimeError("handler bug")

    driver, _ = _hid({"0:PLAY_PAUSE": HidBinding(1, 2, KIND_BUTTON, bit=0),
                      "0:SYNC": HidBinding(1, 2, KIND_BUTTON, bit=1)}, on_event=boom)
    driver._started_at -= 10
    driver.handle_report(_report(1, b2=0x03))   # both fire; the first raising must not stop the second
    assert len(calls) == 2
    assert driver._errors.count == 2


def test_midi_handler_exception_does_not_end_thread_loop():
    port = [mido.Message("note_on", channel=0, note=10, velocity=127)] * 3
    mapping = MidiMapping(name="t")
    mapping.set_note_binding(0, 10, "0:PLAY_PAUSE")
    seen = []

    def boom(e):
        seen.append(e)
        raise RuntimeError("bug")

    driver = GenericMidiDriver("c", "p", mapping, boom)
    driver._port = port
    driver._running = True
    driver._run()
    assert len(seen) == 3 and not driver.failed


def test_midi_port_error_marks_driver_failed():
    class BadPort:
        def __iter__(self):
            raise OSError("device gone")

    driver = GenericMidiDriver("c", "p", MidiMapping(name="t"), lambda e: None)
    driver._port = BadPort()
    driver._running = True
    driver._run()
    assert driver.failed


# ---- 8: grid mode never scratches ------------------------------------------------------
def test_jog_touch_in_grid_mode_does_not_scratch():
    mixer = _mixer()
    deck = mixer.decks["1"]
    sess = ControllerSession("c", mixer, ("1", "2"))
    sess.handle(ControllerEvent(0, Action.GRID_MODE))
    assert deck.grid_edit
    sess.handle(ControllerEvent(0, Action.JOG_TOUCH, value=1.0))
    assert not deck.scratching
    sess.handle(ControllerEvent(0, Action.JOG_TOUCH, value=0.0))
    assert not deck.scratching


def test_entering_grid_mode_while_touching_ends_the_scratch():
    mixer = _mixer()
    deck = mixer.decks["1"]
    sess = ControllerSession("c", mixer, ("1", "2"))
    sess.handle(ControllerEvent(0, Action.JOG_TOUCH, value=1.0))
    assert deck.scratching
    sess.handle(ControllerEvent(0, Action.GRID_MODE))
    assert not deck.scratching


# ---- 11: LED computation iterates a copy of hot_cues ----------------------------------
def test_led_state_iterates_a_copy_of_hot_cues():
    mixer = _mixer()
    deck = mixer.decks["1"]
    deck.set_hot_cue(1)

    class Racy(dict):
        def items(self):
            it = super().items()
            for k, v in list(it):
                self[k + 100] = v   # another thread adds a cue mid-iteration
                yield k, v

    deck.hot_cues = Racy(deck.hot_cues)
    state = compute_deck_led_state(deck, Action.PAD_MODE_HOTCUE)
    assert state.hot_cue_pads[0].lit


# ---- 14: release on teardown -----------------------------------------------------------
def test_release_all_ends_scratch_cue_and_pad():
    mixer = _mixer()
    deck = mixer.decks["1"]
    sess = ControllerSession("c", mixer, ("1", "2"))
    sess.handle(ControllerEvent(0, Action.JOG_TOUCH, value=1.0))
    sess.handle(ControllerEvent(0, Action.CUE))
    sess.handle(ControllerEvent(0, Action.PAD_PRESS, value=0))
    assert deck.scratching
    sess.release_all()
    assert not deck.scratching and not deck._cue_preview
    assert deck._hotcue_preview is None
    sess.release_all()   # idempotent


def test_manager_teardown_releases_session():
    from moum_deck.controllers.manager import ControllerManager, _ActiveController

    mixer = _mixer()
    mgr = ControllerManager(mixer=mixer, settings=AppSettings())
    mgr.device_enabled = lambda *_a: True       # arbitrary port names: use every device
    sess = ControllerSession("c", mixer, ("1", "2"))

    class Drv:
        def stop(self):
            pass

    mgr._active["c"] = _ActiveController("slot1", Drv(), sess, "midi", "c")
    mgr._slot_to_controller["slot1"] = "c"
    sess.handle(ControllerEvent(0, Action.JOG_TOUCH, value=1.0))
    mgr._teardown_locked("c")
    assert not mixer.decks["1"].scratching


def test_scan_recreates_failed_driver(monkeypatch):
    from moum_deck.controllers import manager as manager_mod
    from moum_deck.controllers.manager import ControllerManager, _ActiveController

    mixer = _mixer()
    mgr = ControllerManager(mixer=mixer, settings=AppSettings())
    mgr.device_enabled = lambda *_a: True       # arbitrary port names: use every device
    sess = ControllerSession("midi:p", mixer, ("1", "2"))
    stopped = []

    class Drv:
        failed = True

        def stop(self):
            stopped.append(1)

    mgr._active["midi:p"] = _ActiveController("slot1", Drv(), sess, "midi", "p")
    mgr._slot_to_controller["slot1"] = "midi:p"
    setups = []
    monkeypatch.setattr(mgr, "_setup_locked", lambda *a: setups.append(a))
    monkeypatch.setattr(manager_mod.GenericMidiDriver, "list_ports", staticmethod(lambda: ["p"]))
    monkeypatch.setattr(manager_mod.S2Mk3Driver, "find_device_path", staticmethod(lambda: None))
    mgr._scan()
    assert stopped and setups and setups[0][0] == "midi:p"


# ---- 13: settings persistence ------------------------------------------------------
def test_settings_unknown_controller_keys_ignored():
    settings_path().write_text(json.dumps({"controllers": [
        {"controller_id": "a", "kind": "midi", "brand_new_field": 3}]}), encoding="utf-8")
    s = AppSettings.load()
    assert s.controllers[0].controller_id == "a"


def test_corrupt_settings_is_backed_up_not_lost():
    settings_path().write_text("{not json", encoding="utf-8")
    s = AppSettings.load()
    assert s.controllers == []
    backups = list(settings_path().parent.glob("settings.json.corrupt-*"))
    assert len(backups) == 1 and backups[0].read_text(encoding="utf-8") == "{not json"


def test_settings_save_is_atomic_and_thread_safe():
    s = AppSettings(controllers=[ControllerConfig("a", "midi")], library_folders=["x" * 2000])
    errors = []

    def worker():
        try:
            for _ in range(20):
                s.save()
                AppSettings.load()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    assert not list(settings_path().parent.glob("settings.json.corrupt-*"))
    assert not settings_path().with_name("settings.json.tmp").exists()
    assert AppSettings.load().controllers[0].controller_id == "a"


# ---- 20: first press after connect -------------------------------------------------
def test_first_button_press_after_connect_is_not_dropped():
    driver, events = _hid({"0:PLAY_PAUSE": HidBinding(1, 2, KIND_BUTTON, bit=0)})
    driver._started_at -= 10   # connected a while ago: a device that only sends on change
    driver.handle_report(_report(1, b2=0x01))   # ...so its first report IS the press
    assert [e.action for e in events] == [Action.PLAY_PAUSE]


def test_button_held_in_the_initial_state_is_a_baseline_not_a_press():
    driver, events = _hid({"0:PLAY_PAUSE": HidBinding(1, 2, KIND_BUTTON, bit=0)})
    driver.handle_report(_report(1, b2=0x01))   # right after connect
    assert events == []


# ---- 23: MIDI bipolar centre ---------------------------------------------------------
def test_midi_bipolar_centre_is_exactly_zero():
    mapping = MidiMapping(name="t")
    mapping.set_cc_binding(0, 5, "0:TEMPO_FADER")
    driver = GenericMidiDriver("c", "p", mapping, lambda e: None)
    values = []
    driver.on_event = lambda e: values.append(e.value)
    for v in (0, 64, 127):
        driver._dispatch(mido.Message("control_change", channel=0, control=5, value=v))
    assert values == [-1.0, 0.0, 1.0]


# ---- 28: HID dispatch perf ---------------------------------------------------------
def test_identical_report_is_skipped_and_mapping_change_picked_up():
    driver, events = _hid({"0:SYNC": HidBinding(1, 2, KIND_BUTTON, bit=0)})
    calls = []
    orig = driver._dispatch_binding
    driver._dispatch_binding = lambda *a: (calls.append(1), orig(*a))
    driver._started_at -= 10
    driver.handle_report(_report(1))
    driver.handle_report(_report(1))
    assert len(calls) == 1
    driver.mapping.set_binding("0:CUE", HidBinding(1, 3, KIND_BUTTON, bit=0))   # e.g. learned
    driver.handle_report(_report(1, b3=1))
    assert [e.action for e in events] == [Action.CUE]


# ---- 32: MIDI LED diffing ----------------------------------------------------------
def test_midi_leds_only_sent_on_change():
    sent = []

    class Out:
        def send(self, msg):
            sent.append(msg)

    mapping = MidiMapping(name="t", led_play={0: (0, 11)})
    driver = GenericMidiDriver("c", "p", mapping, lambda e: None)
    driver._out_port = Out()
    for _ in range(5):
        driver._send_led((0, 11), True)
    assert len(sent) == 1
    driver._send_led((0, 11), False)
    assert len(sent) == 2
    driver._led_sent.clear()   # reopen
    driver._send_led((0, 11), False)
    assert len(sent) == 3


def test_hot_cue_preview_released_after_pad_mode_switch():
    from moum_deck.audio.engine import Mixer
    from moum_deck.controllers.actions import Action, ControllerEvent
    from moum_deck.controllers.session import ControllerSession

    class _Deck:
        def __init__(self):
            self.released = []

        def hot_cue_release(self, n):
            self.released.append(n)

    mixer = Mixer(["1", "2", "3", "4"])
    session = ControllerSession("c", mixer, ("1", "2"))
    fake = _Deck()
    mixer.decks["1"] = fake
    session._pad_held[0] = 3                                    # pad 3 held in hot cue mode
    session.handle(ControllerEvent(0, Action.PAD_MODE_LOOP, 0.0))
    session.handle(ControllerEvent(0, Action.PAD_PRESS, -3.0))  # released after the switch
    assert fake.released == [3]
