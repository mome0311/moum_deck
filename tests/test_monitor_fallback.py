"""A monitor device the saved host API can't open (WDM-KS: -9996 / -9999) falls back to
the same physical device under another host API instead of leaving the cue silent."""
import sounddevice as sd

from moum_deck.audio import engine as eng

_HOSTAPIS = [{"name": "MME"}, {"name": "Windows DirectSound"}, {"name": "Windows WASAPI"}, {"name": "Windows WDM-KS"}]
_DEVICES = [
    {"name": "Main 1/2 (Minifuse 2)", "hostapi": 0, "max_output_channels": 2},
    {"name": "スピーカー (Traktor Kontrol S2 MK3)", "hostapi": 0, "max_output_channels": 4},
    {"name": "スピーカー (Traktor Kontrol S2 MK3)", "hostapi": 1, "max_output_channels": 4},
    {"name": "スピーカー (Traktor Kontrol S2 MK3)", "hostapi": 2, "max_output_channels": 4},
    {"name": "Speakers (Traktor Kontrol S2 MK3)", "hostapi": 3, "max_output_channels": 4},
]


class _Stream:
    opened = []

    def __init__(self, device=None, **kw):
        if device == 4:                                   # the WDM-KS endpoint
            raise sd.PortAudioError("Error opening OutputStream: Invalid device [PaErrorCode -9996]")
        _Stream.opened.append(device)

    def start(self):
        pass

    def stop(self):
        pass

    def close(self):
        pass


def _patch(monkeypatch):
    def query_devices(i=None):
        return _DEVICES if i is None else _DEVICES[i]
    monkeypatch.setattr(eng.sd, "query_devices", query_devices)
    monkeypatch.setattr(eng.sd, "query_hostapis", lambda: _HOSTAPIS)
    monkeypatch.setattr(eng.sd, "OutputStream", _Stream)
    _Stream.opened = []


def test_fallback_devices_prefers_wasapi_and_matches_localised_names(monkeypatch):
    _patch(monkeypatch)
    assert eng.fallback_devices("Speakers (Traktor Kontrol S2 MK3)", "Windows WDM-KS") == [3, 2, 1]


def test_monitor_opens_through_another_host_api_when_wdm_ks_fails(monkeypatch):
    _patch(monkeypatch)
    engine = eng.AudioEngine(["1", "2"])
    cfg = eng.OutputDeviceConfig(controller_id="hid:s2mk3", device_name_or_index=0, is_master_output=True,
                                 channel_count=2)
    cfg.monitor_device_name_or_index = "Speakers (Traktor Kontrol S2 MK3)"
    cfg.monitor_hostapi_name = "Windows WDM-KS"
    engine.configure_outputs([cfg])
    assert engine.monitor_errors == {}
    assert "Windows WASAPI" in engine.monitor_notes["hid:s2mk3"]
    assert 3 in _Stream.opened and "hid:s2mk3:monitor" in engine._streams


def test_settings_combo_keeps_a_saved_device_that_is_not_listed(qtbot):
    from moum_deck.ui.settings_dialog import _device_combo
    combo = _device_combo([("Main 1/2 (Minifuse 2)", "MME")], "(output device not selected)",
                          "Gone Device", "Windows WASAPI")
    assert combo.currentData() == ("Gone Device", "Windows WASAPI")    # Done must not blank it


def test_master_without_output_device_plays_through_the_default(qtbot, monkeypatch, tmp_path):
    from moum_deck.config import ControllerConfig
    from moum_deck.ui.main_window import MainWindow
    window = MainWindow()
    qtbot.addWidget(window)
    seen = []
    monkeypatch.setattr(window.audio_engine, "configure_outputs", lambda cfgs: seen.extend(cfgs))
    window.audio_engine.monitor_errors = {}
    window.settings.controllers = [ControllerConfig(controller_id="hid:s2mk3", kind="hid", is_master_output=True)]
    window._apply_output_settings()
    assert len(seen) == 1 and seen[0].device_name_or_index is None and seen[0].is_master_output


