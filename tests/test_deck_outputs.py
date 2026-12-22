"""Deck outputs: every deck on its own channel pair of one device (to record each deck live in a DAW)."""
import numpy as np
import pytest

import moum_deck.audio.engine as eng
from moum_deck.audio.decode import LoadedTrack
from moum_deck.audio.engine import AudioEngine, DeckOutputConfig
from moum_deck.config import AppSettings, _even_channel

SR = 44100


class _Stream:
    def __init__(self, **kw):
        self.kw = kw
        self.callback = kw["callback"]
        self.started = self.closed = False

    def start(self):
        self.started = True

    def stop(self):
        pass

    def close(self):
        self.closed = True


def _patch(monkeypatch, channels):
    made = []
    monkeypatch.setattr(eng.sd, "query_devices", lambda i=None: {"name": "Dev", "hostapi": 0, "max_output_channels": channels})
    monkeypatch.setattr(eng, "resolve_device", lambda name, api="": 3)

    def make(**kw):
        made.append(_Stream(**kw))
        return made[-1]
    monkeypatch.setattr(eng.sd, "OutputStream", make)
    return made


def _engine(n=2):
    engine = AudioEngine([str(i + 1) for i in range(n)], samplerate=SR)
    sig = (0.5 * np.sin(2 * np.pi * 220 * np.arange(SR * 5) / SR)).astype("float32")
    track = LoadedTrack(samples=np.column_stack([sig, sig]), samplerate=SR, duration_sec=5.0, path="x")
    for deck_id in engine.mixer.decks:
        engine.mixer.decks[deck_id].load(track)
    return engine


def _run(engine, made, ticks=8, frames=512):
    """tick the mixer, then play what the deck-output stream would have asked for: the last callback's block."""
    for _ in range(ticks):
        engine.mixer.tick(frames)
    out = np.zeros((frames, made[-1].kw["channels"]), dtype=np.float32)
    made[-1].callback(out, frames, None, None)
    return out


def test_decks_take_channel_pairs_in_order():
    engine = _engine(4)
    assert engine.deck_output_pairs(0) == {"1": (0, 1), "2": (2, 3), "3": (4, 5), "4": (6, 7)}
    assert engine.deck_output_pairs(4)["1"] == (4, 5)


def test_a_device_with_too_few_channels_is_refused_and_nothing_is_left_open(monkeypatch):
    made = _patch(monkeypatch, 2)
    engine = _engine(2)
    with pytest.raises(ValueError, match="4 are needed"):
        engine.open_deck_outputs(DeckOutputConfig("Dev"))
    assert not made and engine.mixer.deck_out_sink is None


def test_each_deck_sound_arrives_on_its_own_channels_as_heard(monkeypatch):
    made = _patch(monkeypatch, 8)
    engine = _engine(2)
    mixer = engine.mixer
    mixer.limiter_enabled = False
    mixer.channels["1"].volume = 0.5
    mixer.channels["2"].volume = 0.0                    # fader down: nothing on its channels
    mixer.decks["1"].play_pause_toggle()
    mixer.decks["2"].play_pause_toggle()
    engine.open_deck_outputs(DeckOutputConfig("Dev", first_channel=2))
    assert made[0].kw["channels"] == 6 and made[0].started and engine.deck_out_channels == 6
    out = _run(engine, made)
    assert np.allclose(out[:, :2], 0)
    assert abs(out[:, 2]).max() > 0.05 and np.allclose(out[:, 2], out[:, 3])        # deck A on 3/4
    assert np.allclose(out[:, 4:6], 0)                                              # deck B silent on 5/6
    engine.close_deck_outputs()
    assert mixer.deck_out_sink is None and made[0].closed


def test_the_dry_output_ignores_gain_eq_and_the_fader(monkeypatch):
    made = _patch(monkeypatch, 4)
    engine = _engine(2)
    mixer = engine.mixer
    mixer.channels["1"].volume = 0.4
    mixer.decks["1"].trim_gain = 0.2
    mixer.decks["1"].play_pause_toggle()
    engine.open_deck_outputs(DeckOutputConfig("Dev", dry=True))
    out = _run(engine, made)
    assert abs(out[:, 0]).max() > 0.4                   # the 0.5 sine as read from the track
    engine.close_deck_outputs()
    engine.open_deck_outputs(DeckOutputConfig("Dev", dry=False))
    out = _run(engine, made)
    assert 0 < abs(out[:, 0]).max() < 0.2               # x trim 0.2 x fader 0.4 x master


