"""Controller behaviour fixes: tempo soft takeover, pitch-bend release, fader jitter
filter, nibble-packed encoders (browse knob), browse/load routing, embedded artwork."""
import time

import numpy as np
import pytest
import soundfile as sf

from moum_deck.audio.analysis import BeatGrid
from moum_deck.audio.decode import load_audio
from moum_deck.audio.engine import Mixer
from moum_deck.controllers.actions import Action, ControllerEvent
from moum_deck.controllers.hid_driver import GenericHidDriver
from moum_deck.controllers.hid_mapping import (
    KIND_ABSOLUTE, KIND_ENCODER, HidBinding, HidLearner, HidMapping, NoiseProfile,
)
from moum_deck.controllers.session import ControllerSession


def _loaded_deck(tmp_path, mixer, deck_id="1"):
    sr = 44100
    sig = (0.2 * np.sin(2 * np.pi * 220 * np.arange(sr * 2) / sr)).astype("float32")
    path = tmp_path / "t.wav"
    sf.write(str(path), np.column_stack([sig, sig]), sr)
    deck = mixer.decks[deck_id]
    deck.load(load_audio(path), beat_grid=BeatGrid(bpm=120.0, first_beat_sec=0.0, beat_period_sec=0.5))
    return deck


def test_tempo_fader_needs_pickup_after_sync(tmp_path):
    mixer = Mixer(["1", "2", "3", "4"])
    session = ControllerSession("c", mixer, ("1", "2"))
    deck = _loaded_deck(tmp_path, mixer)
    session.handle(ControllerEvent(0, Action.TEMPO_FADER, 0.10))
    assert deck.tempo_percent == pytest.approx(0.10)
    deck.set_tempo_percent(0.50)                     # e.g. SYNC / on-screen fader
    session.handle(ControllerEvent(0, Action.TEMPO_FADER, 0.101))   # resting-fader jitter
    assert deck.tempo_percent == pytest.approx(0.50)                 # synced tempo kept
    session.handle(ControllerEvent(0, Action.TEMPO_FADER, 0.30))
    assert deck.tempo_percent == pytest.approx(0.50)
    session.handle(ControllerEvent(0, Action.TEMPO_FADER, 0.52))    # crossed the synced value
    assert deck.tempo_percent == pytest.approx(0.52)
    session.handle(ControllerEvent(0, Action.TEMPO_FADER, 0.40))    # now it follows again
    assert deck.tempo_percent == pytest.approx(0.40)


def test_sync_before_touching_fader_also_needs_pickup(tmp_path):
    mixer = Mixer(["1", "2", "3", "4"])
    session = ControllerSession("c", mixer, ("1", "2"))
    deck = _loaded_deck(tmp_path, mixer)
    deck.set_tempo_percent(-0.3)
    session.handle(ControllerEvent(0, Action.TEMPO_FADER, 0.2))
    assert deck.tempo_percent == pytest.approx(-0.3)


def test_pitch_bend_wears_off(tmp_path):
    mixer = Mixer(["1", "2", "3", "4"])
    deck = _loaded_deck(tmp_path, mixer)
    deck.play()
    deck.nudge(0.5)                                  # clamped to NUDGE_LIMIT
    assert deck.reader.rate == pytest.approx(1.0 + deck.NUDGE_LIMIT)
    time.sleep(deck.NUDGE_HOLD_SEC + 0.05)
    deck.render(256)
    assert deck.reader.rate == pytest.approx(1.0)


def test_hid_absolute_jitter_is_ignored():
    events = []
    mapping = HidMapping(name="t", bindings={"0:TEMPO_FADER": HidBinding(2, 4, KIND_ABSOLUTE, width=2,
                                                                         raw_min=0, raw_max=4095)})
    driver = GenericHidDriver("hid:t", b"", events.append, mapping=mapping)

    def rep(v):
        return bytes([2, 0, 0, 0, v & 0xFF, v >> 8] + [0] * 10)

    driver.handle_report(rep(2000))
    n = len(events)
    for v in (2002, 1999, 2003, 2001):               # flicker of a few counts
        driver.handle_report(rep(v))
    assert len(events) == n
    driver.handle_report(rep(2100))                  # a real move
    assert len(events) == n + 1
    driver.handle_report(rep(4095))                  # end stop always passes
    assert events[-1].value == pytest.approx(1.0)


