"""Regression tests for the audit findings (audio engine / deck sync / settings / main window)."""
import json
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from moum_deck.audio import engine as eng
from moum_deck.audio.analysis import BeatGrid
from moum_deck.audio.decode import LoadedTrack
from moum_deck.audio.engine import Mixer, RingBuffer

SR = 44100


def _track(seconds=30.0) -> LoadedTrack:
    n = int(SR * seconds)
    sig = (0.2 * np.sin(2 * np.pi * 220 * np.arange(n) / SR)).astype("float32")
    return LoadedTrack(samples=np.column_stack([sig, sig]), samplerate=SR, duration_sec=seconds, path="x")


def _load(mixer, deck_id, bpm):
    mixer.decks[deck_id].load(_track(), beat_grid=BeatGrid(bpm=bpm, first_beat_sec=0.0, beat_period_sec=60.0 / bpm))
    return mixer.decks[deck_id]


# ---- 1: same device, 4 channels: the cue must not reach the master pair ----------------------

class _Stream:
    def __init__(self, **kw):
        self.kw = kw
        self.started = False
        self.closed = False

    def start(self):
        self.started = True

    def stop(self):
        pass

    def close(self):
        self.closed = True


def _patch_devices(monkeypatch, channels):
    devices = [{"name": "Speakers (Traktor Kontrol S2 MK3)", "hostapi": 0, "max_output_channels": channels}]
    monkeypatch.setattr(eng.sd, "query_devices", lambda i=None: devices if i is None else devices[0])
    monkeypatch.setattr(eng.sd, "query_hostapis", lambda: [{"name": "MME"}])
    monkeypatch.setattr(eng, "resolve_device", lambda name, api="": 0)
    created = []

    def make(**kw):
        s = _Stream(**kw)
        created.append(s)
        return s
    monkeypatch.setattr(eng.sd, "OutputStream", make)
    return created


def test_four_channel_device_as_master_and_monitor_keeps_cue_off_the_main_pair(monkeypatch):
    created = _patch_devices(monkeypatch, 4)
    engine = eng.AudioEngine(["1", "2"])
    name = "Speakers (Traktor Kontrol S2 MK3)"
    cfg = eng.OutputDeviceConfig(controller_id="c", device_name_or_index=name, is_master_output=True,
                                 channel_count=4, monitor_device_name_or_index=name,
                                 monitor_channels=(2, 3))
    engine.configure_outputs([cfg])
    assert len(created) == 1                                  # no second stream
    assert engine._cue_into_main == {}                        # cue is NOT mixed into 1/2
    assert engine._cue_routes["c"] == (2, 3)
    # the cue: deck 1 pre-listened, master fader down, so main stays silent while the cue sounds
    deck = _load(engine.mixer, "1", 120)
    deck.play()
    engine.mixer.channels["1"].volume = 0.0
    engine.mixer.channels["1"].cue_controllers.add("c")
    engine.mixer.cue_buses["c"].mix = 0.0
    # volume 0 channel is still PFL-able? use the raw callback
    out = np.zeros((512, 4), dtype=np.float32)
    created[0].kw["callback"](out, 512, None, None)
    assert np.max(np.abs(out[:, 0:2])) == 0.0
    assert np.max(np.abs(out[:, 2:4])) > 0.0


def test_two_channel_device_as_master_and_monitor_still_mixes_cue_into_main(monkeypatch):
    _patch_devices(monkeypatch, 2)
    engine = eng.AudioEngine(["1", "2"])
    name = "Speakers (Traktor Kontrol S2 MK3)"
    cfg = eng.OutputDeviceConfig(controller_id="c", device_name_or_index=name, is_master_output=True,
                                 channel_count=2, monitor_device_name_or_index=name)
    engine.configure_outputs([cfg])
    assert engine._cue_into_main == {"c": True}


# ---- 3: grid BPM edits on a synced follower re-sync it -----------------------------------------

def test_grid_scale_on_a_synced_follower_resyncs_tempo_and_octave():
    m = Mixer(["1", "2"])
    a, b = _load(m, "1", 120), _load(m, "2", 120)
    a.play()
    b.play()
    assert m.sync_deck("2")
    m.tick(512)
    assert b.sync_octave == 1.0
    b.scale_bpm(2.0)                       # the analyser had the wrong octave: grid now 240
    assert b._sync_master_bpm == 0.0
    m.tick(512)
    assert b.sync_octave == 2.0            # re-chosen against the new grid
    assert abs(b.effective_bpm - a.effective_bpm * b.sync_octave) < 0.05


