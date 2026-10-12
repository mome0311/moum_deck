"""Diagnostic CLI: print raw HID input reports (hex) from the Traktor Kontrol S2 MK3.

Normal setup is done in the app (Controller Setup calibrates each control
automatically); this is only for low-level troubleshooting when a controller sends
nothing or behaves unexpectedly. Usage:

    python -m moum_deck.controllers.hid_monitor
"""
from __future__ import annotations

import sys

# Import order matters: s2mk3 registers the bundled hidapi.dll's directory
# (os.add_dll_directory, Windows) / preloads the bundled libhidapi.dylib (macOS) as a
# side effect of importing it, which the bare `import hid` below depends on to succeed
# on a machine with no system-wide hidapi install.
from .s2mk3 import PRODUCT_NAME_HINT, VENDOR_ID_NATIVE_INSTRUMENTS

import hid


def main(argv: list[str]) -> int:
    devices = hid.enumerate(VENDOR_ID_NATIVE_INSTRUMENTS, 0)
    if not devices:
        print("No Native Instruments HID devices found. Is the S2 MK3 connected and powered on?")
        return 1

    print("Native Instruments HID devices found:")
    for i, d in enumerate(devices):
        print(f"  [{i}] {d.get('product_string')!r} path={d.get('path')}")

    matches = [d for d in devices if PRODUCT_NAME_HINT.lower() in (d.get("product_string") or "").lower()]
    chosen = matches[0] if matches else devices[0]
    if not matches:
        print(f"No device matched '{PRODUCT_NAME_HINT}'; falling back to the first NI device found.")

    dev = hid.Device(path=chosen["path"])
    dev.nonblocking = False
    print(f"Reading input reports from {chosen.get('product_string')!r}. Press Ctrl+C to stop.")
    prev = None
    try:
        while True:
            data = dev.read(64, timeout=1000)
            if not data:
                continue
            hex_str = " ".join(f"{b:02x}" for b in data)
            if data != prev:
                print(hex_str)
                prev = data
    except KeyboardInterrupt:
        pass
    finally:
        dev.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