def test_nibble_encoder_is_detected_and_wraps():
    noise = NoiseProfile()
    learner = HidLearner("G:BROWSE", noise, baseline={1: bytes([1, 0xA3, 0])})
    for v in (4, 5, 6, 7, 8):
        learner.feed(bytes([1, 0xA0 | v, 0]))        # high nibble = other buttons, fixed
    b = learner.finish()
    assert b.kind == KIND_ENCODER and b.mask == 0x0F and b.wrap == 16
    events = []
    driver = GenericHidDriver("hid:t", b"", events.append, mapping=HidMapping(name="t", bindings={"G:BROWSE": b}))
    for v in (14, 15, 0, 1):                         # wraps 15 -> 0
        driver.handle_report(bytes([1, 0xA0 | v, 0]))
    assert [e.value for e in events] == [1.0, 1.0, 1.0]
    assert all(e.action is Action.BROWSE for e in events)


def test_browse_and_load_are_routed_to_the_ui(tmp_path):
    mixer = Mixer(["1", "2", "3", "4"])
    calls = []
    session = ControllerSession("c", mixer, ("1", "2"), on_ui_action=lambda *a: calls.append(a))
    deck_a = _loaded_deck(tmp_path, mixer, "1")
    session.handle(ControllerEvent(0, Action.BROWSE, -2.0))
    session.handle(ControllerEvent(1, Action.LOAD, 0.0))
    deck_a.play()
    session.handle(ControllerEvent(0, Action.BROWSE_PRESS, 0.0))   # A playing -> goes to B
    assert calls == [("BROWSE", "1", -2.0), ("LOAD", "2", 0.0), ("BROWSE_PRESS", "2", 0.0)]


def test_embedded_flac_cover_is_extracted(tmp_path):
    from mutagen.flac import FLAC, Picture

    from moum_deck.library.artwork import extract_artwork

    path = tmp_path / "c.flac"
    sf.write(str(path), np.zeros((4410, 2), dtype="float32"), 44100)
    assert extract_artwork(path) is None
    audio = FLAC(str(path))
    pic = Picture()
    pic.type = 3
    pic.mime = "image/png"
    pic.data = b"\x89PNG fake cover bytes"
    audio.add_picture(pic)
    audio.save()
    assert extract_artwork(path) == b"\x89PNG fake cover bytes"
    assert extract_artwork(tmp_path / "missing.mp3") is None


def test_scratch_follows_the_hand_and_holds_when_still(tmp_path):
    mixer = Mixer(["1", "2", "3", "4"])
    deck = _loaded_deck(tmp_path, mixer)
    deck._seek_sec(0.5)
    deck.play()
    deck.scratch_start()
    start = deck.reader.position
    for _ in range(20):                       # hand still: platter held, nothing moves
        deck.render(256)
    assert abs(deck.reader.position - start) < 1.0
    for _ in range(40):                       # hand pushes forward 0.1 s in small steps
        deck.scratch_move(0.1 / 40)
        deck.render(256)
    for _ in range(30):
        deck.render(256)
    assert abs(deck.reader.position - (start + 0.1 * deck.samplerate)) < 64
    for _ in range(40):                       # and pulls back: backwards playback
        deck.scratch_move(-0.2 / 40)
        deck.render(256)
    for _ in range(30):
        deck.render(256)
    assert abs(deck.reader.position - (start - 0.1 * deck.samplerate)) < 64
    deck.scratch_stop()
    assert deck.playing and deck.reader.rate == pytest.approx(1.0)


def test_scratch_makes_sound_on_a_paused_deck(tmp_path):
    mixer = Mixer(["1", "2", "3", "4"])
    deck = _loaded_deck(tmp_path, mixer)
    deck._seek_sec(0.5)
    assert not deck.playing
    deck.scratch_start()
    deck.scratch_move(0.05)
    blocks = [deck.render(256) for _ in range(10)]
    assert max(float(np.abs(b).max()) for b in blocks) > 0.01


