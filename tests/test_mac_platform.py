"""macOS port: USB volume detection, bundled hidapi loading, per-OS dependency pins.

Everything except the last HID test runs on any OS (sys.platform is patched)."""
from __future__ import annotations

import plistlib
import subprocess
import sys
from collections import namedtuple
from pathlib import Path

import pytest

from moum_deck.controllers import hid_driver
from moum_deck.library import usb

Part = namedtuple("Part", "device mountpoint fstype opts")
REPO = Path(__file__).resolve().parent.parent

USB_STICK = {"BusProtocol": "USB", "Internal": False, "RemovableMediaOrExternalDevice": True,
             "VirtualOrPhysical": "Physical"}
DISK_IMAGE = {"BusProtocol": "Disk Image", "Internal": False, "RemovableMediaOrExternalDevice": True,
              "Ejectable": True}
INTERNAL = {"BusProtocol": "PCI", "Internal": True, "RemovableMediaOrExternalDevice": False}
EXTERNAL_APFS = {"BusProtocol": "USB", "Internal": False, "RemovableMediaOrExternalDevice": True,
                 "VirtualOrPhysical": "Virtual"}


@pytest.mark.parametrize("info, expected", [
    (USB_STICK, True), (EXTERNAL_APFS, True), (DISK_IMAGE, False), (INTERNAL, False),
])
def test_mac_disk_is_external(info, expected):
    assert usb.mac_disk_is_external(info) is expected


