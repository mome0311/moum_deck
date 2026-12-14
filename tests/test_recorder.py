import numpy as np
import soundfile as sf

from moum_deck.audio.decode import ENGINE_SAMPLERATE
from moum_deck.audio.engine import AudioEngine
from moum_deck.audio.recorder import Recorder


def test_recorder_writes_pushed_audio_to_wav(tmp_path):
    path = tmp_path / "out.wav"
    rec = Recorder()
    rec.start(path, samplerate=44100, channels=2)

    block = np.column_stack([np.full(512, 0.5, dtype=np.float32), np.full(512, -0.5, dtype=np.float32)])
    for _ in range(10):
        rec.push(block)

    written_path = rec.stop()
    assert written_path == path
    assert not rec.is_recording

    data, sr = sf.read(str(path))
    assert sr == 44100
    assert data.shape[0] == 512 * 10
    assert np.allclose(data[:, 0], 0.5, atol=0.01)
    assert np.allclose(data[:, 1], -0.5, atol=0.01)


def test_recorder_push_before_start_is_noop():
    rec = Recorder()
    block = np.zeros((256, 2), dtype=np.float32)
    rec.push(block)  # must not raise even though start() was never called
    assert rec.is_recording is False


def test_recorder_ignores_pushes_after_stop(tmp_path):
    path = tmp_path / "out.wav"
    rec = Recorder()
    rec.start(path, samplerate=44100)
    rec.push(np.zeros((512, 2), dtype=np.float32))
    rec.stop()
    rec.push(np.zeros((512, 2), dtype=np.float32))  # must not raise

    data, _ = sf.read(str(path))
    assert data.shape[0] == 512


def test_audio_engine_on_master_block_feeds_recorder(tmp_path):
    path = tmp_path / "master.wav"
    engine = AudioEngine(["1", "2", "3", "4"])
    engine.start_recording(path)

    block = np.column_stack([np.full(256, 0.25, dtype=np.float32), np.full(256, 0.25, dtype=np.float32)])
    for _ in range(5):
        engine.on_master_block(block)

    engine.stop_recording()
    data, sr = sf.read(str(path))
    assert sr == ENGINE_SAMPLERATE
    assert data.shape[0] == 256 * 5
    assert np.allclose(data, 0.25, atol=0.01)


def test_audio_engine_not_recording_by_default_ignores_master_blocks(tmp_path):
    engine = AudioEngine(["1", "2", "3", "4"])
    block = np.zeros((256, 2), dtype=np.float32)
    engine.on_master_block(block)  # must not raise, nothing recording
    assert engine.recorder.is_recording is False


def test_audio_engine_close_stops_active_recording(tmp_path):
    path = tmp_path / "master.wav"
    engine = AudioEngine(["1", "2", "3", "4"])
    engine.start_recording(path)
    engine.on_master_block(np.zeros((256, 2), dtype=np.float32))
    engine.close()
    assert engine.recorder.is_recording is False
    data, _ = sf.read(str(path))
    assert data.shape[0] == 256


# --- a slow disk: stop() must never close the file under the writer, nor block the GUI ---

import threading as _threading
import time as _time

from moum_deck.audio import recorder as recorder_mod


class _SlowFile:
    """Stands in for soundfile.SoundFile: write() waits on `gate` (a disk that stalls)."""
    gate = None
    made = []

    def __init__(self, name, **_kw):
        self.name = name
        self.writes = 0
        self.writing = False
        self.closed = False
        self.closed_while_writing = False
        self.entered = _threading.Event()
        _SlowFile.made.append(self)

    def write(self, data):
        self.writing = True
        self.entered.set()
        _SlowFile.gate.wait(5.0)
        self.writes += 1
        self.writing = False

    def close(self):
        if self.writing:
            self.closed_while_writing = True
        self.closed = True


def _slow_disk(monkeypatch, maxsize=None):
    _SlowFile.gate = _threading.Event()
    _SlowFile.made = []
    monkeypatch.setattr(recorder_mod.sf, "SoundFile", _SlowFile)
    monkeypatch.setattr(recorder_mod, "STOP_WAIT_SEC", 0.05, raising=False)
    if maxsize is not None:
        monkeypatch.setattr(recorder_mod, "QUEUE_MAXSIZE", maxsize)
    return _SlowFile


def _block():
    return np.zeros((64, 2), dtype=np.float32)


def _wait_closed(f, timeout=3.0):
    end = _time.monotonic() + timeout
    while not f.closed and _time.monotonic() < end:
        _time.sleep(0.01)


