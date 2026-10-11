"""4-deck UI performance guards: waveform chunks are built off the GUI thread and match the
synchronous build, a zoom change never leaves a lane blank, and widgets whose state did not
change do not repaint (the 60 fps path must stay proportional to what actually moves)."""
import numpy as np
import pytest
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QWidget

from moum_deck.audio.analysis import DETAIL_BUCKET, compute_waveform_detail
from moum_deck.audio.engine import Mixer
from moum_deck.ui import theme
from moum_deck.ui import waveform_widget as ww
from moum_deck.ui.deck_widget import DeckWidget
from moum_deck.ui.jog_wheel import JogWheel
from moum_deck.ui.main_window import MainWindow
from moum_deck.ui.waveform_widget import CHUNK_PX, WaveformWidget, build_chunk_opaque

SR = 44100


@pytest.fixture(scope="module")
def track_data():
    rng = np.random.default_rng(3)
    t = np.arange(SR * 20) / SR
    sig = (np.sin(2 * np.pi * 60 * t) * (np.sin(2 * np.pi * 2 * t) > 0) * 0.7 + rng.normal(0, 0.05, t.size)).astype(np.float32)
    detail = compute_waveform_detail(np.column_stack([sig, sig]), SR)
    peaks = rng.integers(20, 255, (int(20 * SR / 512), 4)).astype(np.uint8)
    beats = [0.5 + i * 0.5 for i in range(38)]
    return peaks, detail, beats


def _lane(track_data, qtbot, width=800, height=60):
    peaks, detail, beats = track_data
    host = QWidget()
    qtbot.addWidget(host)
    lane = WaveformWidget(zoomed=True, parent=host)
    lane.setGeometry(0, 0, width, height)
    host.resize(width, height)
    lane.set_waveform(peaks, 512 / SR, 20.0)
    lane.set_waveform_detail(detail, DETAIL_BUCKET / SR)
    lane.set_playback_state(8.0, beats, [])
    return host, lane


def _count_updates(widget):
    calls = []
    widget.update = lambda *a: calls.append(a)
    return calls


def test_worker_chunks_are_identical_to_the_direct_build(qtbot, track_data):
    host, lane = _lane(track_data, qtbot)
    host.show()
    host.grab()                                    # first paint asks the workers for the visible chunks
    assert lane.pending_chunks() > 0
    assert lane.wait_for_chunks(10.0)
    assert lane._chunks
    for key, img in lane._chunks.items():
        index, pps, h, dpr, tint = key
        direct = build_chunk_opaque(lane.peaks, lane.bucket_seconds, lane.detail, lane.detail_seconds,
                                    index, pps, h, tint, lane.background)
        assert img.size() == direct.size() and img.size().width() == CHUNK_PX
        assert img == direct


def test_worker_chunks_match_the_translucent_render_on_the_lane_colour(qtbot, track_data):
    """The opaque chunk is the old translucent chunk flattened onto the tile colour."""
    peaks, detail, _ = track_data
    alpha = ww.build_chunk_image(peaks, 512 / SR, detail, DETAIL_BUCKET / SR, 1, 100.0, 40, True)
    flat = ww.compose_opaque(alpha, theme.TILE)
    assert not flat.hasAlphaChannel()
    bg = QColor(theme.TILE)
    for x, y in ((3, 0), (50, 20), (400, 10), (700, 39)):
        a = QColor.fromRgba(alpha.pixel(x, y))        # unpremultiplied
        f = QColor(flat.pixel(x, y))
        for chan_a, chan_f, chan_bg in ((a.red(), f.red(), bg.red()), (a.green(), f.green(), bg.green()),
                                        (a.blue(), f.blue(), bg.blue())):
            want = chan_a * a.alpha() / 255 + chan_bg * (255 - a.alpha()) / 255
            assert abs(chan_f - want) <= 2


def test_zoom_change_is_not_blank_while_new_chunks_render(qtbot, track_data, monkeypatch):
    host, lane = _lane(track_data, qtbot)
    host.show()
    host.grab()
    assert lane.wait_for_chunks(10.0)
    host.grab()                                    # a complete paint: its chunks are the stand-in source
    # new zoom, and the workers never deliver (the worst case of a slow render)
    monkeypatch.setattr(ww.chunk_renderer(), "submit", lambda job, prio: None)
    lane.zoom_beats = 8
    lane.update()
    img = host.grab().toImage().convertToFormat(QImage.Format_RGB32)
    bg = QColor(theme.TILE).rgb() & 0xFFFFFF
    row = img.height() // 2
    painted = sum(1 for x in range(img.width()) if (img.pixel(x, row) & 0xFFFFFF) != bg)
    assert painted > img.width() // 4              # the previous zoom, scaled, is still showing
    assert lane.pending_chunks() > 0