@pytest.fixture
def mac(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    usb._mac_disk_info_cache.clear()
    yield
    usb._mac_disk_info_cache.clear()


def _fake_diskutil(monkeypatch, infos: dict[str, dict], calls: list):
    def run(cmd, **kwargs):
        calls.append(cmd[-1])
        if cmd[-1] not in infos:
            raise subprocess.CalledProcessError(1, cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=plistlib.dumps(infos[cmd[-1]]))
    monkeypatch.setattr(usb.subprocess, "run", run)


def test_mac_lists_usb_stick_but_not_disk_images_shares_or_boot_volume(mac, monkeypatch):
    parts = [Part("/dev/disk1s1", "/", "apfs", "local"),
             Part("/dev/disk2s1", "/Volumes/Installer", "hfs", "ro,local"),
             Part("/dev/disk3s1", "/Volumes/DJ USB", "msdos", "local"),
             Part("//user@server/share", "/Volumes/share", "smbfs", "nodev")]
    monkeypatch.setattr(usb.psutil, "disk_partitions", lambda all=False: parts)
    calls: list = []
    _fake_diskutil(monkeypatch, {"/dev/disk2s1": DISK_IMAGE, "/dev/disk3s1": USB_STICK}, calls)
    assert [v.mountpoint for v in usb.list_removable_volumes()] == ["/Volumes/DJ USB"]
    usb.list_removable_volumes()                      # polled again: answered from the cache
    assert sorted(calls) == ["/dev/disk2s1", "/dev/disk3s1"]


def test_mac_falls_back_to_volumes_rule_when_diskutil_fails(mac, monkeypatch):
    monkeypatch.setattr(usb.psutil, "disk_partitions",
                        lambda all=False: [Part("/dev/disk4s1", "/Volumes/X", "exfat", "local")])
    _fake_diskutil(monkeypatch, {}, [])
    assert [v.mountpoint for v in usb.list_removable_volumes()] == ["/Volumes/X"]


def test_mac_reused_device_node_is_queried_again(mac, monkeypatch):
    """After a disk image is ejected, the next USB stick can get the same /dev node."""
    parts = [Part("/dev/disk2s1", "/Volumes/Installer", "hfs", "ro")]
    monkeypatch.setattr(usb.psutil, "disk_partitions", lambda all=False: list(parts))
    infos = {"/dev/disk2s1": DISK_IMAGE}
    _fake_diskutil(monkeypatch, infos, [])
    assert usb.list_removable_volumes() == []
    parts[:] = []                                     # ejected
    usb.list_removable_volumes()
    parts[:] = [Part("/dev/disk2s1", "/Volumes/DJ USB", "msdos", "local")]
    infos["/dev/disk2s1"] = USB_STICK
    assert [v.mountpoint for v in usb.list_removable_volumes()] == ["/Volumes/DJ USB"]


def test_hidapi_preload_is_macos_only(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "win32")
    assert hid_driver._preload_bundled_hidapi_dylib() is None
    monkeypatch.setattr(sys, "platform", "darwin")
    assert hid_driver._preload_bundled_hidapi_dylib(tmp_path / "missing.dylib") is None


def test_bundled_mac_hidapi_is_shipped():
    assert hid_driver.BUNDLED_MAC_HIDAPI.is_file()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS only")
def test_hid_is_available_from_the_bundled_library_on_macos():
    assert hid_driver.HID_AVAILABLE
    loaded = hid_driver.loaded_hidapi_file()
    assert loaded is not None
    assert Path(loaded).resolve() == hid_driver.BUNDLED_MAC_HIDAPI.resolve()
    assert isinstance(hid_driver.enumerate_candidate_devices(), list)


def _pinned_pyside6(sys_platform: str) -> list[str]:
    from packaging.requirements import Requirement

    env = {"sys_platform": sys_platform}
    pins = []
    for line in (REPO / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        req = Requirement(line)
        if req.name.lower() == "pyside6" and (req.marker is None or req.marker.evaluate(env)):
            pins.append(str(req.specifier))
    return pins


def test_requirements_keep_windows_pyside6_and_pin_a_macos12_build():
    assert _pinned_pyside6("win32") == ["==6.11.2"]
    assert _pinned_pyside6("darwin") == ["==6.9.3"]   # 6.11 wheels need macOS 13+


def test_input_monitoring_wording_follows_macos_version_and_launch_mode():
    from moum_deck.ui import mac_permissions as mp

    script, bundle = "/x/venv/bin/python3", "/Applications/moum deck.app/Contents/MacOS/moum deck"
    assert mp.macos_major("12.7.6") == 12 and mp.macos_major("") == 0
    assert mp.input_monitoring_path("12.7.6", script).startswith("System Preferences › Security & Privacy")
    assert "Terminal" in mp.input_monitoring_path("12.7.6", script)
    assert mp.input_monitoring_path("13.6", bundle) == \
        "System Settings › Privacy & Security › Input Monitoring › moum deck"
    assert "Terminal" in mp.input_monitoring_hint("14.0", script)
    assert "System Preferences" in mp.input_monitoring_hint("12.0", bundle)
    assert mp.settings_app_button_text("12.7") == "Check in System Preferences"


def test_mac_permission_texts_are_translated():
    from moum_deck.ui import i18n
    from moum_deck.ui import mac_permissions as mp

    i18n.set_language("ja")
    for release in ("12.7", "13.0"):
        for exe in ("/x/venv/bin/python3", "/A/moum deck.app/Contents/MacOS/moum deck"):
            assert "入力監視" in mp.input_monitoring_path(release, exe)
            assert "入力監視" in mp.input_monitoring_hint(release, exe)
    assert i18n.missing() == set()


def test_ctrl_shortcuts_are_shown_as_command_keys_only_on_macos():
    from moum_deck.ui.i18n import platform_shortcut_text as show

    assert show("Library view (Ctrl+L, Esc to go back)", "darwin") == "Library view (⌘L, Esc to go back)"
    assert show("Dark mode (Ctrl+Shift+D).", "darwin") == "Dark mode (⇧⌘D)."
    assert show("Library view (Ctrl+L, Esc to go back)", "win32") == "Library view (Ctrl+L, Esc to go back)"


def test_midi_port_list_drops_nameless_ports(monkeypatch):
    """python-rtmidi on CoreMIDI can report a port name as None."""
    from moum_deck.controllers import midi_driver

    monkeypatch.setattr(midi_driver.mido, "get_input_names", lambda: ["DDJ-400", None, ""])
    assert midi_driver.GenericMidiDriver.list_ports() == ["DDJ-400"]


def test_itunes_localhost_url_with_double_slash_is_a_plain_posix_path(monkeypatch):
    from moum_deck.library import itunes_import

    monkeypatch.setattr(itunes_import.os, "name", "posix")
    assert itunes_import._file_url_to_path("file://localhost//Users/a/b.mp3") == Path("/Users/a/b.mp3")
    assert itunes_import._file_url_to_path("file:///Users/a/b.mp3") == Path("/Users/a/b.mp3")
    assert itunes_import._file_url_to_path("file://server/share/b.mp3") == Path("//server/share/b.mp3")


def test_menu_items_have_explicit_roles_so_mac_does_not_guess(qtbot):
    """macOS moves menu items into the app menu by their text unless the role is explicit:
    "Setup guide..." became "Preferences..." and opened the setup guide (human report)."""
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QMenu
    from moum_deck.ui.main_window import MainWindow
    w = MainWindow()
    qtbot.addWidget(w)
    try:
        actions = [a for m in w.menuBar().findChildren(QMenu) for a in m.actions() if not a.isSeparator()]
        assert actions and all(a.menuRole() != QAction.MenuRole.TextHeuristicRole for a in actions)
        roles = {a.text(): a.menuRole() for a in actions}
        prefs = [t for t, r in roles.items() if r == QAction.MenuRole.PreferencesRole]
        assert prefs == [w.settings_action.text()]                 # only Settings is "Preferences..."
        assert w.about_action.menuRole() == QAction.MenuRole.AboutRole
        assert w.exit_action.menuRole() == QAction.MenuRole.QuitRole
        setup_guide = next(a for a in actions if "Setup guide" in a.text())
        assert setup_guide.menuRole() == QAction.MenuRole.NoRole
        w._retranslate("en")                                       # rebuilt menus keep the roles
        acts = [a for m in w.menuBar().findChildren(QMenu) for a in m.actions() if not a.isSeparator()]
        assert all(a.menuRole() != QAction.MenuRole.TextHeuristicRole for a in acts if not a.parent() is None)
        assert w.settings_action.menuRole() == QAction.MenuRole.PreferencesRole
    finally:
        w.controller_manager.stop()
        w.usb_watcher.stop()
        w.audio_engine.close()
        w.library.close_all()