def test_the_master_is_the_same_with_the_outputs_open(monkeypatch):
    made = _patch(monkeypatch, 4)

    def master_of(with_outputs):
        engine = _engine(2)
        for d in engine.mixer.decks.values():
            d.play_pause_toggle()
        if with_outputs:
            engine.open_deck_outputs(DeckOutputConfig("Dev"))
        return np.concatenate([engine.mixer.tick(512)[0] for _ in range(6)])
    assert np.array_equal(master_of(False), master_of(True))


def test_deck_files_and_deck_outputs_can_use_different_kinds_together(monkeypatch, tmp_path):
    made = _patch(monkeypatch, 4)
    engine = _engine(2)
    mixer = engine.mixer
    mixer.channels["1"].volume = 0.5
    mixer.decks["1"].play_pause_toggle()
    engine.start_stems(tmp_path / "d", lambda d: ("AB"[int(d) - 1], "t" + d, ""), dry=False)
    engine.open_deck_outputs(DeckOutputConfig("Dev", dry=True))
    out = _run(engine, made)
    engine.stop_stems()
    import soundfile as sf
    files = list((tmp_path / "d").glob("*.wav"))
    assert len(files) == 1 and not files[0].name.endswith("_dry.wav")
    heard, _ = sf.read(str(files[0]), dtype="float32")
    assert abs(heard).max() < 0.3 and abs(out[:, 0]).max() > 0.4       # the file as heard, the output dry


def test_a_full_channel_count_is_the_fallback_for_apis_that_insist(monkeypatch):
    made = []
    monkeypatch.setattr(eng.sd, "query_devices", lambda i=None: {"max_output_channels": 8})
    monkeypatch.setattr(eng, "resolve_device", lambda name, api="": 1)

    def make(**kw):
        if kw["channels"] != 8:
            raise eng.sd.PortAudioError("Invalid number of channels")
        made.append(_Stream(**kw))
        return made[-1]
    monkeypatch.setattr(eng.sd, "OutputStream", make)
    engine = _engine(2)
    engine.open_deck_outputs(DeckOutputConfig("Dev"))
    assert made[0].kw["channels"] == 8 and engine.deck_out_channels == 8


def test_settings_round_trip_and_first_channel_is_kept_even():
    assert [_even_channel(v) for v in (0, 3, 5, 99, -4, "x", None)] == [0, 2, 4, 30, 0, 0, 0]
    s = AppSettings()
    assert (s.deck_out_enabled, s.deck_out_dry, s.deck_out_first_channel) == (False, False, 0)
    s.deck_out_enabled, s.deck_out_device, s.deck_out_hostapi = True, "VoiceMeeter Aux Input", "MME"
    s.deck_out_dry, s.deck_out_first_channel = True, 4
    s.save()
    t = AppSettings.load()
    assert (t.deck_out_enabled, t.deck_out_device, t.deck_out_hostapi, t.deck_out_dry, t.deck_out_first_channel) == \
        (True, "VoiceMeeter Aux Input", "MME", True, 4)


def test_the_window_reports_a_device_that_cannot_be_opened_and_keeps_playing(qtbot, monkeypatch):
    from moum_deck.ui.main_window import MainWindow

    w = MainWindow()
    try:
        warned = []
        monkeypatch.setattr(w, "_warn", lambda title, text: warned.append(text))
        monkeypatch.setattr(w.audio_engine, "open_deck_outputs",
                            lambda cfg: (_ for _ in ()).throw(ValueError("this device has 2 output channels")))
        w.settings.deck_out_enabled, w.settings.deck_out_device = True, "Some device"
        w._apply_deck_outputs(dialog=True)
        assert warned and "2 output channels" in warned[0] and w.audio_engine.mixer.deck_out_sink is None
        w.settings.deck_out_enabled = False
        w._apply_deck_outputs()
    finally:
        w.close()
        w.controller_manager.stop()
        w.usb_watcher.stop()
        w.audio_engine.close()
        w.library.close_all()


def test_the_settings_page_edits_the_deck_output_settings(qtbot, monkeypatch):
    from moum_deck.ui import settings_dialog
    from moum_deck.ui.settings_dialog import SettingsPage

    monkeypatch.setattr(settings_dialog, "_output_devices", lambda: [("Potato", "MME"), ("Other", "WASAPI")])
    s = AppSettings()
    page = SettingsPage(s, None)
    qtbot.addWidget(page)
    seen = []
    page.deck_out_changed.connect(lambda: seen.append(1))
    page.deck_out_device.setCurrentIndex(1)                  # index 0 is the placeholder
    page.deck_out_first.setCurrentIndex(2)
    page.deck_out_kind.set_current("dry")
    page.deck_out_segment.set_current("on")
    page._deck_out_edited()
    assert seen and (s.deck_out_device, s.deck_out_hostapi) == ("Potato", "MME")
    assert s.deck_out_first_channel == 4 and s.deck_out_dry and s.deck_out_enabled


