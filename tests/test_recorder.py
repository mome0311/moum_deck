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
