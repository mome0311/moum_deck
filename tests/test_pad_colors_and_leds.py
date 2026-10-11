"""Controller LED stability (no flicker) and the pad colour scheme (pad_colors.py):
config round-trip, LED state uses the mode colour, the S2 MK3 pad bytes, the on-screen pads."""
import numpy as np
import pytest

from moum_deck import pad_colors
from moum_deck.audio.analysis import BeatGrid
from moum_deck.audio.decode import ENGINE_SAMPLERATE, LoadedTrack
from moum_deck.audio.deck import Deck, DeckState, HotCue
from moum_deck.audio.engine import Mixer
from moum_deck.config import AppSettings
from moum_deck.controllers import manager as manager_module
from moum_deck.controllers.actions import Action
from moum_deck.controllers.led_state import DeckLedState, HotCueLed, LedMeter, compute_deck_led_state
from moum_deck.controllers.manager import ControllerManager
from moum_deck.controllers.midi_driver import GenericMidiDriver
from moum_deck.controllers.s2mk3 import (
    LED_BYTE_PLAY, LED_COLORS, LED_OFF, LED_ON, LED_PAD_BASE, PAD_BRIGHT, PAD_DIM, S2Mk3Driver,
    _nearest_palette_color,
)


@pytest.fixture(autouse=True)
def _default_scheme():
    pad_colors.set_current(pad_colors.PadColorScheme())
    yield
    pad_colors.set_current(pad_colors.PadColorScheme())


class FakeHid:
    def __init__(self, fail=0):
        self.written = []
        self.fail = fail

    def write(self, payload):
        if self.fail > 0:
            self.fail -= 1
            raise OSError("write failed")
        self.written.append(bytes(payload))


def _track():
    sr = ENGINE_SAMPLERATE
    sig = np.zeros(sr * 4, dtype=np.float32)
    return LoadedTrack(samples=np.column_stack([sig, sig]), samplerate=sr, duration_sec=4.0, path="x")


def _deck():
    deck = Deck("1")
    deck.load(_track(), beat_grid=BeatGrid(bpm=120.0, first_beat_sec=0.0, beat_period_sec=0.5))
    return deck


# ---- flicker: stable state => no change in the written bytes -------------------------------
def _s2_manager(monkeypatch):
    mixer = Mixer(["1", "2", "3", "4"])
    monkeypatch.setattr(GenericMidiDriver, "list_ports", staticmethod(lambda: []))
    monkeypatch.setattr(S2Mk3Driver, "find_device_path", staticmethod(lambda: b"p"))
    monkeypatch.setattr(S2Mk3Driver, "start", lambda self: None)
    monkeypatch.setattr(S2Mk3Driver, "stop", lambda self: None)
    mgr = ControllerManager(mixer=mixer, settings=AppSettings())
    mgr._check_devices()
    info = mgr._active[manager_module.S2MK3_CONTROLLER_ID]
    info.driver._device = FakeHid()
    return mixer, mgr, info


def test_stable_state_writes_nothing_after_the_first_frame(monkeypatch):
    mixer, mgr, info = _s2_manager(monkeypatch)
    rng = np.random.default_rng(1)
    t = 100.0
    for _ in range(300):
        for did in ("1", "2"):   # the level jitters a little on every audio block
            mixer.decks[did].meter.rms_db = -12.0 + float(rng.uniform(-0.3, 0.3))
        mgr._refresh_leds("hid:s2mk3", info, t)
        t += 0.04
    writes = info.driver._device.written
    assert 1 <= len(writes) <= 3          # the first frame (plus at most the meter settling)
    settled = len(writes)
    for _ in range(300):
        mgr._refresh_leds("hid:s2mk3", info, t)
        t += 0.04
    assert len(info.driver._device.written) == settled


