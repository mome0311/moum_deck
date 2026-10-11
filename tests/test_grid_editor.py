"""Beat-grid editor: Deck edit methods, the grid bar in the deck widget (GRID mode only),
dragging the zoom lane, and saving the edits to the library (BeatGridRecord)."""
import numpy as np
import pytest
import soundfile as sf
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from moum_deck.audio.analysis import BeatGrid
from moum_deck.audio.decode import ENGINE_SAMPLERATE, LoadedTrack
from moum_deck.audio.deck import Deck
from moum_deck.library.scanner import scan_folder
from moum_deck.ui.deck_widget import DeckWidget, VARIANTS
from moum_deck.ui.grid_bar import format_readout
from moum_deck.ui.main_window import MainWindow
from moum_deck.ui.waveform_widget import WaveformWidget


def _beat_phase_error(deck: Deck, sec: float) -> float:
    """Distance (s) from `sec` to the nearest beat of the deck's grid."""
    g = deck.beat_grid
    n = round((sec - g.first_beat_sec) / g.beat_period_sec)
    return abs(g.first_beat_sec + n * g.beat_period_sec - sec)


@pytest.fixture
def deck():
    sr = ENGINE_SAMPLERATE
    t = np.arange(int(sr * 20.0)) / sr
    sig = (0.3 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    track = LoadedTrack(samples=np.column_stack([sig, sig]), samplerate=sr, duration_sec=20.0, path="dummy.wav")
    d = Deck("A")
    d.load(track, beat_grid=BeatGrid(bpm=120.0, first_beat_sec=0.1, beat_period_sec=0.5), track_title="T")
    return d


# ---- Deck methods -----------------------------------------------------------------------
def test_set_downbeat_here_puts_a_beat_on_the_playhead_and_keeps_bpm(deck):
    deck._seek_sec(5.337)
    deck.set_downbeat_here()
    assert deck.beat_grid.bpm == 120.0
    assert _beat_phase_error(deck, deck.position_sec) < 1e-6
    # it is a bar line (beat 1): a multiple of 4 beats from the first beat
    bars = (deck.position_sec - deck.beat_grid.first_beat_sec) / (4 * deck.beat_grid.beat_period_sec)
    assert abs(bars - round(bars)) < 1e-6


def test_shift_grid_ms_slides_by_milliseconds(deck):
    deck.shift_grid_ms(12)
    assert deck.beat_grid.first_beat_sec == pytest.approx(0.112)
    deck.shift_grid_ms(-10)
    assert deck.beat_grid.first_beat_sec == pytest.approx(0.102)
    assert deck.beat_grid.bpm == 120.0


def test_shift_before_the_start_wraps_by_whole_bars(deck):
    deck.shift_grid_ms(-150)                 # first beat would be at -0.05
    first = deck.beat_grid.first_beat_sec
    assert 0 <= first < 4 * 0.5
    assert abs((first + 0.05) / 2.0 - round((first + 0.05) / 2.0)) < 1e-9      # a whole number of bars away


@pytest.mark.parametrize("factor", [2.0, 0.5])
def test_scale_bpm_keeps_the_beat_at_the_playhead(deck, factor):
    deck._seek_sec(0.1 + 0.5 * 9)            # exactly on a beat
    here = deck.position_sec
    deck.scale_bpm(factor)
    assert deck.beat_grid.bpm == pytest.approx(120.0 * factor)
    assert deck.beat_grid.beat_period_sec == pytest.approx(0.5 / factor)
    assert _beat_phase_error(deck, here) < 1e-6


def test_scale_bpm_refuses_a_tempo_outside_the_range(deck):
    deck.scale_bpm(10.0)
    assert deck.beat_grid.bpm == 120.0


def test_adjust_bpm_keeps_the_beat_at_the_playhead(deck):
    deck._seek_sec(0.1 + 0.5 * 20)
    here = deck.position_sec
    deck.adjust_bpm(0.1)
    assert deck.beat_grid.bpm == pytest.approx(120.1)
    assert _beat_phase_error(deck, here) < 1e-6


def test_reset_restores_the_analysed_grid_and_undo_takes_back_edits(deck):
    analysed = deck.analysed_grid
    assert analysed is deck.beat_grid and not deck.grid_edited()
    deck.shift_grid_ms(20)
    deck.scale_bpm(2.0)
    assert deck.grid_edited()
    deck.reset_grid()
    assert (deck.beat_grid.bpm, deck.beat_grid.first_beat_sec) == (analysed.bpm, analysed.first_beat_sec)
    assert not deck.grid_edited()
    deck.undo_grid()                          # reset is itself undoable
    assert deck.beat_grid.bpm == 240.0


def test_undo_goes_back_one_edit_at_a_time(deck):
    deck._seek_sec(3.0)
    deck.set_downbeat_here()
    after_set = deck.beat_grid
    deck.scale_bpm(0.5)
    assert deck.can_undo_grid()
    deck.undo_grid()
    assert deck.beat_grid is after_set
    deck.undo_grid()
    assert deck.beat_grid.first_beat_sec == pytest.approx(0.1) and not deck.can_undo_grid()
    deck.undo_grid()                          # nothing left: harmless
    assert deck.beat_grid.bpm == 120.0


def test_a_burst_of_nudges_is_one_undo_step(deck):
    for _ in range(30):                       # a jog turn / lane drag
        deck.nudge_grid(0.001)
    assert deck.beat_grid.first_beat_sec == pytest.approx(0.13)
    deck.undo_grid()
    assert deck.beat_grid.first_beat_sec == pytest.approx(0.1) and not deck.can_undo_grid()


def test_grid_offset_is_measured_against_the_analysed_grid(deck):
    assert deck.grid_offset_ms() == pytest.approx(0.0)
    deck.shift_grid_ms(12)
    assert deck.grid_offset_ms() == pytest.approx(12.0, abs=0.01)
    assert deck.snapshot().grid_offset_ms == pytest.approx(12.0, abs=0.01)
    assert deck.snapshot().grid_edited and deck.snapshot().grid_can_undo


def test_apply_analysed_grid_becomes_the_reset_target(deck):
    deck.shift_grid_ms(30)
    fresh = BeatGrid(bpm=126.0, first_beat_sec=0.2, beat_period_sec=60 / 126)
    deck.apply_analysed_grid(fresh)
    assert deck.beat_grid is fresh and deck.analysed_grid is fresh and not deck.grid_edited()


def test_loading_another_track_forgets_the_undo_history(deck):
    deck.shift_grid_ms(5)
    deck.load(deck.track, beat_grid=BeatGrid(bpm=100.0, first_beat_sec=0.0, beat_period_sec=0.6))
    assert not deck.can_undo_grid() and deck.analysed_grid.bpm == 100.0


def test_edits_without_a_track_do_nothing():
    d = Deck("A")
    d.shift_grid_ms(5)
    d.set_downbeat_here()
    d.scale_bpm(2)
    d.undo_grid()
    d.reset_grid()
    assert d.beat_grid is None


def test_readout_text():
    assert format_readout(128.0, 12.4) == "128.00 BPM · +12 ms"
    assert format_readout(127.5, -3.0) == "127.50 BPM · -3 ms"
    assert format_readout(128.0, 0.2) == "128.00 BPM · 0 ms"
    assert format_readout(0.0, 0.0) == "-- BPM"


# ---- the bar in the deck widget ------------------------------------------------------------
@pytest.mark.parametrize("variant", VARIANTS)
def test_grid_bar_shows_only_in_grid_mode(qtbot, variant):
    dw = DeckWidget("A", variant=variant)
    qtbot.addWidget(dw)
    dw.resize(*{"column": (620, 440), "column_compact": (620, 212), "row": (1400, 272), "row_compact": (1400, 128)}[variant])
    dw.show()
    assert not dw.grid_bar.isVisible()
    assert all(r.isVisible() for r in dw._normal_regions)
    dw.grid_toggle.setChecked(True)
    assert dw.grid_bar.isVisible()
    assert not any(r.isVisible() for r in dw._normal_regions)      # the pads / loop row make room
    dw.set_variant("row" if variant != "row" else "column")        # the bar survives a layout switch
    assert dw.grid_bar.isVisible()
    dw.grid_toggle.setChecked(False)
    assert not dw.grid_bar.isVisible()
    assert all(r.isVisible() for r in dw._normal_regions)


def test_grid_bar_buttons_emit_the_right_requests(qtbot):
    dw = DeckWidget("A")
    qtbot.addWidget(dw)
    dw.show()
    bar = dw.grid_bar
    bar.set_state(128.0, 0.0, True, True, True)
    got = []
    bar.shift_ms.connect(lambda v: got.append(("shift", v)))
    bar.set_downbeat.connect(lambda: got.append(("set",)))
    bar.bpm_step.connect(lambda v: got.append(("bpm", round(v, 3))))
    bar.scale_bpm.connect(lambda v: got.append(("scale", v)))
    bar.undo.connect(lambda: got.append(("undo",)))
    bar.reset.connect(lambda: got.append(("reset",)))
    bar.reanalyse.connect(lambda: got.append(("reanalyse",)))
    for b in bar.shift_buttons:
        b.click()
    for b in (bar.set_button, bar.bpm_minus, bar.bpm_plus, bar.double_button, bar.half_button, bar.undo_button,
              bar.reset_button, bar.reanalyse_button):
        b.click()
    assert got == [("shift", -10.0), ("shift", -1.0), ("shift", 1.0), ("shift", 10.0), ("set",), ("bpm", -0.01),
                   ("bpm", 0.01), ("scale", 2.0), ("scale", 0.5), ("undo",), ("reset",), ("reanalyse",)]


def test_grid_bar_bpm_buttons_step_by_a_tenth_with_shift(qtbot, monkeypatch):
    dw = DeckWidget("A")
    qtbot.addWidget(dw)
    got = []
    dw.grid_bar.set_state(128.0, 0.0, False, False, True)
    dw.grid_bar.bpm_step.connect(got.append)
    monkeypatch.setattr(QApplication, "keyboardModifiers", staticmethod(lambda: Qt.ShiftModifier))
    dw.grid_bar.bpm_plus.click()
    dw.grid_bar.bpm_minus.click()
    assert got == [pytest.approx(0.1), pytest.approx(-0.1)]


def test_grid_bar_state_enables_undo_and_reset_only_when_useful(qtbot):
    dw = DeckWidget("A")
    qtbot.addWidget(dw)
    bar = dw.grid_bar
    bar.set_state(128.0, 0.0, False, False, True)
    assert not bar.undo_button.isEnabled() and not bar.reset_button.isEnabled() and bar.set_button.isEnabled()
    bar.set_state(128.0, 5.0, True, True, True)
    assert bar.undo_button.isEnabled() and bar.reset_button.isEnabled()
    assert bar.readout.text() == "128.00 BPM · +5 ms"
    bar.set_state(0.0, 0.0, False, False, False)
    assert not bar.set_button.isEnabled()


# ---- waveform lane drag ----------------------------------------------------------------------
def _mouse(kind, x, mods=Qt.NoModifier, button=Qt.LeftButton):
    return QMouseEvent(kind, QPointF(x, 20), QPointF(x, 20), button, button, mods)


def _lane(qtbot):
    wf = WaveformWidget(zoomed=True)
    qtbot.addWidget(wf)
    wf.resize(400, 80)
    wf.set_playback_state(1.0, [i * 0.5 for i in range(40)], [])
    return wf


def test_lane_drag_slides_the_grid_only_in_grid_mode(qtbot):
    wf = _lane(qtbot)
    slid = []
    wf.grid_dragged.connect(slid.append)
    wf.mousePressEvent(_mouse(QMouseEvent.MouseButtonPress, 100))
    wf.mouseMoveEvent(_mouse(QMouseEvent.MouseMove, 140))
    wf.mouseReleaseEvent(_mouse(QMouseEvent.MouseButtonRelease, 140))
    assert slid == []                                  # normal mode: nothing moves (as before)
    wf.grid_edit = True
    wf.mousePressEvent(_mouse(QMouseEvent.MouseButtonPress, 100))
    wf.mouseMoveEvent(_mouse(QMouseEvent.MouseMove, 140))
    wf.mouseReleaseEvent(_mouse(QMouseEvent.MouseButtonRelease, 140))
    pps = wf._zoom_pps(wf.width())
    assert slid == [pytest.approx(40 / pps)]           # px -> seconds at the lane's zoom, right = later
    slid.clear()
    wf.mousePressEvent(_mouse(QMouseEvent.MouseButtonPress, 100))
    wf.mouseMoveEvent(_mouse(QMouseEvent.MouseMove, 60, Qt.ShiftModifier))
    assert slid == [pytest.approx(-40 / pps * wf.GRID_FINE_FACTOR)]      # Shift = fine


def test_lane_drag_moves_the_deck_grid(qtbot, deck):
    wf = _lane(qtbot)
    wf.grid_dragged.connect(deck.nudge_grid)
    wf.grid_edit = True
    before = deck.beat_grid.first_beat_sec
    wf.mousePressEvent(_mouse(QMouseEvent.MouseButtonPress, 100))
    wf.mouseMoveEvent(_mouse(QMouseEvent.MouseMove, 120))
    assert deck.beat_grid.first_beat_sec != before


def test_grid_mode_lane_paints_numbers_and_strong_lines(qtbot):
    wf = _lane(qtbot)
    wf.peaks = np.full((200, 4), 100, dtype=np.uint8)
    wf.bucket_seconds, wf.duration_sec = 0.1, 20.0
    wf.sync_render = True
    plain = wf.grab().toImage()
    wf.grid_edit = True
    edit = wf.grab().toImage()
    assert plain != edit


# ---- saving edits ----------------------------------------------------------------------------
@pytest.fixture
def window(qtbot, tmp_path):
    root = tmp_path / "music"
    root.mkdir()
    sr = 22050
    n = sr * 12
    sig = np.zeros(n, dtype=np.float32)
    for k in range(int(12 / 0.5)):                      # a 120 BPM click track
        i = int(k * 0.5 * sr)
        sig[i:i + 400] = 0.8 * np.sin(2 * np.pi * 80 * np.arange(400) / sr)
    sf.write(str(root / "clicks.wav"), np.column_stack([sig, sig]), sr)
    w = MainWindow()
    qtbot.addWidget(w)
    store, _ = w.library.stores["local"]
    scan_folder(store, root, store_root=None)
    w._refresh_library_view()
    w.show()
    yield w
    w.close()
    w.controller_manager.stop()
    w.usb_watcher.stop()
    w.audio_engine.close()
    w.library.close_all()


def _load(qtbot, w):
    track = w.library_widget.model.tracks[0]
    w._on_load_to_deck(track, "1")
    deck = w.audio_engine.mixer.decks["1"]
    qtbot.waitUntil(lambda: deck.track is not None and getattr(deck, "_resolved_track", None) is not None, timeout=30000)
    return deck


def _record(w, deck):
    r = deck._resolved_track
    return r.store.get_beatgrid(r.track.id)


def test_grid_edits_are_saved_to_the_library_and_reset_survives_a_reload(qtbot, window):
    w = window
    deck = _load(qtbot, w)
    analysed = BeatGrid(deck.beat_grid.bpm, deck.beat_grid.first_beat_sec, deck.beat_grid.beat_period_sec)
    assert _record(w, deck).analysed_bpm is None

    deck.shift_grid_ms(25)
    w._persist_controller_edits()                        # debounce: first sight of the change, not saved yet
    assert _record(w, deck).first_beat_sec == pytest.approx(analysed.first_beat_sec)
    w._persist_controller_edits(force=True)
    rec = _record(w, deck)
    assert rec.first_beat_sec == pytest.approx(deck.beat_grid.first_beat_sec)
    assert rec.analysed_bpm == pytest.approx(analysed.bpm)
    assert rec.analysed_first_beat_sec == pytest.approx(analysed.first_beat_sec)

    deck.scale_bpm(0.5)
    w._persist_controller_edits(force=True)
    assert _record(w, deck).bpm == pytest.approx(analysed.bpm / 2)
    assert deck._resolved_track.store.get_track(deck._resolved_track.track.id).bpm == pytest.approx(analysed.bpm / 2, abs=0.01) \
        if hasattr(deck._resolved_track.store, "get_track") else True

    # load the same track again: the edited grid is in use, RESET still goes back to the analysed one
    track = w.library_widget.model.tracks[0]
    deck.unload()
    deck = _load(qtbot, w)
    assert deck.beat_grid.bpm == pytest.approx(analysed.bpm / 2)
    assert deck.analysed_grid.bpm == pytest.approx(analysed.bpm)
    deck.reset_grid()
    assert deck.beat_grid.bpm == pytest.approx(analysed.bpm)
    w._persist_controller_edits(force=True)
    rec = _record(w, deck)
    assert rec.bpm == pytest.approx(analysed.bpm) and rec.analysed_bpm is None


def test_grid_save_waits_until_the_edit_settles(qtbot, window, monkeypatch):
    from moum_deck.ui import main_window as mw
    w = window
    deck = _load(qtbot, w)
    first = deck.beat_grid.first_beat_sec
    clock = [100.0]
    monkeypatch.setattr(mw.time, "monotonic", lambda: clock[0])
    writes = []
    store = deck._resolved_track.store
    orig = store.set_beatgrid
    monkeypatch.setattr(store, "set_beatgrid", lambda *a, **k: (writes.append(1), orig(*a, **k))[1])
    for _ in range(20):                                  # a drag: the grid moves every tick
        deck.nudge_grid(0.002)
        clock[0] += 0.1
        w._persist_controller_edits()
    assert writes == []                                  # not every pixel
    clock[0] += 0.6
    w._persist_controller_edits()
    assert len(writes) == 1
    assert _record(w, deck).first_beat_sec != pytest.approx(first)


def test_loading_another_track_saves_a_pending_grid_edit(qtbot, window):
    w = window
    deck = _load(qtbot, w)
    deck.shift_grid_ms(40)
    edited = deck.beat_grid.first_beat_sec
    w._persist_controller_edits()                        # still settling
    w._apply_loaded_track("1", deck.track, BeatGrid(100.0, 0.0, 0.6), {}, None,
                          deck._resolved_track.track, deck._resolved_track, None)
    r = deck._resolved_track
    assert r.store.get_beatgrid(r.track.id).first_beat_sec == pytest.approx(edited)


def test_reanalyse_replaces_the_grid_and_clears_the_edit(qtbot, window):
    w = window
    deck = _load(qtbot, w)
    deck.shift_grid_ms(80)
    w._persist_controller_edits(force=True)
    assert _record(w, deck).analysed_bpm is not None
    w.deck_widgets["1"].grid_bar.reanalyse.emit()
    qtbot.waitUntil(lambda: "1" not in w._reanalysing, timeout=30000)
    assert not deck.grid_edited()
    w._persist_controller_edits(force=True)
    assert _record(w, deck).analysed_bpm is None


def test_deck_widget_bar_is_wired_to_the_deck(qtbot, window):
    w = window
    deck = _load(qtbot, w)
    dw = w.deck_widgets["1"]
    dw.grid_toggle.setChecked(True)
    assert deck.grid_edit is True
    w._refresh_deck_ui()                                 # the 10 Hz tick enables the buttons
    first = deck.beat_grid.first_beat_sec
    dw.grid_bar.shift_buttons[3].click()                 # +10 ms
    assert deck.beat_grid.first_beat_sec == pytest.approx((first + 0.010) % (4 * deck.beat_grid.beat_period_sec))
    w._refresh_deck_ui()
    dw.grid_bar.undo_button.click()
    assert deck.beat_grid.first_beat_sec == pytest.approx(first)
    bpm = deck.beat_grid.bpm
    dw.grid_bar.double_button.click()
    assert deck.beat_grid.bpm == pytest.approx(bpm * 2)
    for lane in (dw.zoom_waveform, w.zoom_waveforms["1"]):
        lane.grid_dragged.emit(0.01)                     # a lane drag reaches the deck
    assert deck.can_undo_grid()
