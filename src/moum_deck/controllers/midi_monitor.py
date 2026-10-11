"""Diagnostic CLI: print every raw MIDI message from a port.

Run with a DDJ-400 connected to capture the real note/CC numbers for each control and
correct the DDJ-400 default mapping in `midi_mapping.py`, or map any other MIDI
controller from scratch via the app's Edit > MIDI Learn... Usage:

    python -m moum_deck.controllers.midi_monitor            # lists ports, pick one
    python -m moum_deck.controllers.midi_monitor "DDJ-400"  # substring match
"""
from __future__ import annotations

import sys

import mido


def main(argv: list[str]) -> int:
    ports = mido.get_input_names()
    if not ports:
        print("No MIDI input ports found. Is the controller connected and powered on?")
        return 1

    query = argv[1] if len(argv) > 1 else None
    if query:
        matches = [p for p in ports if query.lower() in p.lower()]
        if not matches:
            print(f"No port matching '{query}'. Available ports:")
            for p in ports:
                print(" -", p)
            return 1
        port_name = matches[0]
    else:
        print("Available MIDI input ports:")
        for i, p in enumerate(ports):
            print(f"  [{i}] {p}")
        idx = input("Select a port index: ").strip()
        port_name = ports[int(idx)]

    print(f"Listening on '{port_name}'. Press Ctrl+C to stop.")
    with mido.open_input(port_name) as port:
        for msg in port:
            print(msg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