def test_cdj_cue_preview_and_return(tmp_path):
    mixer = Mixer(["1", "2", "3", "4"])
    deck = _loaded_deck(tmp_path, mixer)
    deck.set_quantize(False)
    deck._seek_sec(0.7)
    deck.cue_button_press()                    # paused: set cue here + preview while held
    assert deck.temp_cue_sec == pytest.approx(0.7, abs=1e-3) and deck.playing
    deck.render(4096)
    deck.cue_button_release()                  # released: back to the cue point, stopped
    assert not deck.playing and deck.position_sec == pytest.approx(0.7, abs=1e-3)
    deck.cue_button_press()
    deck.play_pause_toggle()                   # PLAY while holding CUE: keep playing
    deck.cue_button_release()
    assert deck.playing
    deck.render(4096)
    deck.cue_button_press()                    # playing: jump back to the cue and stop
    assert not deck.playing and deck.position_sec == pytest.approx(0.7, abs=1e-3)


def test_s2mk3_mislearned_bindings_are_repaired():
    from moum_deck.controllers.s2mk3 import default_s2mk3_mapping, repair_s2mk3_mapping, with_s2mk3_defaults
    saved = HidMapping(name="S2", bindings={
        "0:TEMPO_FADER": HidBinding(2, 2, KIND_ABSOLUTE, width=1, raw_min=0, raw_max=15),   # high byte only
        "G:BROWSE": HidBinding(1, 8, KIND_ENCODER, width=2, wrap=16384),                    # over jog touch
        "1:SYNC": HidBinding(1, 5, "button", bit=3),                                        # deliberate remap
    }, calibrations={"0:JOG_MOVE": {"kind": "jog", "ticks_per_rev": 13}})
    saved.bindings["0:JOG_MOVE"] = default_s2mk3_mapping().bindings["0:JOG_MOVE"]
    assert set(repair_s2mk3_mapping(saved)) == {"0:TEMPO_FADER", "G:BROWSE", "0:JOG_MOVE"}
    fixed = with_s2mk3_defaults(saved)
    assert (fixed.bindings["0:TEMPO_FADER"].byte_offset, fixed.bindings["0:TEMPO_FADER"].width) == (1, 2)
    assert fixed.calibrations["0:JOG_MOVE"]["ticks_per_rev"] == 640
    assert fixed.bindings["1:SYNC"].bit == 3                          # user's button choice kept


def test_pad_sets_hot_cue_numbered_1_to_8_and_shift_pad_deletes(tmp_path):
    mixer = Mixer(["1", "2", "3", "4"])
    session = ControllerSession("c", mixer, ("1", "2"))
    deck = _loaded_deck(tmp_path, mixer)
    deck._seek_sec(0.5)
    session.handle(ControllerEvent(0, Action.PAD_PRESS, 0.0))      # pad 1
    assert set(deck.hot_cues) == {1}                                # was stored as "cue 0"
    assert deck.hot_cues[1].color == deck.HOTCUE_COLORS[0]
    session.handle(ControllerEvent(0, Action.SHIFT, 1.0))
    session.handle(ControllerEvent(0, Action.PAD_PRESS, 0.0))      # SHIFT + pad 1: delete
    session.handle(ControllerEvent(0, Action.SHIFT, 0.0))
    assert deck.hot_cues == {}


def test_hot_cue_from_controller_lights_its_pad(tmp_path):
    from moum_deck.controllers.led_state import compute_deck_led_state
    mixer = Mixer(["1", "2", "3", "4"])
    session = ControllerSession("c", mixer, ("1", "2"))
    deck = _loaded_deck(tmp_path, mixer)
    session.handle(ControllerEvent(0, Action.PAD_PRESS, 2.0))      # pad 3
    state = compute_deck_led_state(deck, Action.PAD_MODE_HOTCUE)
    assert state.hot_cue_pads[2].lit and not state.hot_cue_pads[0].lit