def test_one_write_per_tick_and_both_decks_in_every_report(monkeypatch):
    mixer, mgr, info = _s2_manager(monkeypatch)
    mixer.decks["1"].load(_track())
    mixer.decks["1"].play()
    mixer.decks["2"].load(_track())
    mgr._refresh_leds("hid:s2mk3", info, 1.0)
    writes = info.driver._device.written
    assert len(writes) == 1                      # both decks composed into a single frame
    assert writes[0][LED_BYTE_PLAY[0]] == LED_ON
    assert writes[0][LED_BYTE_PLAY[1]] != LED_ON
    # deck 2 starts: deck 1's bytes must be preserved in the next frame
    mixer.decks["2"].play()
    mgr._refresh_leds("hid:s2mk3", info, 1.04)
    assert writes[-1][LED_BYTE_PLAY[0]] == LED_ON and writes[-1][LED_BYTE_PLAY[1]] == LED_ON
    # one deck's state failing keeps the other deck's bytes in the frame
    mixer.decks["1"].pause()
    real = mixer.decks["2"]
    mixer.decks["2"] = None                      # computing deck 2 fails -> skipped, no crash
    mgr._refresh_leds("hid:s2mk3", info, 1.08)
    mixer.decks["2"] = real
    assert writes[-1][LED_BYTE_PLAY[1]] == LED_ON


def test_failed_write_is_retried_not_forgotten():
    drv = S2Mk3Driver("hid:s2mk3", b"", lambda e: None)
    drv._device = FakeHid(fail=2)
    state = DeckLedState(loaded=True, playing=True, cue_lit=True, keylock=False, quantize=False,
                         loop_active=False, pad_mode=Action.PAD_MODE_HOTCUE)
    for _ in range(4):
        drv.update_leds(0, state)
    assert drv.led_write_failures == 2
    assert len(drv._device.written) == 1         # sent once it worked, then unchanged
    assert drv._device.written[0][LED_BYTE_PLAY[0]] == LED_ON


def test_vu_hysteresis_no_toggling_at_a_segment_boundary():
    m = LedMeter()
    shown = []
    t = 0.0
    for i in range(200):                          # sits right on the boundary between two steps
        level = 0.5 + (0.012 if i % 2 else -0.012)
        shown.append(m.update(level, False, t)[0])
        t += 0.04
    assert len(set(shown[10:])) == 1
    # rises at once, falls gradually, reaches silence
    assert m.update(0.9, False, t)[0] >= 0.85
    t += 0.04
    assert m.update(0.0, False, t)[0] > 0.5
    level = 1.0
    for _ in range(100):
        t += 0.04
        level, _clip = m.update(0.0, False, t)
    assert level == 0.0


def test_clip_lamp_is_held_not_blipped():
    m = LedMeter()
    assert m.update(0.5, True, 1.0)[1] is True
    assert m.update(0.5, False, 1.04)[1] is True
    assert m.update(0.5, False, 2.0)[1] is False


# ---- MIDI --------------------------------------------------------------------------------
def test_midi_send_failure_is_retried_next_tick():
    from moum_deck.controllers.midi_mapping import MidiMapping

    class Out:
        def __init__(self):
            self.fail, self.sent = True, []

        def send(self, msg):
            if self.fail:
                raise OSError("x")
            self.sent.append(msg)

    drv = GenericMidiDriver("c", "p", MidiMapping(name="t"), lambda e: None)
    drv._out_port = Out()
    drv._send_led((0, 11), True)
    drv._out_port.fail = False
    drv._send_led((0, 11), True)
    assert len(drv._out_port.sent) == 1


def test_midi_pads_go_dark_outside_hot_cue_mode():
    from moum_deck.controllers.midi_mapping import MidiMapping

    sent = []

    class Out:
        def send(self, msg):
            sent.append((msg.note, msg.velocity))

    drv = GenericMidiDriver("c", "p", MidiMapping(name="t", led_pad_base={0: (7, 0x40)}), lambda e: None)
    drv._out_port = Out()
    pads = {i: HotCueLed(lit=True) for i in range(8)}
    st = DeckLedState(loaded=True, playing=False, cue_lit=True, keylock=False, quantize=False,
                      loop_active=False, pad_mode=Action.PAD_MODE_HOTCUE, hot_cue_pads=pads)
    drv.update_leds(0, st)
    assert all(v == 127 for _n, v in sent) and len(sent) == 8
    sent.clear()
    st.pad_mode = Action.PAD_MODE_LOOP
    drv.update_leds(0, st)
    assert sorted(sent) == [(0x40 + i, 0) for i in range(8)]