def test_only_the_decks_on_show_take_channels_even_in_a_four_deck_engine(monkeypatch):
    made = _patch(monkeypatch, 4)                       # a 4-output interface
    engine = _engine(4)                                 # the app's engine always has four decks
    engine.open_deck_outputs(DeckOutputConfig("Dev", decks=("1", "2")))
    assert made[0].kw["channels"] == 4 and engine.deck_out_decks == ("1", "2")
    engine.close_deck_outputs()
    # a first pair of 3-4 on an 8-channel device (VoiceMeeter Potato) with two decks: 4 + 2 = 6 channels
    made2 = _patch(monkeypatch, 8)
    engine.open_deck_outputs(DeckOutputConfig("Dev", first_channel=2, decks=("1", "2")))
    assert made2[0].kw["channels"] == 6
    engine.close_deck_outputs()
    with pytest.raises(ValueError, match="8 are needed"):
        _patch(monkeypatch, 4)
        engine.open_deck_outputs(DeckOutputConfig("Dev"))             # all four decks do need 8


def test_the_window_follows_the_decks_on_show(qtbot, monkeypatch):
    from moum_deck.ui.main_window import MainWindow

    w = MainWindow()
    try:
        opened = []
        monkeypatch.setattr(w.audio_engine, "open_deck_outputs", lambda cfg: opened.append(cfg.decks))
        w.settings.deck_out_enabled, w.settings.deck_out_device = True, "Dev"
        w.settings.deck_count = 2
        w._apply_deck_outputs()
        assert opened == [("1", "2")]
        w.audio_engine._deck_out = (None, ("1", "2"), w.audio_engine.master_block_frames)   # what the stream carries
        w._apply_deck_outputs(only_if_changed=True)
        assert len(opened) == 1                                     # unchanged: not reopened
        w._set_deck_count(4)
        assert opened[-1] == ("1", "2", "3", "4")
    finally:
        w.close()
        w.controller_manager.stop()
        w.usb_watcher.stop()
        w.audio_engine.close()
        w.library.close_all()


def test_a_missing_device_at_start_up_is_one_note_not_a_dialog(qtbot, monkeypatch):
    from moum_deck.ui.main_window import MainWindow

    w = MainWindow()
    try:
        warned, notes = [], []
        monkeypatch.setattr(w, "_warn", lambda title, text: warned.append(text))
        monkeypatch.setattr(w, "notify", lambda text, kind="info": notes.append((text, kind)))
        monkeypatch.setattr(w.audio_engine, "open_deck_outputs",
                            lambda cfg: (_ for _ in ()).throw(ValueError("no such device")))
        w.settings.deck_out_enabled, w.settings.deck_out_device = True, "VoiceMeeter"
        w._apply_deck_outputs()                                     # start-up / audio re-setup
        assert not warned and len(notes) == 1 and notes[0][1] == "warn" and "no such device" in notes[0][0]
        w._apply_deck_outputs(dialog=True)                          # the user switched it on
        assert len(warned) == 1
    finally:
        w.close()
        w.controller_manager.stop()
        w.usb_watcher.stop()
        w.audio_engine.close()
        w.library.close_all()


# ---- clock drift between the engine and the device ------------------------------------------------

def _simulate(ppm, seconds, write_frames=512, read_frames=480):
    """The engine writes `write_frames` every tick on one clock; the device reads `read_frames` on a clock
    `ppm` parts per million fast. Two channels carry the same sine, a third a different one."""
    from moum_deck.audio.drift_ring import DriftRing

    ring = DriftRing(3, SR, target_frames=1024)
    t_write, t_read = 0.0, 0.0
    dt_write = write_frames / SR
    dt_read = read_frames / (SR * (1 + ppm * 1e-6))
    pos = 0
    outs = []
    while t_read < seconds:
        if t_write <= t_read:
            n = np.arange(pos, pos + write_frames)
            a = np.sin(2 * np.pi * 440 * n / SR).astype(np.float32)
            ring.write(np.column_stack([a, a, 0.5 * a]))
            pos += write_frames
            t_write += dt_write
        else:
            outs.append(ring.read(read_frames))
            t_read += dt_read
    return ring, np.concatenate(outs)


@pytest.mark.parametrize("ppm", [50, -50, 300])
def test_a_clock_difference_costs_no_drop_and_no_gap_over_ten_minutes(ppm):
    ring, out = _simulate(ppm, 600.0)
    assert ring.underruns <= 1 and ring.overruns == 0, (ring.underruns, ring.overruns)   # (one while the cushion forms)
    body = out[SR:]                                                  # after the first second
    # a continuous 440 Hz sine: no step bigger than the sine itself can make (no gap, no jump)
    steps = np.abs(np.diff(body[:, 0]))
    assert steps.max() < 0.07, steps.max()
    assert abs(ring.adjust_ppm) < 3000