def test_resolve_device_none_is_the_default_output_index(monkeypatch):
    monkeypatch.setattr(eng.sd.default, "device", [1, 9])
    assert eng.resolve_device(None, "") == 9


def test_same_output_detects_one_endpoint_across_host_apis():
    assert eng.same_output("Main 1/2 (Minifuse 2)", "Main 1/2 (Minifuse 2)")
    assert eng.same_output("Main 1/2 (Minifuse 2)", "Main 1/2 (Minifuse 2 USB Audio Device)")   # WASAPI vs MME-truncated
    assert not eng.same_output("Main 1/2 (Minifuse 2)", "Speakers (Traktor Kontrol S2 MK3)")
    assert not eng.same_output("Main 1/2 (Minifuse 2)", None)


def test_monitor_on_the_master_output_mixes_the_cue_in_without_a_second_stream(monkeypatch):
    """Cue and master on the same 2-ch output (DJing while on a call): the cue is mixed into
    the master in the same callback - a second stream was late by the hand-over buffer."""
    _patch(monkeypatch)
    engine = eng.AudioEngine(["1", "2"])
    cfg = eng.OutputDeviceConfig(controller_id="hid:s2mk3", device_name_or_index="Main 1/2 (Minifuse 2)",
                                 is_master_output=True, channel_count=2)
    cfg.monitor_device_name_or_index = "Main 1/2 (Minifuse 2)"
    cfg.monitor_hostapi_name = "MME"
    monkeypatch.setattr(eng, "resolve_device", lambda name, api="": 0)
    engine.configure_outputs([cfg])
    assert "hid:s2mk3:monitor" not in engine._streams
    assert engine.monitor_errors == {} and "mixed into the master" in engine.monitor_notes["hid:s2mk3"]
    assert engine._cue_into_main == {"hid:s2mk3": True}


def test_cue_mixed_into_main_adds_only_the_cued_decks():
    import numpy as np

    class Bus:
        mix, volume = 0.5, 1.0
    master = np.full((4, 2), 0.2, np.float32)
    cued = np.full((4, 2), 0.3, np.float32)
    bus_out = cued * (1 - Bus.mix) * Bus.volume + master * Bus.mix * Bus.volume
    out = eng.mix_cue_into_main(master, bus_out, Bus)
    assert np.allclose(out, 0.2 + 0.15)                          # master once + the cued part
    Bus.mix = 1.0                                                 # CUE/MST fully to master
    out = eng.mix_cue_into_main(master, master * 1.0, Bus)
    assert np.allclose(out, master)                               # just the master, not doubled
    loud = eng.mix_cue_into_main(np.full((4, 2), 0.9, np.float32), np.full((4, 2), 0.9, np.float32), None)
    assert np.max(np.abs(loud)) <= 1.0                            # soft-limited


def test_cue_mixed_into_main_keeps_the_master_out_while_the_speakers_are_muted():
    import numpy as np

    class Bus:
        mix, volume = 0.5, 1.0
    master = np.full((4, 2), 0.2, np.float32)
    cued = np.full((4, 2), 0.3, np.float32)
    bus_out = cued * (1 - Bus.mix) * Bus.volume + master * Bus.mix * Bus.volume
    out = eng.mix_cue_into_main(master, bus_out, Bus, mute_master=True)
    assert np.allclose(out, 0.15)                                 # only the pre-listen, no master
    Bus.mix = 1.0
    out = eng.mix_cue_into_main(master, master * 1.0, Bus, mute_master=True)
    assert np.allclose(out, 0.0)                                  # CUE/MST fully to master: silent