def test_sync_state_follows_sync_and_manual_tempo(tmp_path):
    mixer = Mixer(["1", "2", "3", "4"])
    deck = _loaded_deck(tmp_path, mixer)
    deck.sync_to_bpm(126.0)
    assert deck.synced and deck.snapshot().synced
    deck.set_tempo_percent(0.1)
    assert not deck.synced


def test_every_mixer_fx_processes_cleanly():
    from moum_deck.audio.effects import ChannelFx
    fx = ChannelFx(44100)
    rng = np.random.default_rng(0)
    x = (0.3 * rng.standard_normal((1024, 2))).astype(np.float64)
    for i in range(4):
        for amount in (0.1, 0.5, 1.0):
            for _ in range(20):                   # run long enough for delays to fill
                y = fx.process(x, i, 128.0, amount)
            assert y.shape == x.shape and np.all(np.isfinite(y)) and np.abs(y).max() < 10


def test_fx_button_arms_and_filter_knob_applies(tmp_path):
    """Pressing FX alone changes nothing; turning the FILTER knob brings the effect in."""
    mixer = Mixer(["1", "2", "3", "4"])
    deck = _loaded_deck(tmp_path, mixer)
    deck.play()
    ref = Mixer(["1", "2", "3", "4"])
    ref_deck = _loaded_deck(tmp_path, ref)
    ref_deck.play()
    mixer.fx.toggle(0)                                          # Echo armed
    assert mixer.fx.enabled == [True, False, False, False]
    a, _ = mixer.tick(512)
    b, _ = ref.tick(512)
    assert np.allclose(a, b)                                    # knob centred: dry
    for m in (mixer, ref):
        m.decks["1"].filter.position = 0.8
        m.decks["1"].filter.update()
    for _ in range(60):                                         # past the 3/4-beat delay
        a, _ = mixer.tick(512)
        b, _ = ref.tick(512)
    assert not np.allclose(a, b)                                # effect is audible now
    mixer.fx.toggle(0)
    assert mixer.fx.selected is None


def test_echo_repeats_a_click_three_quarters_of_a_beat_later():
    from moum_deck.audio.effects import Echo
    echo = Echo(44100)
    delay = int(0.75 * 60 / 120 * 44100)
    x = np.zeros((delay + 2048, 2))
    x[0] = 1.0
    y = np.concatenate([echo.process(x[i:i + 512], 120.0) for i in range(0, len(x), 512)])
    assert y[delay, 0] == pytest.approx(echo.wet, abs=1e-6)       # amount 1.0


def test_s2mk3_level_meter_and_sync_leds():
    from moum_deck.controllers.led_state import DeckLedState
    from moum_deck.controllers.s2mk3 import LED_BYTE_SYNC, LED_ON, LED_PEAK, LED_VU_BASE, S2Mk3Driver

    class _Dev:
        def __init__(self):
            self.written = []

        def write(self, data):
            self.written.append(bytes(data))

    drv = S2Mk3Driver("hid:s2mk3", b"", lambda e: None)
    drv._device = _Dev()
    state = DeckLedState(loaded=True, playing=True, cue_lit=True, keylock=False, quantize=True, loop_active=False,
                         pad_mode=Action.PAD_MODE_HOTCUE, synced=True, vu=0.5, clip=False, fx=(True, False, False, False))
    drv.update_leds(0, state)
    rep = drv._device.written[-1]
    assert rep[LED_BYTE_SYNC[0]] == LED_ON
    assert [rep[LED_VU_BASE[0] + i] for i in range(5)] == [LED_ON, LED_ON, int(round(0.5 * LED_ON)), 0, 0]
    assert rep[LED_PEAK[0]] == 0
    assert rep[22] == LED_ON                      # FX 1 lit
    n = len(drv._device.written)
    drv.update_leds(0, state)                     # nothing changed: no second USB write
    assert len(drv._device.written) == n


