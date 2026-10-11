"""Chaos test (short, fixed seeds): random interleavings of deck / mixer / controller /
recording / UI actions against the real engine, with invariants checked after every block.
The long soak (an hour of simulated audio) uses the same harness - see tests/chaos_harness.py
and tests/chaos_ui_harness.py. A failure message lists the last actions, and the seed
reproduces it: `EngineChaos(seed, tracks, dir).run(seconds)`."""
import pytest

import chaos_harness as h
import chaos_ui_harness as hu

ENGINE_SEEDS = (1, 2, 3)


@pytest.fixture(scope="module")
def tracks(tmp_path_factory):
    folder = tmp_path_factory.mktemp("chaos_wav")
    return h.load_tracks(h.write_test_wavs(folder))


def _report(rig):
    return "\n\n".join(rig.violations)


@pytest.mark.parametrize("seed", ENGINE_SEEDS)
def test_engine_chaos_keeps_every_invariant(seed, tracks, tmp_path):
    with h.Capture() as cap:
        rig = h.EngineChaos(seed, tracks, tmp_path / "rec", block=512 if seed % 2 else 256)
        rig.run(6.0)
        rig.finish()
    assert not rig.violations, _report(rig)
    assert not cap.errors, cap.errors[:3]
    assert rig.engine.callback_errors == 0
    assert rig.stats["playing"] > 0 and rig.stats["playing_synced"] > 0      # the run really exercised something


def test_engine_chaos_with_out_of_range_values(tracks, tmp_path):
    """Knob values far outside their range (a miscalibrated controller) must not break the output."""
    with h.Capture() as cap:
        rig = h.EngineChaos(11, tracks, tmp_path / "rec", hostile=True)
        rig.run(5.0)
        rig.finish()
    assert not rig.violations, _report(rig)
    assert not cap.errors


def test_engine_chaos_with_the_audio_callback_on_its_own_thread(tracks, tmp_path):
    """The real threading: the callback runs concurrently with the UI / controller threads."""
    with h.Capture() as cap:
        rig = h.EngineChaos(5, tracks, tmp_path / "rec")
        rig.run_threaded(2.0)
        rig.finish()
    assert not rig.violations, _report(rig)
    assert not cap.errors, cap.errors[:3]
    assert rig.engine.callback_errors == 0


def test_ui_chaos_keeps_every_invariant(qapp, tmp_path):
    from moum_deck.library.paths import app_data_dir
    from moum_deck.library.scanner import scan_folder
    from moum_deck.ui.main_window import MainWindow

    undo = hu.install_ui_guards()
    try:
        with h.Capture() as cap:
            h.write_test_wavs(tmp_path / "music")
            w = MainWindow()
            try:
                w.settings.recording_dir = str(tmp_path / "rec")
                store, _ = w.library.stores["local"]
                scan_folder(store, tmp_path / "music", store_root=None)
                w._refresh_library_view()
                w.show()
                rig = hu.UiChaos(w, 7, tmp_path / "rec")
                rig.run(8.0, tick_every=(1, 4))
                rig.settle(2.0)             # loads still in flight land now ...
                rig.tick()                  # ... and the audio thread picks them up before the state is judged
                rig.check_state()
                if rig.engine.recorder.is_recording:
                    w._toggle_recording()
            finally:
                w.close()
                w.controller_manager.stop()
                w.usb_watcher.stop()
                w.audio_engine.close()
                w.library.close_all()
    finally:
        undo()
    assert not rig.violations, _report(rig)
    assert not cap.errors, cap.errors[:3]
    assert rig.engine.callback_errors == 0
    problems = hu.verify_persistence(app_data_dir(), tmp_path / "rec")
    assert not problems, problems