def test_grid_small_bpm_change_keeps_follower_at_master_tempo():
    m = Mixer(["1", "2"])
    a, b = _load(m, "1", 120), _load(m, "2", 120)
    a.play()
    b.play()
    m.sync_deck("2")
    m.tick(512)
    b.adjust_bpm(1.0)
    m.tick(512)
    assert abs(b.effective_bpm - a.effective_bpm) < 0.05
    b.undo_grid()
    m.tick(512)
    assert abs(b.effective_bpm - a.effective_bpm) < 0.05


# ---- 5: a stale sync bend after unsync is dropped ------------------------------------------------

def test_stale_sync_bend_is_reset_on_an_unsynced_deck():
    m = Mixer(["1", "2"])
    a, b = _load(m, "1", 120), _load(m, "2", 120)
    a.play()
    b.play()
    m.sync_deck("2")
    b.unsync()
    b.set_sync_bend(1.02)                  # the lock thread wrote it just after unsync
    m.tick(512)
    assert b._sync_bend == 1.0
    a.unsync()
    a.set_sync_bend(0.98)                  # same with no synced deck left at all
    m.tick(512)
    assert a._sync_bend == 1.0


# ---- 10: BPM +/- uses the grid range ---------------------------------------------------------------

def test_adjust_bpm_clamps_to_grid_range_not_250():
    m = Mixer(["1"])
    d = _load(m, "1", 280)
    d.adjust_bpm(1.0)
    assert d.beat_grid.bpm == 281.0
    d.adjust_bpm(1000.0)
    assert d.beat_grid.bpm == d.GRID_BPM_RANGE[1]


# ---- 15: monitor ring pre-roll ----------------------------------------------------------------------

def test_ring_with_target_plays_silence_until_pre_roll_then_resumes_after_underrun():
    ring = RingBuffer(capacity_frames=4096, target_frames=640)
    ones = np.ones((512, 2), dtype=np.float32)
    ring.write(ones)
    assert not np.any(ring.read(512))              # 512 < 640: still filling, nothing consumed
    assert ring.level_frames() == 512
    ring.write(ones)
    assert np.all(ring.read(512) == 1.0)           # target reached: plays
    assert np.all(ring.read(512) == 1.0)
    assert not np.any(ring.read(512))              # underrun (silence)...
    ring.write(ones)
    assert not np.any(ring.read(512))              # ...and the cushion is rebuilt first
    ring.write(ones)
    assert np.all(ring.read(512) == 1.0)
    ring.clear()
    ring.write(ones)
    assert not np.any(ring.read(512))              # after clear(): pre-roll again


def test_ring_without_target_has_no_pre_roll():
    ring = RingBuffer(capacity_frames=4096)
    ring.write(np.ones((8, 2), dtype=np.float32))
    assert np.all(ring.read(8) == 1.0)


# ---- 16: a stream whose start() raises is closed -----------------------------------------------------

def test_stream_is_closed_when_start_fails(monkeypatch):
    created = _patch_devices(monkeypatch, 2)

    def boom(self):
        raise RuntimeError("start failed")
    monkeypatch.setattr(_Stream, "start", boom)
    engine = eng.AudioEngine(["1"])
    cfg = eng.OutputDeviceConfig(controller_id="c", device_name_or_index="x", is_master_output=True, channel_count=2)
    with pytest.raises(RuntimeError):
        engine.configure_outputs([cfg])
    assert created and all(s.closed for s in created)


# ---- 17: MASTER badge / no tempo master ------------------------------------------------------------

def test_synced_deck_playing_alone_is_not_shown_as_master():
    m = Mixer(["1", "2"])
    a, b = _load(m, "1", 120), _load(m, "2", 124)
    a.play()
    assert m.sync_deck("1") is True        # alone on air: it leads, nobody follows
    assert m.snapshot("1").is_sync_master is False
    b.play()
    m.sync_deck("2")
    assert m.snapshot("1").is_sync_master is True


def test_sync_deck_with_all_grids_at_zero_bpm_does_not_raise():
    m = Mixer(["1", "2"])
    a, b = _load(m, "1", 120), _load(m, "2", 120)
    a.beat_grid = BeatGrid(bpm=0.0, first_beat_sec=0.0, beat_period_sec=0.0)
    b.beat_grid = BeatGrid(bpm=0.0, first_beat_sec=0.0, beat_period_sec=0.0)
    assert m.sync_master_id() is None
    assert m.sync_deck("1") is False


# ---- 12: AppSettings.save() survives a dict changing under it ----------------------------------------

def test_settings_save_retries_when_a_dict_changes_during_dump(monkeypatch, tmp_path):
    from moum_deck import config

    s = config.AppSettings()
    calls = {"n": 0}
    real = json.dumps

    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("dictionary changed size during iteration")
        return real(*a, **k)
    monkeypatch.setattr(config.json, "dumps", flaky)
    s.save()
    assert calls["n"] == 2
    assert config.settings_path().exists()