# ---- colour scheme ------------------------------------------------------------------------
def test_pad_colors_config_round_trip_and_junk_is_dropped():
    s = AppSettings()
    assert s.pad_colors == {} and s.hotcue_per_cue_colors is False
    s.pad_colors = {"loop": "#112233", "hotcue": "#AABBCC", "bogus": "#ffffff", "beatjump": "red"}
    s.hotcue_per_cue_colors = True
    s.save()
    loaded = AppSettings.load()
    assert loaded.pad_colors == {"loop": "#112233", "hotcue": "#aabbcc"}
    assert loaded.hotcue_per_cue_colors is True


def test_defaults_land_on_distinct_s2_palette_colours():
    codes = {_nearest_palette_color(pad_colors.DEFAULT_COLORS[m]) for m in pad_colors.MODES}
    assert len(codes) == 3
    assert _nearest_palette_color(pad_colors.DEFAULT_COLORS["loop"]) == LED_COLORS["lightgreen"]


def test_led_state_uses_the_mode_colour():
    deck = _deck()
    deck.set_hot_cue(1, color="#00ff00")
    deck.set_hot_cue(3, color="#0000ff")
    st = compute_deck_led_state(deck, Action.PAD_MODE_HOTCUE)
    hot = pad_colors.DEFAULT_COLORS["hotcue"]
    assert [p.lit for p in st.hot_cue_pads.values()] == [True, False, True, False, False, False, False, False]
    assert st.hot_cue_pads[0].color == hot and st.hot_cue_pads[2].color == hot   # not the per-cue colours

    pad_colors.set_current(pad_colors.PadColorScheme(overrides={"hotcue": "#123456"}, per_cue=True))
    st = compute_deck_led_state(deck, Action.PAD_MODE_HOTCUE)
    assert st.hot_cue_pads[0].color == "#00ff00" and st.hot_cue_pads[2].color == "#0000ff"   # per cue

    pad_colors.set_current(pad_colors.PadColorScheme(overrides={"loop": "#102030", "beatjump": "#405060"}))
    deck.set_loop_beats(4)
    st = compute_deck_led_state(deck, Action.PAD_MODE_LOOP)
    assert all(p.lit and p.color == "#102030" for p in st.hot_cue_pads.values())
    assert [i for i, p in st.hot_cue_pads.items() if p.bright] == [4]    # the 4-beat pad is the active size
    st = compute_deck_led_state(deck, Action.PAD_MODE_BEATJUMP)
    assert all(p.lit and p.color == "#405060" for p in st.hot_cue_pads.values())


def test_s2_pad_bytes_follow_the_scheme_and_brightness():
    deck = _deck()
    deck.set_loop_beats(2)
    drv = S2Mk3Driver("hid:s2mk3", b"", lambda e: None)
    drv._device = FakeHid()
    drv.update_leds(1, compute_deck_led_state(deck, Action.PAD_MODE_LOOP))
    rep = drv._device.written[-1]
    green = _nearest_palette_color(pad_colors.DEFAULT_COLORS["loop"])
    assert rep[LED_PAD_BASE[1] + 3] == green | PAD_BRIGHT      # 2 beats = pad 4 (index 3): active
    assert rep[LED_PAD_BASE[1] + 0] == green | PAD_DIM
    drv.update_leds(1, compute_deck_led_state(deck, Action.PAD_MODE_HOTCUE))   # no cues set: all off
    assert all(drv._device.written[-1][LED_PAD_BASE[1] + i] == LED_OFF for i in range(8))