def test_stop_on_a_slow_disk_never_closes_the_file_under_a_running_write(tmp_path, monkeypatch):
    slow = _slow_disk(monkeypatch)
    rec = Recorder()
    rec.start(tmp_path / "a.wav", samplerate=44100)
    rec.push(_block())
    f = slow.made[0]
    assert f.entered.wait(2.0)
    t0 = _time.monotonic()
    rec.stop()
    assert _time.monotonic() - t0 < 1.0            # the GUI thread is not held for long
    assert not f.closed_while_writing
    slow.gate.set()
    _wait_closed(f)
    assert f.closed and not f.closed_while_writing and f.writes == 1


def test_a_new_recording_never_gets_blocks_of_the_one_still_being_written(tmp_path, monkeypatch):
    slow = _slow_disk(monkeypatch)
    rec = Recorder()
    rec.start(tmp_path / "a.wav", samplerate=44100)
    rec.push(_block())
    first = slow.made[0]
    assert first.entered.wait(2.0)
    rec.stop()                                     # the first writer is still stuck in write()
    rec.start(tmp_path / "b.wav", samplerate=44100)
    second = slow.made[1]
    for _ in range(3):
        rec.push(_block())
    slow.gate.set()
    rec.stop()
    _wait_closed(first)
    _wait_closed(second)
    assert first.writes == 1
    assert second.writes == 3
    assert rec.elapsed_sec == 3 * 64 / 44100


def test_stop_never_blocks_on_a_full_queue(tmp_path, monkeypatch):
    slow = _slow_disk(monkeypatch, maxsize=2)
    rec = Recorder()
    rec.start(tmp_path / "a.wav", samplerate=44100)
    rec.push(_block())
    assert slow.made[0].entered.wait(2.0)
    for _ in range(5):                             # 2 fit, the rest are dropped
        rec.push(_block())
    done = _threading.Event()
    _threading.Thread(target=lambda: (rec.stop(), done.set()), daemon=True).start()
    try:
        assert done.wait(2.0), "stop() blocked on the full queue"
    finally:
        slow.gate.set()
    _wait_closed(slow.made[0])
    assert slow.made[0].writes == 3                # the queued blocks still reach the file


def test_wait_closed_says_no_until_a_slow_disk_has_closed_the_file(tmp_path, monkeypatch):
    slow = _slow_disk(monkeypatch)
    rec = Recorder()
    path = tmp_path / "a.wav"
    rec.start(path, samplerate=44100)
    rec.push(_block())
    f = slow.made[0]
    assert f.entered.wait(2.0)
    assert rec.stop() == path                       # stop() gave up waiting: the disk is still busy
    assert rec.wait_closed(path, timeout=0) is False
    assert rec.wait_closed(timeout=0.05) is False
    slow.gate.set()
    assert rec.wait_closed(path, timeout=3.0) is True
    assert f.closed and not f.closed_while_writing
    assert rec.wait_closed(tmp_path / "other.wav", timeout=0) is True   # nothing of that name is open


def _sleepy_soundfile(monkeypatch, delay):
    """A real WAV writer whose write() takes `delay` seconds (a slow USB stick)."""
    import moum_deck.audio.recorder as recorder_mod
    import time as _t
    real = sf.SoundFile

    class Sleepy(real):
        def write(self, data):
            _t.sleep(delay)
            return super().write(data)

    monkeypatch.setattr(recorder_mod.sf, "SoundFile", Sleepy)
    monkeypatch.setattr(recorder_mod, "STOP_WAIT_SEC", 0.05)
    return real


def test_closing_the_engine_on_a_slow_disk_leaves_a_complete_wav(tmp_path, monkeypatch):
    real = _sleepy_soundfile(monkeypatch, 0.02)
    engine = AudioEngine(["1", "2"])
    path = tmp_path / "slow.wav"
    engine.start_recording(path)
    for _ in range(20):                             # about 0.4 s of writing behind the 0.05 s stop wait
        engine.recorder.push(np.full((512, 2), 0.25, dtype=np.float32))
    engine.close()                                  # the app quits right after this
    with real(str(path)) as f:                      # the header is final: the full length reads back
        assert f.frames == 20 * 512


def test_a_block_pushed_behind_the_stop_mark_is_still_written(tmp_path):
    rec = Recorder()
    path = tmp_path / "late.wav"
    rec.start(path, samplerate=44100)
    job = rec._job
    rec._recording = False                          # what stop() does first, while the audio thread...
    job.stopping.set()
    job.queue.put_nowait(None)
    job.queue.put_nowait(np.full((256, 2), 0.1, dtype=np.float32))   # ...had already passed its check
    rec._recording = True
    rec.stop()
    assert rec.wait_closed(path, timeout=3.0)
    assert sf.info(str(path)).frames == 256