def test_the_channels_of_the_ring_stay_aligned_while_the_speed_is_bent():
    ring, out = _simulate(50, 120.0)
    body = out[SR:]
    assert np.array_equal(body[:, 0], body[:, 1])                    # same ratio, same samples
    assert np.allclose(body[:, 2], 0.5 * body[:, 0], atol=1e-6)


def test_the_deck_output_stream_uses_the_drift_ring_and_keeps_the_decks_in_time(monkeypatch):
    made = _patch(monkeypatch, 4)
    engine = _engine(2)
    for d in engine.mixer.decks.values():
        d.play_pause_toggle()
    engine.open_deck_outputs(DeckOutputConfig("Dev", dry=True))
    out = _run(engine, made)
    assert np.allclose(out[:, 0], out[:, 2], atol=1e-6)              # both decks play the same track: identical
    assert engine.deck_out_ring is not None and engine.deck_out_ring.channels == 4


@pytest.mark.parametrize("engine_block", [128, 512, 1024, 2048])
def test_the_cushion_follows_the_engine_block_and_no_block_is_lost_over_ten_minutes(engine_block):
    """8 channels, 512-frame device blocks, a clock 50 ppm off, the engine writing 128..2048 frames per tick."""
    from moum_deck.audio.drift_ring import DriftRing

    cushion = 2 * max(engine_block, 512) + 512        # what open_deck_outputs builds
    ring = DriftRing(8, SR, target_frames=cushion)
    t_write = t_read = 0.0
    dt_write = engine_block / SR
    dt_read = 512 / (SR * (1 + 50e-6))
    pos = 0
    last = None
    big_steps = 0
    while t_read < 600.0:
        if t_write <= t_read:
            n = np.arange(pos, pos + engine_block)
            a = np.sin(2 * np.pi * 440 * n / SR).astype(np.float32)
            ring.write(np.tile(a[:, None], (1, 8)))
            pos += engine_block
            t_write += dt_write
        else:
            block = ring.read(512)
            if t_read > 2.0:
                steps = np.abs(np.diff(np.concatenate([[last], block[:, 0]]) if last is not None else block[:, 0]))
                big_steps += int((steps > 0.07).sum())
            last = block[-1, 0]
            t_read += dt_read
    assert ring.underruns <= 1 and ring.overruns == 0, (ring.underruns, ring.overruns)
    assert big_steps == 0 and abs(ring.adjust_ppm) < 1000      # no gap, and the pitch was hardly bent


def test_the_engine_block_sizes_the_cushion_and_a_new_master_buffer_reopens(monkeypatch):
    made = _patch(monkeypatch, 8)
    engine = _engine(4)
    engine.open_deck_outputs(DeckOutputConfig("Dev", buffer_frames=512, engine_frames=2048))
    assert engine.deck_out_ring.target == 2 * 2048 + 512
    assert engine.deck_out_key == (("1", "2", "3", "4"), 2048)
    engine.master_block_frames = 256
    engine.open_deck_outputs(DeckOutputConfig("Dev", buffer_frames=512))      # 0 = the engine's own block
    assert engine.deck_out_ring.target == 2 * 512 + 512 and engine.deck_out_key[1] == 256


def test_the_window_reopens_when_the_master_buffer_changes(qtbot, monkeypatch):
    from moum_deck.ui.main_window import MainWindow

    w = MainWindow()
    try:
        opened = []
        monkeypatch.setattr(w.audio_engine, "open_deck_outputs", lambda cfg: opened.append(cfg.engine_frames))
        w.settings.deck_out_enabled, w.settings.deck_out_device = True, "Dev"
        w.audio_engine.master_block_frames = 512
        w._apply_deck_outputs(only_if_changed=True)
        assert opened == [512]
        w.audio_engine._deck_out = (None, tuple(w._local_deck_ids()), 512)
        w._apply_deck_outputs(only_if_changed=True)
        assert opened == [512]                                       # same decks, same block: left alone
        w.audio_engine.master_block_frames = 2048                    # the auto buffer grew
        w._apply_deck_outputs(only_if_changed=True)
        assert opened == [512, 2048]
    finally:
        w.close()
        w.controller_manager.stop()
        w.usb_watcher.stop()
        w.audio_engine.close()
        w.library.close_all()


def test_configure_outputs_records_the_master_block(monkeypatch):
    from test_audit_fixes import _patch_devices

    _patch_devices(monkeypatch, 4)
    engine = _engine(2)
    engine.configure_outputs([eng.OutputDeviceConfig("c1", "Speakers (Traktor Kontrol S2 MK3)", True,
                                                     buffer_frames=1024)])
    assert engine.master_block_frames == 1024
    engine.close()
