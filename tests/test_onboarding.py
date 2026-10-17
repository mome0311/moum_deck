"""First-run setup guide (ui/onboarding.py): steps, live device list, audio choices,
startup / Help-menu wiring, onboarding_done persistence. Offscreen, no hardware."""
import json

import pytest

from moum_deck.config import AppSettings
from moum_deck.library import paths
from moum_deck.ui import onboarding
from moum_deck.ui.onboarding import OnboardingPage, suggest_output, usable_devices
from moum_deck.ui.widgets import Pill


class FakeManager:
    def __init__(self, devices=None, connected=None):
        self.devices = devices or []     # (cid, kind, label, enabled, in_use)
        self.connected = connected or []
        self.open_errors = {}
        self.calls = []
        self.refreshes = 0

    def detected_devices(self):
        return list(self.devices)

    def connected_controllers(self):
        return list(self.connected)

    def slot_for_controller(self, cid):
        return "slot1"

    def refresh_now(self):
        self.refreshes += 1

    def set_device_enabled(self, cid, enabled):
        self.calls.append((cid, enabled))
        self.devices = [(c, k, lbl, enabled if c == cid else e, in_use) for c, k, lbl, e, in_use in self.devices]


S2 = ("hid:s2mk3", "hid", "Traktor Kontrol S2 MK3")
AUDIO_DEVICES = [("Speakers", "MME"), ("Traktor Kontrol S2 MK3", "MME"),
                 ("Traktor Kontrol S2 MK3", "Windows WASAPI"), ("Traktor Kontrol S2 MK3", "Windows WDM-KS")]


@pytest.fixture
def audio_devices(monkeypatch):
    monkeypatch.setattr(onboarding, "_output_devices", lambda: list(AUDIO_DEVICES))
    monkeypatch.setattr(onboarding.platform, "system", lambda: "Windows")


def make_page(qtbot, manager=None, settings=None):
    page = OnboardingPage(settings or AppSettings(), manager)
    qtbot.addWidget(page)
    page.resize(1100, 760)
    page.show()
    return page


def test_suggest_output_prefers_wasapi_and_matches_controller_name():
    assert suggest_output("Traktor Kontrol S2 MK3", AUDIO_DEVICES, windows=True) == (
        "Traktor Kontrol S2 MK3", "Windows WASAPI")
    assert suggest_output("Traktor Kontrol S2 MK3", [("Speakers", "MME")], windows=True) is None
    assert ("Traktor Kontrol S2 MK3", "Windows WDM-KS") not in usable_devices(AUDIO_DEVICES, windows=True)


def test_device_list_reflects_detected_and_toggle_calls_manager(qtbot):
    mgr = FakeManager(devices=[("hid:s2mk3", "hid", "Traktor Kontrol S2 MK3", True, True),
                               ("midi:Minifuse 2 MIDI", "midi", "Minifuse 2 MIDI", False, False)])
    page = make_page(qtbot, mgr)
    page.go_to(1)
    assert set(page.device_segments) == {"hid:s2mk3", "midi:Minifuse 2 MIDI"}
    assert page.device_segments["hid:s2mk3"].current() == "on"
    assert page.device_segments["midi:Minifuse 2 MIDI"].current() == "off"
    page.device_segments["midi:Minifuse 2 MIDI"].buttons["on"].click()
    assert mgr.calls == [("midi:Minifuse 2 MIDI", True)]
    assert page.device_segments["midi:Minifuse 2 MIDI"].current() == "on"


def test_device_list_updates_when_a_controller_is_plugged_in(qtbot):
    mgr = FakeManager()
    page = make_page(qtbot, mgr)
    page.go_to(1)
    assert page.device_segments == {}
    assert page._timer.isActive()
    mgr.devices = [("midi:DDJ-400", "midi", "DDJ-400", True, True)]
    page._poll_devices()
    assert "midi:DDJ-400" in page.device_segments
    page.go_to(2)
    assert not page._timer.isActive()


def test_audio_step_writes_devices_into_settings(qtbot, audio_devices):
    settings = AppSettings()
    mgr = FakeManager(connected=[S2])
    page = make_page(qtbot, mgr, settings)
    committed = []
    page.audio_committed.connect(lambda: committed.append(1))
    page.go_to(2)
    # the controller's own WASAPI interface is preselected, WDM-KS is not offered
    assert page.output_combo.currentData() == ("Traktor Kontrol S2 MK3", "Windows WASAPI")
    assert _idx(page.output_combo, ("Traktor Kontrol S2 MK3", "Windows WDM-KS")) == -1
    page.output_combo.setCurrentIndex(_idx(page.output_combo, ("Speakers", "MME")))
    page.monitor_combo.setCurrentIndex(_idx(page.monitor_combo, ("Traktor Kontrol S2 MK3", "MME")))
    page.go_next()
    cfg = settings.controllers[0]
    assert cfg.controller_id == "hid:s2mk3" and cfg.is_master_output
    assert (cfg.audio_device_name, cfg.audio_hostapi_name) == ("Speakers", "MME")
    assert (cfg.monitor_device_name, cfg.monitor_hostapi_name) == ("Traktor Kontrol S2 MK3", "MME")
    assert settings.last_master_controller_id == "hid:s2mk3" and settings.buffer_auto
    assert committed == [1] and page.step == 3


