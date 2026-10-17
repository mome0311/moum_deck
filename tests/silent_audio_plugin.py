"""Opt-in pytest plugin: every real audio output opened during the test run outputs silence.

The suite mostly mocks sounddevice, but a few UI paths (track preview, the setup guide's
test tone, MainWindow with a saved master output) can reach the real device. Use this
when tests must not make any sound (e.g. running them at night on a machine with
speakers or a DJ controller connected):

    PYTHONPATH=tests QT_QPA_PLATFORM=offscreen venv/bin/python -m pytest -p silent_audio_plugin

Streams are still really opened on the device - only the samples are replaced by zeros
after the app's callback has produced them, so the code under test runs unchanged.
Tests that monkeypatch sounddevice themselves are unaffected (their patch wins).
"""
from __future__ import annotations

import functools


def _silence_sounddevice():
    import numpy as np
    import sounddevice as sd

    real_stream = sd.OutputStream
    real_play = sd.play

    class SilentOutputStream(real_stream):
        def __init__(self, *args, callback=None, **kwargs):
            if callback is not None:
                @functools.wraps(callback)
                def silent(outdata, frames, time_info, status):  # noqa: ANN001
                    try:
                        return callback(outdata, frames, time_info, status)
                    finally:
                        outdata.fill(0)
                kwargs["callback"] = silent
            super().__init__(*args, **kwargs)

        def write(self, data):  # noqa: ANN001 - blocking-mode writes
            return super().write(np.zeros_like(np.asarray(data)))

    @functools.wraps(real_play)
    def silent_play(data, *args, **kwargs):  # noqa: ANN001
        return real_play(np.zeros_like(np.asarray(data)), *args, **kwargs)

    sd.OutputStream = SilentOutputStream
    sd.play = silent_play


def pytest_configure(config):  # noqa: ANN001
    _silence_sounddevice()