def test_jog_rewinds_a_stopped_deck_smoothly_and_shift_searches_faster(tmp_path):
    """Search / rewind plays through the audio continuously (no jumps), then stops."""
    import time as _time
    mixer = Mixer(["1", "2", "3", "4"])
    session = ControllerSession("c", mixer, ("1", "2"))
    deck = _loaded_deck(tmp_path, mixer)
    deck._seek_sec(1.5)
    session.handle(ControllerEvent(0, Action.JOG_MOVE, -0.5))        # stopped: rewind 0.5 s
    positions = []
    for _ in range(80):
        deck.render(256)
        positions.append(deck.reader.position)
    steps = np.abs(np.diff(positions))
    assert steps.max() <= 256 * deck.SEARCH_MAX_RATE + 1              # continuous, bounded speed
    _time.sleep(deck.SEARCH_RELEASE_SEC + 0.05)
    deck.render(256)
    assert not deck.scratching and not deck.playing                  # released, still stopped
    assert deck.position_sec == pytest.approx(1.0, abs=0.02)
    session.handle(ControllerEvent(0, Action.SHIFT, 1.0))
    session.handle(ControllerEvent(0, Action.JOG_MOVE, -0.1))        # SHIFT: x4 -> 0.4 s
    session.handle(ControllerEvent(0, Action.SHIFT, 0.0))
    for _ in range(120):
        deck.render(256)
    assert deck.position_sec == pytest.approx(0.6, abs=0.02)


def test_grid_mode_jog_moves_grid_and_shift_jog_sets_bpm(tmp_path):
    mixer = Mixer(["1", "2", "3", "4"])
    session = ControllerSession("c", mixer, ("1", "2"))
    deck = _loaded_deck(tmp_path, mixer)
    session.handle(ControllerEvent(0, Action.GRID_MODE, 0.0))
    assert deck.grid_edit
    first = deck.beat_grid.first_beat_sec
    session.handle(ControllerEvent(0, Action.JOG_MOVE, 1.8))         # one turn
    assert deck.beat_grid.first_beat_sec == pytest.approx(first + 1.8 * session.GRID_SEC_PER_SEC)
    session.handle(ControllerEvent(0, Action.SHIFT, 1.0))
    session.handle(ControllerEvent(0, Action.JOG_MOVE, 1.8))
    assert deck.beat_grid.bpm == pytest.approx(120.0 + session.GRID_BPM_PER_TURN)


def test_sync_lock_keeps_beats_aligned(tmp_path):
    """A synced deck whose grid is slightly off tempo still stays on the master's beat."""
    from moum_deck.audio.analysis import BeatGrid
    sr = 44100
    sig = (0.1 * np.sin(2 * np.pi * 220 * np.arange(sr * 20) / sr)).astype("float32")
    path = tmp_path / "long.wav"
    sf.write(str(path), np.column_stack([sig, sig]), sr)
    mixer = Mixer(["1", "2", "3", "4"])
    a, b = mixer.decks["1"], mixer.decks["2"]
    a.load(load_audio(path), beat_grid=BeatGrid(bpm=120.0, first_beat_sec=0.1, beat_period_sec=0.5))
    b.load(load_audio(path), beat_grid=BeatGrid(bpm=120.0, first_beat_sec=0.0, beat_period_sec=0.5))
    a.play()
    b.play()
    assert mixer.sync_deck("1")
    a._seek_sec(a.position_sec + 0.05)                               # knock it 0.1 beat off phase
    for _ in range(int(8 * sr / 256)):                               # 8 seconds of playback
        mixer.tick(256)
    fa = a._beat_phase_sec() / 0.5
    fb = b._beat_phase_sec() / 0.5
    assert abs((fa - fb + 0.5) % 1.0 - 0.5) < 0.02


def test_new_track_keeps_keylock_and_tempo(tmp_path):
    mixer = Mixer(["1", "2", "3", "4"])
    deck = _loaded_deck(tmp_path, mixer)
    deck.set_keylock(True)
    deck.set_tempo_percent(0.5)
    deck = _loaded_deck(tmp_path, mixer)                            # load another track
    assert deck.reader.keylock is True
    assert deck.reader.rate == pytest.approx(1 + 0.5 * deck.pitch_range)