def test_audio_step_without_controller_writes_nothing(qtbot, audio_devices):
    settings = AppSettings()
    page = make_page(qtbot, FakeManager(), settings)
    page.go_to(2)
    page.go_next()
    assert settings.controllers == []


def test_mapping_step_requests_controller_setup(qtbot):
    page = make_page(qtbot, FakeManager(connected=[S2]))
    got = []
    page.calibrate_requested.connect(got.append)
    page.go_to(3)
    btn = next(b for b in page.findChildren(Pill) if b.text().startswith("Open Controller Setup"))
    btn.click()
    assert got == ["hid:s2mk3"]


def test_navigation_and_buttons(qtbot):
    page = make_page(qtbot, FakeManager())
    assert page.step == 0 and page.back_button.isHidden()
    page.next_button.click()
    assert page.step == 1 and not page.back_button.isHidden()
    page.back_button.click()
    assert page.step == 0
    page.go_to(5)
    assert page.next_button.text() == "Finish"
    done = []
    page.finished.connect(lambda: done.append(1))
    page.next_button.click()
    assert done == [1]


def test_every_step_builds(qtbot, audio_devices):
    page = make_page(qtbot, FakeManager(devices=[("hid:s2mk3", "hid", "Traktor Kontrol S2 MK3", True, True)],
                                        connected=[S2]))
    for n in range(6):
        page.go_to(n)
        assert page.step == n


# ---- main window wiring ------------------------------------------------------------------
def _close(w):
    w.close()
    w.controller_manager.stop()
    w.usb_watcher.stop()
    w.audio_engine.close()
    w.library.close_all()


@pytest.fixture
def window(qtbot):
    from moum_deck.ui.main_window import MainWindow
    w = MainWindow()
    qtbot.addWidget(w)
    yield w
    _close(w)


def test_fresh_install_shows_the_guide_and_skip_persists(window):
    assert window.settings.onboarding_done is False
    window.start_onboarding_if_needed()
    assert window.stack.currentWidget() is window.onboarding_page
    window.onboarding_page.skipped.emit()
    assert window.stack.currentWidget() is window.main_page
    assert AppSettings.load().onboarding_done is True
    window.start_onboarding_if_needed()          # not shown again
    assert window.stack.currentWidget() is window.main_page


def test_finish_persists(window):
    window.show_onboarding()
    window.onboarding_page.go_to(5)
    window.onboarding_page.next_button.click()
    assert window.stack.currentWidget() is window.main_page
    assert AppSettings.load().onboarding_done is True


def test_configured_settings_do_not_show_the_guide(qtbot):
    from moum_deck.ui.main_window import MainWindow
    AppSettings(onboarding_done=True).save()
    w = MainWindow()
    qtbot.addWidget(w)
    try:
        w.start_onboarding_if_needed()
        assert w.onboarding_page is None and w.stack.currentWidget() is w.main_page
    finally:
        _close(w)


def test_help_menu_reopens_the_guide(window):
    window.settings.onboarding_done = True
    # keep the action list referenced: with PySide6 6.9 (macOS 12) the menu wrapper dies with it
    actions = window.menuBar().actions()
    help_menu = next(a.menu() for a in actions if a.text() == "&Help")
    action = next(a for a in help_menu.actions() if a.text().startswith("Setup guide"))
    action.trigger()
    assert window.stack.currentWidget() is window.onboarding_page
    assert window.onboarding_page.step == 0


def test_old_settings_without_the_key():
    path = paths.settings_path()
    path.write_text(json.dumps({"library_folders": ["music"]}), encoding="utf-8")
    assert AppSettings.load().onboarding_done is True       # existing, configured user
    path.write_text(json.dumps({"deck_count": 4}), encoding="utf-8")
    assert AppSettings.load().onboarding_done is False
    path.write_text(json.dumps({"controllers": [{"controller_id": "hid:s2mk3", "kind": "s2mk3",
                                                 "audio_device_name": "X"}]}), encoding="utf-8")
    assert AppSettings.load().onboarding_done is True


def test_fresh_app_data_is_not_done_and_flag_round_trips():
    path = paths.settings_path()
    if path.exists():
        path.unlink()
    assert AppSettings.load().onboarding_done is False
    AppSettings(onboarding_done=True).save()
    assert AppSettings.load().onboarding_done is True


def _idx(combo, data):
    return next((i for i in range(combo.count()) if tuple(combo.itemData(i) or ()) == data), -1)


def test_next_keeps_the_focus_in_the_window_and_makes_no_extra_windows(qtbot):
    """macOS: pressing Next jumped from the full-screen window to the desktop. The rebuilt
    page must not detach the pressed button into a window of its own, and the focus must
    stay inside the page."""
    from PySide6.QtWidgets import QApplication
    from moum_deck.config import AppSettings
    from moum_deck.ui.onboarding import OnboardingPage
    page = OnboardingPage(AppSettings(), None)
    qtbot.addWidget(page)
    page.show()
    before = set(QApplication.topLevelWidgets())
    for _ in range(4):
        old = page.next_button
        old.setFocus()
        page.go_next()
        assert not old.isWindow()                         # not turned into a top-level window
        focus = QApplication.focusWidget()
        assert focus is None or focus is page or page.isAncestorOf(focus)
    new_windows = [w for w in QApplication.topLevelWidgets() if w not in before and w.isVisible()]
    assert new_windows == []
