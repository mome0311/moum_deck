"""Where macOS keeps the Input Monitoring permission, worded for the running system.

Two things change the wording:
- macOS 13 renamed "System Preferences › Security & Privacy › Privacy" to "System Settings ›
  Privacy & Security" (macOS 12 is still supported).
- Started from run_moum_deck.command, moum deck runs inside Terminal, so the permission is
  Terminal's (macOS asks for it per app bundle); only a packaged moum deck.app gets its own
  entry.

# ★VERIFY: on real hardware, whether reading the S2 MK3 (vendor-defined usage page 0xFF01)
# needs Input Monitoring at all. On macOS 12 / Intel it opened, accepted LED reports and
# answered input-report requests without the permission; button presses are unconfirmed.
"""
from __future__ import annotations

import platform
import sys

from .i18n import tr


def macos_major(release: str | None = None) -> int:
    """13 for "13.6.1"; 0 when unknown (not macOS)."""
    text = platform.mac_ver()[0] if release is None else release
    try:
        return int(text.split(".")[0])
    except (ValueError, IndexError):
        return 0


def running_as_app_bundle(executable: str | None = None) -> bool:
    return ".app/Contents/MacOS/" in (sys.executable if executable is None else executable)


def input_monitoring_path(release: str | None = None, executable: str | None = None) -> str:
    """The settings path down to the entry to switch on."""
    new_settings = macos_major(release) >= 13
    if running_as_app_bundle(executable):
        if new_settings:
            return tr("System Settings › Privacy & Security › Input Monitoring › moum deck")
        return tr("System Preferences › Security & Privacy › Privacy › Input Monitoring › moum deck")
    if new_settings:
        return tr("System Settings › Privacy & Security › Input Monitoring › Terminal "
                  "(the app moum deck was started from)")
    return tr("System Preferences › Security & Privacy › Privacy › Input Monitoring › Terminal "
              "(the app moum deck was started from)")


def input_monitoring_hint(release: str | None = None, executable: str | None = None) -> str:
    """One sentence for the setup guide."""
    new_settings = macos_major(release) >= 13
    if running_as_app_bundle(executable):
        if new_settings:
            return tr("macOS: if a HID controller (S2 MK3) does not respond, allow moum deck in "
                      "System Settings › Privacy & Security › Input Monitoring, then restart the app.")
        return tr("macOS: if a HID controller (S2 MK3) does not respond, allow moum deck in "
                  "System Preferences › Security & Privacy › Privacy › Input Monitoring, then restart the app.")
    if new_settings:
        return tr("macOS: if a HID controller (S2 MK3) does not respond, allow Terminal (the app moum deck "
                  "was started from) in System Settings › Privacy & Security › Input Monitoring, then quit "
                  "Terminal and start moum deck again.")
    return tr("macOS: if a HID controller (S2 MK3) does not respond, allow Terminal (the app moum deck "
              "was started from) in System Preferences › Security & Privacy › Privacy › Input Monitoring, "
              "then quit Terminal and start moum deck again.")


def settings_app_button_text(release: str | None = None) -> str:
    if macos_major(release) >= 13:
        return tr("Check in System Settings")
    return tr("Check in System Preferences")