def test_no_chunk_build_on_the_gui_thread(qtbot, track_data, monkeypatch):
    host, lane = _lane(track_data, qtbot)
    calls = []
    real = ww.build_chunk_opaque
    import threading
    gui = threading.current_thread()

    def spy(*a, **k):
        calls.append(threading.current_thread() is gui)
        return real(*a, **k)

    monkeypatch.setattr(ww, "build_chunk_opaque", spy)
    host.show()
    host.grab()
    assert lane.wait_for_chunks(10.0)
    assert calls and not any(calls)


def test_lane_repaints_only_when_the_picture_changes(qtbot, track_data):
    host, lane = _lane(track_data, qtbot)
    host.show()
    host.grab()
    assert lane.wait_for_chunks(10.0)
    host.grab()
    calls = _count_updates(lane)
    peaks, detail, beats = track_data
    pos = lane.position_sec
    lane.set_playback_state(pos, lane.beat_times, [])                   # identical call
    lane.set_playback_state(pos + 0.0001, lane.beat_times, [])          # far less than a pixel
    assert calls == []
    lane.set_playback_state(pos + 0.05, lane.beat_times, [])            # a few pixels
    assert len(calls) == 1
    lane.set_playback_state(pos + 0.05, lane.beat_times, [(9.0, "#ff6a1a")])   # a cue appeared
    assert len(calls) == 2


def test_overview_repaints_per_pixel_not_per_frame(qtbot, track_data):
    peaks, _detail, beats = track_data
    host = QWidget()
    qtbot.addWidget(host)
    ov = WaveformWidget(zoomed=False, parent=host)
    ov.setGeometry(0, 0, 400, 40)
    host.resize(400, 40)
    ov.set_waveform(peaks, 512 / SR, 20.0)
    ov.set_playback_state(5.0, beats, [])
    host.show()
    host.grab()
    calls = _count_updates(ov)
    for i in range(60):                                                 # one second of 60 fps frames
        before = len(calls)
        ov.set_playback_state(5.0 + i / 60, ov.beat_times, [])
        if len(calls) > before:
            host.grab()                                                 # the repaint that update() would schedule
    assert 0 < len(calls) <= 25                                         # 20 px/s at most, not 60 repaints


def test_grid_strip_is_built_rarely_while_scrolling(qtbot, track_data):
    host, lane = _lane(track_data, qtbot)
    host.show()
    host.grab()
    assert lane.wait_for_chunks(10.0)
    builds = []
    real = lane._build_grid
    lane._build_grid = lambda *a, **k: builds.append(1) or real(*a, **k)
    for i in range(120):
        lane.set_playback_state(8.0 + i * 0.016, lane.beat_times, [])
        host.grab()
    assert len(builds) <= 2


def test_dimmed_chunk_is_the_played_side_look(qtbot, track_data):
    host, lane = _lane(track_data, qtbot)
    img = lane._chunk(0, 100.0, 40, 1.0)
    key = lane._chunk_key(0, 100.0, 40, 1.0)
    dim = lane._dimmed(key, img)
    assert dim.size() == img.size() and dim is lane._dimmed(key, img)   # made once
    tile = QColor(theme.TILE)
    for x, y in ((0, 0), (200, 20), (500, 15)):
        a, d = QColor(img.pixel(x, y)), QColor(dim.pixel(x, y))
        want = a.red() * 0.3 + tile.red() * 0.7
        assert abs(d.red() - want) <= 2


# ---- jog wheel ------------------------------------------------------------------------------
def test_jog_wheel_repaints_only_the_turning_parts(qtbot):
    jog = JogWheel()
    qtbot.addWidget(jog)
    jog.resize(180, 180)
    jog.show()
    jog.grab()
    jog.set_state(0.30, True, False, [], 10.0, 1.0)
    jog.grab()
    calls = _count_updates(jog)
    jog.set_state(0.30, True, False, [], 10.0, 1.0)                     # nothing changed
    assert calls == []
    jog.set_state(0.30001, True, False, [], 10.0, 1.0)                  # ring moved far less than a step
    assert calls == []
    jog.set_state(0.30001, True, False, [], 10.1, 1.0)                  # platter turned
    assert len(calls) == 1 and len(calls[0]) == 1                       # a region, not the whole wheel
    region_area = sum(r.width() * r.height() for r in calls[0][0])
    assert region_area < 0.4 * 180 * 180
    jog.set_state(0.32, True, False, [], 10.1, 1.0)                     # ring advanced a visible step
    assert len(calls) == 2 and calls[1] == ()
    jog.set_state(0.32, True, True, [], 10.1, 1.0)                      # warning colour
    assert len(calls) == 3


