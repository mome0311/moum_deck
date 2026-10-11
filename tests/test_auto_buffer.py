"""Auto audio-buffer mode: settings default/migration, start size choice, the dropout ->
step-up policy (no real audio device involved) and the Preferences UI."""
import json

from moum_deck.audio import auto_buffer as ab
from moum_deck.audio.engine import status_has_dropout
from moum_deck.config import AppSettings, ControllerConfig
from moum_deck.library.paths import settings_path


class FakeClock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


# ---- config -------------------------------------------------------------------------
def test_new_settings_default_to_auto():
    assert AppSettings().buffer_auto is True
    assert AppSettings.load().buffer_auto is True       # no file yet


def test_old_settings_with_fixed_128_migrate_to_auto():
    settings_path().write_text(json.dumps({
        "controllers": [{"controller_id": "c", "kind": "s2mk3", "buffer_frames": 128}],
    }), encoding="utf-8")
    loaded = AppSettings.load()
    assert loaded.buffer_auto is True
    assert loaded.controllers[0].buffer_frames == 128   # kept as the fixed fallback


def test_explicit_fixed_choice_after_migration_is_respected():
    s = AppSettings.load()
    s.controllers.append(ControllerConfig(controller_id="c", kind="s2mk3", buffer_frames=128))
    s.buffer_auto = False
    s.auto_buffer_frames = {"dev|MME": 512}
    s.save()
    again = AppSettings.load()
    assert again.buffer_auto is False and again.controllers[0].buffer_frames == 128
    assert again.auto_buffer_frames == {"dev|MME": 512}
    assert "active_buffer_frames" not in json.loads(settings_path().read_text(encoding="utf-8"))


# ---- starting size ------------------------------------------------------------------
def test_start_size_per_host_api():
    assert ab.choose_start_size("ASIO") == 128
    assert ab.choose_start_size("Windows WASAPI", 0.01, 0.1) == 256
    assert ab.choose_start_size("Windows DirectSound", 0.02, 0.2) == 256
    assert ab.choose_start_size("MME", 0.09, 0.19) == 512
    assert ab.choose_start_size("Something new") == 256


def test_start_size_grows_with_reported_latency_but_is_capped():
    assert ab.choose_start_size("Windows WASAPI", 0.2, 0.4, 44100) == 1024
    assert ab.choose_start_size("ASIO", 1.0, 2.0, 48000) == 1024


def test_device_start_size_reads_device_info(monkeypatch):
    monkeypatch.setattr(ab.sd, "query_devices", lambda dev=None, kind=None: {
        "hostapi": 1, "default_low_output_latency": 0.09, "default_high_output_latency": 0.19})
    monkeypatch.setattr(ab.sd, "query_hostapis", lambda: [{"name": "x"}, {"name": "MME"}])
    assert ab.device_start_size(3, 44100) == 512


def test_device_start_size_without_backend_falls_back(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("no backend")
    monkeypatch.setattr(ab.sd, "query_devices", boom)
    assert ab.device_start_size(0, 44100) == ab.DEFAULT_START


# ---- policy -------------------------------------------------------------------------
def test_status_dropout_detection():
    class S:
        output_underflow = True
    class Clean:
        output_underflow = False
        primary_output_underflow = False
    assert status_has_dropout(S()) and not status_has_dropout(Clean()) and not status_has_dropout(None)


def _policy(start=256):
    clock = FakeClock()
    p = ab.AutoBufferPolicy(start, clock=clock)
    clock.t += 10      # past the start-up grace
    return p, clock


def test_two_dropouts_within_window_step_up():
    p, clock = _policy(256)
    p.record(1)
    assert p.decide() is None
    clock.t += 2
    p.record(1)
    assert p.decide() == 512 and p.current == 512


def test_sparse_dropouts_do_not_step():
    p, clock = _policy()
    for _ in range(5):
        p.record(1)
        clock.t += 11       # each one ages out of the 10 s window
        assert p.decide() is None
    assert p.current == 256


def test_startup_grace_ignores_dropouts():
    clock = FakeClock()
    p = ab.AutoBufferPolicy(256, clock=clock)
    p.record(5)
    clock.t += 1
    assert p.decide() is None


def test_no_cascade_and_never_steps_down():
    p, clock = _policy(256)
    sizes = []
    p.record(3)
    sizes.append(p.decide())          # 512
    p.record(10)                      # inside the grace after the reopen: ignored
    sizes.append(p.decide())
    clock.t += 60                     # a long clean period: no step down
    sizes.append(p.decide())
    assert sizes == [512, None, None] and p.current == 512


def test_steps_stop_at_the_top():
    p, clock = _policy(1024)
    p.record(2)
    assert p.decide() == 2048
    clock.t += 10
    p.record(50)
    assert p.decide() is None and p.current == 2048
    assert ab.next_size(2048) is None and ab.next_size(192) == 256


# ---- UI -----------------------------------------------------------------------------
def test_settings_page_shows_auto_by_default(qtbot):
    from moum_deck.ui.settings_dialog import SettingsPage
    s = AppSettings()
    s.active_buffer_frames = 256
    page = SettingsPage(s, None)
    qtbot.addWidget(page)
    assert page.buffer_segment.current() == "auto"
    assert list(page.buffer_segment.buttons)[0] == "auto"
    page.apply_to_settings()
    assert s.buffer_auto is True


def test_settings_page_fixed_choice_is_saved_as_explicit(qtbot):
    from moum_deck.ui.settings_dialog import SettingsPage
    s = AppSettings()
    s.controllers.append(ControllerConfig(controller_id="c", kind="s2mk3"))
    page = SettingsPage(s, None)
    qtbot.addWidget(page)
    page.buffer_segment.buttons["128"].click()
    page.apply_to_settings()
    assert s.buffer_auto is False and s.controllers[0].buffer_frames == 128


def test_main_window_auto_step_reopens_without_dialog(qtbot, monkeypatch):
    from moum_deck.ui import main_window as mw
    window = mw.MainWindow()
    qtbot.addWidget(window)
    window.settings.controllers = [ControllerConfig(controller_id="c", kind="s2mk3", is_master_output=True,
                                                    audio_device_name="Dev", audio_hostapi_name="MME")]
    opened = []
    monkeypatch.setattr(window.audio_engine, "configure_outputs",
                        lambda cfgs: opened.append(cfgs[0].buffer_frames))
    monkeypatch.setattr(mw.QMessageBox, "warning", lambda *a, **k: (_ for _ in ()).throw(AssertionError("dialog")))
    from moum_deck.audio import auto_buffer
    monkeypatch.setattr(auto_buffer, "device_start_size", lambda dev, rate: 256)
    window._apply_output_settings()
    assert opened == [256] and window.settings.active_buffer_frames == 256
    window._auto_policy._opened_at -= 100          # past the grace period
    window.audio_engine.dropout_count += 3
    window._auto_buffer_tick()
    assert opened == [256, 512]
    assert window.settings.auto_buffer_frames == {"Dev|MME": 512}
    assert "512" in window.statusBar().currentMessage()
    assert "Auto · 512" in window.header.buffer_value.text()
    window._auto_timer.stop()
    window.audio_engine.close()