def test_sync_reaches_the_same_bpm_beyond_the_fader_range(tmp_path):
    mixer = Mixer(["1", "2", "3", "4"])
    a = _loaded_deck(tmp_path, mixer, "1")                           # 120 BPM grid
    b = _loaded_deck(tmp_path, mixer, "2")
    from moum_deck.audio.analysis import BeatGrid
    b.beat_grid = BeatGrid(bpm=133.0, first_beat_sec=0.0, beat_period_sec=60 / 133)
    b.play()
    a.set_pitch_range(0.08)                                        # 120 -> 133 needs +10.8%
    assert mixer.sync_deck("1")
    assert a.effective_bpm == pytest.approx(133.0, abs=0.01)
    assert a.synced


def test_sync_works_when_the_other_deck_is_paused(tmp_path):
    mixer = Mixer(["1", "2", "3", "4"])
    a = _loaded_deck(tmp_path, mixer, "1")
    b = _loaded_deck(tmp_path, mixer, "2")
    from moum_deck.audio.analysis import BeatGrid
    b.beat_grid = BeatGrid(bpm=126.0, first_beat_sec=0.0, beat_period_sec=60 / 126)
    assert not b.playing
    assert mixer.sync_deck("1")
    assert a.effective_bpm == pytest.approx(126.0, abs=0.01)


def test_hot_cue_jumps_while_playing_and_previews_while_held_when_stopped(tmp_path):
    mixer = Mixer(["1", "2", "3", "4"])
    session = ControllerSession("c", mixer, ("1", "2"))
    deck = _loaded_deck(tmp_path, mixer)
    deck.set_quantize(False)
    deck._seek_sec(0.4)
    session.handle(ControllerEvent(0, Action.PAD_PRESS, 0.0))       # empty pad: set cue 1 @0.4
    session.handle(ControllerEvent(0, Action.PAD_PRESS, -1.0))
    assert deck.hot_cues[1].position_sec == pytest.approx(0.4, abs=1e-3) and not deck.playing
    # stopped: plays only while held, back to the cue on release
    deck._seek_sec(1.2)
    session.handle(ControllerEvent(0, Action.PAD_PRESS, 0.0))
    assert deck.playing and deck.position_sec == pytest.approx(0.4, abs=1e-3)
    deck.render(8192)
    session.handle(ControllerEvent(0, Action.PAD_PRESS, -1.0))
    assert not deck.playing and deck.position_sec == pytest.approx(0.4, abs=1e-3)
    # playing: jump and keep playing (release does nothing)
    deck._seek_sec(1.5)
    deck.play()
    session.handle(ControllerEvent(0, Action.PAD_PRESS, 0.0))
    assert deck.playing and deck.position_sec == pytest.approx(0.4, abs=1e-3)
    session.handle(ControllerEvent(0, Action.PAD_PRESS, -1.0))
    assert deck.playing
    # held from a stop + PLAY: keeps playing after the pad is released
    deck.pause()
    session.handle(ControllerEvent(0, Action.PAD_PRESS, 0.0))
    session.handle(ControllerEvent(0, Action.PLAY_PAUSE, 0.0))
    session.handle(ControllerEvent(0, Action.PAD_PRESS, -1.0))
    assert deck.playing


def test_fx_knob_curve_is_gentle_near_the_centre():
    from moum_deck.audio.effects import knob_to_amount
    assert knob_to_amount(0.0) == 0.0
    assert knob_to_amount(0.05) == 0.0                           # centre dead zone
    assert knob_to_amount(0.3) < 0.1                             # a little turn = a little effect
    assert knob_to_amount(-0.5) == pytest.approx(knob_to_amount(0.5))
    assert 0.2 < knob_to_amount(0.6) < 0.4
    assert knob_to_amount(1.0) == pytest.approx(1.0)
    xs = np.linspace(0, 1, 50)
    assert np.all(np.diff([knob_to_amount(x) for x in xs]) >= 0)