def test_jog_wheel_paints_opaque_and_caches_its_static_layer(qtbot):
    jog = JogWheel()
    qtbot.addWidget(jog)
    jog.resize(180, 180)
    jog.show()
    jog.grab()
    first = jog._static_pm
    jog.set_state(0.30, True, False, [], 10.0, 1.0)
    jog.grab()
    jog.set_state(0.30, True, False, [], 10.2, 1.0)
    jog.grab()
    assert first is not None and jog._static_pm is not None
    assert jog.testAttribute(__import__("PySide6.QtCore", fromlist=["Qt"]).Qt.WA_OpaquePaintEvent)
    key = jog._static_key
    for i in range(20):                                                 # turning does not redraw the static layer
        jog.set_state(0.30, True, False, [], 10.2 + i * 0.01, 1.0)
        jog.grab()
    assert jog._static_key == key


# ---- deck widget / window ---------------------------------------------------------------------
def test_deck_refresh_leaves_unchanged_toggles_alone(qapp):
    state = Mixer(["1"]).decks["1"].snapshot()
    dw = DeckWidget("A")
    dw.refresh(state, motion=False)
    calls_k, calls_q = _count_updates(dw.keylock_toggle), _count_updates(dw.quantize_toggle)
    dw.refresh(state, motion=False)
    dw.refresh(state, motion=False)
    assert calls_k == [] and calls_q == []


def test_four_decks_alternate_jog_updates_but_two_decks_do_not(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    window._motion_timer.stop()
    window._ui_timer.stop()
    window.show()
    seen = {d: 0 for d in "1234"}
    for d, dw in window.deck_widgets.items():
        real = dw.refresh_motion

        def counted(*a, _d=d, _real=real, **k):
            seen[_d] += 1
            return _real(*a, **k)
        dw.refresh_motion = counted
    window._set_deck_count(4)
    for _ in range(8):
        window._refresh_motion()
    assert all(n == 4 for n in seen.values())                           # each platter every other frame
    window._set_deck_count(2)
    seen.update({d: 0 for d in "1234"})
    for _ in range(8):
        window._refresh_motion()
    assert seen["1"] == 8 and seen["2"] == 8 and seen["3"] == 0         # two decks stay at full rate
    window.close()
    window.controller_manager.stop()
    window.usb_watcher.stop()
    window.audio_engine.close()
    window.library.close_all()


def test_jog_partial_repaint_region_covers_everything_that_turns(qtbot):
    """Whatever differs between two platter angles must lie inside the region update()
    is asked to repaint, otherwise partial repaints would leave stale pixels behind."""
    jog = JogWheel()
    qtbot.addWidget(jog)
    jog.resize(190, 170)
    jog.show()

    def render(pos):
        jog.position_sec = pos
        img = jog.grab().toImage().convertToFormat(QImage.Format_RGB32)
        return np.frombuffer(img.constBits(), np.uint8).reshape(img.height(), img.width(), 4).astype(int)

    for pos_a, pos_b in ((10.0, 10.05), (3.3, 4.7), (0.0, 0.9), (20.0, 20.02)):
        a, b = render(pos_a), render(pos_b)
        region = jog._platter_region(jog._angle_for(pos_a)).united(jog._platter_region(jog._angle_for(pos_b)))
        diff = np.argwhere(np.abs(a - b).max(axis=2) > 0)
        assert len(diff) > 0
        for y, x in diff:
            assert region.contains(__import__("PySide6.QtCore", fromlist=["QPoint"]).QPoint(int(x), int(y)))


def test_jog_resize_forces_a_full_repaint_next(qtbot):
    jog = JogWheel()
    qtbot.addWidget(jog)
    jog.resize(180, 180)
    jog.show()
    jog.grab()
    jog.set_state(0.30, True, False, [], 10.0, 1.0)
    jog.resize(150, 150)
    jog.grab()
    calls = _count_updates(jog)
    jog.set_state(0.30, True, False, [], 10.2, 1.0)
    assert calls == [()]                           # the old region is meaningless after a resize


def test_chunk_delivery_runs_on_the_gui_thread(qtbot):
    import threading
    seen = []

    class _Job:
        def owner(self):
            return self

        def _chunk_arrived(self, job, img):
            seen.append(threading.current_thread() is threading.main_thread())

    r = ww.chunk_renderer()
    job = _Job()
    t = threading.Thread(target=lambda: r.finished.emit(job, None))
    t.start()
    t.join()
    qtbot.waitUntil(lambda: bool(seen), timeout=2000)
    assert seen == [True]