def test_primary_output_stays_quiet_while_sending_even_with_cue_mixed_into_main():
    import numpy as np
    engine = eng.AudioEngine(["1", "2"])
    try:
        master = np.full((64, 2), 0.5, np.float32)
        engine.mixer.tick = lambda frames: (master[:frames], {"c1": np.zeros((frames, 2), np.float32)})

        class Partner:
            mute_main = True

            def push(self, block):
                pass
        engine.partner_audio = Partner()
        engine._cue_into_main["c1"] = True
        cfg = eng.OutputDeviceConfig(controller_id="c1", device_name_or_index=0, is_master_output=True,
                                     channel_count=2)
        callback = engine._make_primary_callback(cfg, 2)
        out = np.ones((64, 2), np.float32)
        callback(out, 64, None, None)
        assert engine.callback_errors == 0                         # (an exception would also give silence)
        assert not out.any()                                      # the master is not heard here
    finally:
        engine.close()


def test_monitor_hand_over_buffer_is_about_one_block():
    assert eng.ring_target_frames(2048) == 2560 and eng.ring_target_frames(256) == 320


def test_soft_clip_bends_smoothly_and_the_same_way_in_every_block():
    import numpy as np
    x = np.linspace(-3.0, 3.0, 6001, dtype=np.float32)
    y = eng.soft_clip(x.copy())
    assert np.all(np.abs(y) <= 1.0)                                      # never past full scale
    assert np.all(np.abs(y[np.abs(x) < 1.2]) < 1.0)                     # and only meets it far past it
    quiet = np.abs(x) <= eng.SOFT_CLIP_KNEE
    assert np.array_equal(y[quiet], x[quiet])                            # unchanged below the knee
    assert np.all(np.diff(y) >= 0)                                       # monotonic: no folding
    assert np.max(np.abs(np.diff(y))) <= np.max(np.abs(np.diff(x))) * 1.0001   # no jump at the knee
    # the old rule: a block whose peak passed 1.0 was squashed as a whole, so a 0.8 sample came
    # out about 2 dB lower in that block than in the next one. Now a sample's level does not
    # depend on what else is in its block.
    a = np.array([[0.8, 0.8], [1.05, 1.05]], np.float32)
    b = np.array([[0.8, 0.8], [0.95, 0.95]], np.float32)
    assert eng.soft_clip(a)[0, 0] == eng.soft_clip(b)[0, 0] == np.float32(0.8)


def test_cue_into_main_keeps_quiet_material_level_across_a_loud_block():
    import numpy as np
    master = np.full((8, 2), 0.5, np.float32)
    quiet_cue = np.full((8, 2), 0.3, np.float32)
    loud_cue = quiet_cue.copy()
    loud_cue[4] = 0.7                                   # one sample takes the sum over 1.0
    q = eng.mix_cue_into_main(master, quiet_cue, None)
    l = eng.mix_cue_into_main(master, loud_cue, None)
    assert np.allclose(q[:4], 0.8) and np.allclose(l[:4], 0.8)          # the rest of the block is untouched
    assert 0.9 < l[4, 0] < 1.0


def test_a_limited_master_is_not_softened_again_when_the_cue_adds_nothing():
    import numpy as np
    from moum_deck.audio.dsp import LIMITER_CEILING
    t = np.linspace(0, 1, 512, dtype=np.float32)
    master = np.stack([np.sin(40 * t), -np.sin(40 * t)], axis=1).astype(np.float32) * np.float32(0.975)
    silent_cue = np.zeros_like(master)
    out = eng.mix_cue_into_main(master, silent_cue, None)
    assert np.array_equal(out, master)                                   # peaks at 0.975 pass untouched
    lifted = eng.mix_cue_into_main(master, master * np.float32(0.05), None)
    assert np.all(np.abs(lifted) <= 1.0)
    big = np.abs(master) >= LIMITER_CEILING * 0.99
    assert np.all(np.abs(lifted)[big] >= np.abs(master)[big])           # the cue still adds, gently
    assert np.max(np.abs(np.diff(lifted[:, 0]))) < 0.2                    # no jump anywhere