def test_scheme_helpers():
    assert pad_colors.normalize_hex("#ABCDEF") == "#abcdef" and pad_colors.normalize_hex("abc") is None
    assert pad_colors.contrast_text("#ffffff") == "#141312" and pad_colors.contrast_text("#000000") == "#ffffff"
    assert pad_colors.blend("#000000", "#ffffff", 0.5) == "#808080"
    s = AppSettings()
    s.pad_colors = {"loop": "#010203"}
    assert pad_colors.apply_settings(s).color("loop") == "#010203"
    assert pad_colors.current().color("hotcue") == pad_colors.DEFAULT_COLORS["hotcue"]


# ---- on-screen pads -----------------------------------------------------------------------
def _count_color(pad, hex_color):
    img = pad.grab().toImage()
    target = int(hex_color.lstrip("#"), 16)
    return sum(1 for x in range(0, img.width(), 2) for y in range(0, img.height(), 2)
               if (img.pixel(x, y) & 0xFFFFFF) == target)


def test_deck_widget_pads_follow_the_pad_colour_setting(qtbot):
    from moum_deck.ui.deck_widget import DeckWidget

    d = DeckWidget("A")
    qtbot.addWidget(d)
    d.resize(700, 420)
    d.show()
    state = DeckState(loaded=True, hot_cues={1: HotCue(index=1, position_sec=1.0, color="#2f6bff")})
    d.refresh(state, motion=False)
    assert d.pad_buttons[0].color == pad_colors.DEFAULT_COLORS["hotcue"]      # light palette default
    assert d.pad_buttons[1].assigned is False
    assert _count_color(d.pad_buttons[0], pad_colors.DEFAULT_COLORS["hotcue"]) > 100
    pad_colors.set_current(pad_colors.PadColorScheme(overrides={"hotcue": "#00aa55"}))
    d.refresh(state, motion=False)
    assert d.pad_buttons[0].color == "#00aa55" and _count_color(d.pad_buttons[0], "#00aa55") > 100
    pad_colors.set_current(pad_colors.PadColorScheme(per_cue=True))
    d.refresh(state, motion=False)
    assert d.pad_buttons[0].color == "#2f6bff"

    d._pad_mode = "loop"
    pad_colors.set_current(pad_colors.PadColorScheme(overrides={"loop": "#aa0088"}))
    d.refresh(DeckState(loaded=True, loop_active=True), motion=False)
    assert all(p.color == "#aa0088" for p in d.pad_buttons)
    assert [p.tone for p in d.pad_buttons].count("solid") == 1           # only the active size is solid
    d._pad_mode = "beatjump"
    pad_colors.set_current(pad_colors.PadColorScheme(overrides={"beatjump": "#0088aa"}))
    d.refresh(DeckState(loaded=True), motion=False)
    assert all(p.color == "#0088aa" and p.tone == "tint" for p in d.pad_buttons)


def test_settings_page_edits_the_scheme_live_and_resets(qtbot):
    from moum_deck.ui.settings_dialog import SettingsPage

    s = AppSettings()
    page = SettingsPage(s)
    qtbot.addWidget(page)
    page.set_pad_color("loop", "#ABCDEF")
    assert s.pad_colors == {"loop": "#abcdef"}
    assert pad_colors.current().color("loop") == "#abcdef"               # live
    assert AppSettings.load().pad_colors == {"loop": "#abcdef"}          # persisted
    assert page.pad_swatches["loop"].color == "#abcdef"
    page.set_pad_color("loop", "nonsense")
    assert s.pad_colors == {"loop": "#abcdef"}
    page.pad_cue_segment.changed.emit("per_cue")
    assert s.hotcue_per_cue_colors and pad_colors.current().per_cue
    page._reset_pad_colors()
    assert s.pad_colors == {} and not s.hotcue_per_cue_colors
    assert page.pad_swatches["loop"].color == pad_colors.DEFAULT_COLORS["loop"]