def test_settings_save_from_another_thread_while_dicts_mutate():
    from moum_deck import config

    s = config.AppSettings()
    stop = threading.Event()

    def mutate():
        i = 0
        while not stop.is_set():
            s.custom_hid_mappings[f"k{i % 50}"] = {"a": i}
            s.custom_hid_mappings.pop(f"k{(i + 25) % 50}", None)
            i += 1
    t = threading.Thread(target=mutate)
    t.start()
    try:
        for _ in range(30):
            s.save()
    finally:
        stop.set()
        t.join()


# ---- main window: 4 (auto buffer), 6 (recording), 8 (USB removal) -------------------------------------

@pytest.fixture
def window(qtbot, monkeypatch):
    from moum_deck.ui import main_window as mw

    w = mw.MainWindow()
    qtbot.addWidget(w)
    monkeypatch.setattr(mw.QMessageBox, "warning", lambda *a, **k: None)
    yield w
    if getattr(w, "_auto_timer", None) is not None:
        w._auto_timer.stop()
    w.audio_engine.close()


def test_auto_buffer_step_failure_reopens_the_previous_size_and_does_not_save_the_failed_one(window, monkeypatch):
    from moum_deck.audio import auto_buffer
    from moum_deck.config import ControllerConfig

    window.settings.controllers = [ControllerConfig(controller_id="c", kind="s2mk3", is_master_output=True,
                                                    audio_device_name="Dev", audio_hostapi_name="MME")]
    monkeypatch.setattr(auto_buffer, "device_start_size", lambda dev, rate: 256)
    opened = []

    def configure(cfgs):
        opened.append(cfgs[0].buffer_frames)
        if cfgs[0].buffer_frames == 512:
            raise RuntimeError("device refused 512")
    monkeypatch.setattr(window.audio_engine, "configure_outputs", configure)
    window._apply_output_settings()
    window._auto_policy._opened_at -= 100
    window.audio_engine.dropout_count += 3
    window._auto_buffer_tick()
    assert opened == [256, 512, 256]                   # failed step, then back at the old size
    assert window.settings.auto_buffer_frames == {}     # the failed size was not remembered
    assert window._auto_policy.current == 256


def test_recording_to_an_unwritable_folder_asks_instead_of_raising(window, monkeypatch):
    from moum_deck.ui import main_window as mw

    calls = []

    def start(path):
        calls.append(path)
        raise RuntimeError("Error opening file: System error.")    # what sf.SoundFile raises
    monkeypatch.setattr(window.audio_engine, "start_recording", start)
    monkeypatch.setattr(mw.QFileDialog, "getSaveFileName", lambda *a, **k: ("other.wav", ""))
    window._toggle_recording()                          # must not raise, even on the second failure
    assert len(calls) == 2
    assert not window.audio_engine.recorder.is_recording


def test_usb_removal_detaches_decks_and_a_closed_store_does_not_raise(window):
    from moum_deck.library.manager import ResolvedTrack

    class ClosedStore:
        def __getattr__(self, name):
            raise RuntimeError("Cannot operate on a closed database.")

    deck = window.audio_engine.mixer.decks["1"]
    track = SimpleNamespace(id=1, bpm=120.0)
    deck._resolved_track = ResolvedTrack(store_key="E:\\", store=ClosedStore(), store_root=None, track=track)
    deck.hot_cues[1] = SimpleNamespace(position_sec=1.0, color="#fff", name="")
    window._persist_deck_cues_and_loop("1")             # closed database: logged, not raised
    window._detach_decks_of_store("E:\\")
    assert deck._resolved_track is None
    window._persist_deck_cues_and_loop("1")             # nothing to persist any more
    # a deck from another store is left alone
    deck._resolved_track = ResolvedTrack(store_key="local", store=ClosedStore(), store_root=None, track=track)
    window._detach_decks_of_store("E:\\")
    assert deck._resolved_track is not None


def test_usb_replug_reattaches_the_detached_deck(window):
    from moum_deck.library.manager import ResolvedTrack

    deck = window.audio_engine.mixer.decks["1"]
    deck.track = _track(1.0)
    old = ResolvedTrack(store_key="E:\\", store=SimpleNamespace(set_cue_points=lambda *a: None), store_root=None, track=SimpleNamespace(id=1, rel_path="a.wav"))
    new = ResolvedTrack(store_key="E:\\", store=SimpleNamespace(set_cue_points=lambda *a: None), store_root=None, track=SimpleNamespace(id=7, rel_path="a.wav"))
    deck._resolved_track = old
    window._detach_decks_of_store("E:\\")
    assert deck._resolved_track is None
    window.library.rebind = lambda r: new if r is old else None
    window._reattach_decks_of_store("E:\\")
    assert deck._resolved_track is new