def test_rewind_spins_down_gradually_into_playback(tmp_path):
    """Letting go of the jog after a rewind slows the search down like a record,
    passing through the slow speeds, then resumes normal playback."""
    import time as _time
    mixer = Mixer(["1", "2", "3", "4"])
    session = ControllerSession("c", mixer, ("1", "2"))
    deck = _loaded_deck(tmp_path, mixer)
    deck._seek_sec(1.5)
    deck.play()
    session.handle(ControllerEvent(0, Action.SHIFT, 1.0))           # playing: SHIFT+jog = search
    session.handle(ControllerEvent(0, Action.JOG_MOVE, -0.3))
    session.handle(ControllerEvent(0, Action.SHIFT, 0.0))
    for _ in range(4):
        deck.render(256)
    assert deck._scratch_rate < -2                                 # rewinding fast
    _time.sleep(deck.SEARCH_RELEASE_SEC + 0.05)
    rates = []
    for _ in range(400):
        deck.render(256)
        if not deck.scratching:
            break
        rates.append(deck._scratch_rate)
    assert not deck.scratching and deck.playing
    assert len(rates) > 20                                         # took a while, not instant
    assert len(rates) * 256 / 44100 < 1.5                          # but no endless crawl
    assert all(r < 0 for r in rates)                               # the REWIND slows down (no slow forward creep-in)
    assert np.all(np.diff(rates) > 0)                              # monotonic slow-down
    assert np.abs(np.diff(rates)).max() < 1.0                      # no sudden speed jumps


def test_fast_rewind_is_quieter_than_playback(tmp_path):
    """A fast search is a little quieter than playback, never boosted or silenced."""
    mixer = Mixer(["1", "2", "3", "4"])
    session = ControllerSession("c", mixer, ("1", "2"))
    deck = _loaded_deck(tmp_path, mixer)
    deck._seek_sec(1.5)
    deck.play()
    normal = np.concatenate([deck.render(256) for _ in range(20)])
    session.handle(ControllerEvent(0, Action.SHIFT, 1.0))
    session.handle(ControllerEvent(0, Action.JOG_MOVE, -0.4))
    session.handle(ControllerEvent(0, Action.SHIFT, 0.0))
    blocks = []
    for _ in range(12):
        blocks.append(deck.render(256))
    assert deck._scratch_rate < -4                                  # searching fast
    fast = np.concatenate(blocks[-4:])
    ratio = np.sqrt(np.mean(fast ** 2)) / np.sqrt(np.mean(normal ** 2))
    assert 0.4 < ratio < 1.0
    assert np.all(np.isfinite(fast))
    assert deck._search_gain(1.0) == 1.0 and 0.6 <= deck._search_gain(-6.0) < 0.7


def test_filter_knob_starts_gently_off_centre():
    """A small turn barely touches the sound; the full turn removes most of it."""
    from moum_deck.audio.dsp import SweepFilter
    sr = 44100
    t = np.arange(sr // 2) / sr
    bass = np.column_stack([np.sin(2 * np.pi * 60 * t)] * 2)
    highs = np.column_stack([np.sin(2 * np.pi * 8000 * t)] * 2)

    def level(pos, sig):
        f = SweepFilter(samplerate=sr, position=pos)
        f.update()
        y = f.process(sig)[sr // 10:]
        return np.sqrt(np.mean(y ** 2)) / np.sqrt(np.mean(sig[sr // 10:] ** 2))

    assert level(0.12, bass) > 0.9            # slight HP turn keeps the kick
    assert level(-0.12, highs) > 0.9          # slight LP turn keeps the hats
    assert level(0.5, bass) < 0.5             # half way: clearly filtered
    assert level(1.0, bass) < 0.05
    assert level(-1.0, highs) < 0.05


def test_fx_character_changes_with_the_knob():
    """Echo repeats last longer the further the knob is turned (not just louder)."""
    from moum_deck.audio.effects import Echo
    sr = 44100
    delay = int(0.75 * 60 / 120 * sr)

    def tail(amount):
        echo = Echo(sr)
        x = np.zeros((delay * 6, 2))
        x[0] = 1.0
        y = np.concatenate([echo.process(x[i:i + 512], 120.0, amount) for i in range(0, len(x), 512)])
        return y[delay * 4, 0] / max(1e-12, y[delay, 0])   # 4th repeat relative to the 1st

    assert tail(1.0) > 10 * tail(0.2)
