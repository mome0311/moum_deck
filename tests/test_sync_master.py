"""Auto sync master (Traktor style): the longest-playing deck leads; synced decks follow it."""
import numpy as np
import pytest

from moum_deck.audio.analysis import BeatGrid
from moum_deck.audio.decode import LoadedTrack
from moum_deck.audio.engine import Mixer

SR = 44100


def _track(seconds=30.0) -> LoadedTrack:
    n = int(SR * seconds)
    sig = (0.2 * np.sin(2 * np.pi * 220 * np.arange(n) / SR)).astype("float32")
    return LoadedTrack(samples=np.column_stack([sig, sig]), samplerate=SR, duration_sec=seconds, path="x")


def _load(mixer, deck_id, bpm):
    mixer.decks[deck_id].load(_track(), beat_grid=BeatGrid(bpm=bpm, first_beat_sec=0.0, beat_period_sec=60.0 / bpm))
    return mixer.decks[deck_id]


def _mixer():
    return Mixer(["1", "2", "3", "4"])


def test_master_is_the_longest_playing_deck():
    m = _mixer()
    a, b, c = _load(m, "1", 120), _load(m, "2", 126), _load(m, "3", 130)
    assert m.sync_master_id() == "1"                 # nobody playing: loaded first
    c.play()
    b.play()
    a.play()
    assert m.sync_master_id() == "3"                 # first one playing
    c.pause()
    assert m.sync_master_id() == "2"                 # hands over on stop
    c.play()                                         # restarted: now the newest
    assert m.sync_master_id() == "2"


def test_nobody_playing_first_loaded_leads_and_reload_hands_over():
    m = _mixer()
    a, b = _load(m, "1", 120), _load(m, "2", 126)
    assert m.sync_master_id() == "1"
    _load(m, "1", 128)                               # new track on the master
    assert m.sync_master_id() == "2"
    m.decks["2"].unload()                            # ejected
    assert m.sync_master_id() == "1"
    m.decks["1"].unload()
    assert m.sync_master_id() is None


def test_master_hands_over_when_it_gets_a_new_track_while_others_play():
    m = _mixer()
    a, b = _load(m, "1", 120), _load(m, "2", 126)
    a.play()
    b.play()
    assert m.sync_master_id() == "1"
    _load(m, "1", 100)                               # loading stops deck 1
    assert not a.playing
    assert m.sync_master_id() == "2"


def test_sync_follows_master_and_retargets_on_handover():
    m = _mixer()
    a, b, c = _load(m, "1", 120), _load(m, "2", 126), _load(m, "3", 130)
    a.play()
    b.play()
    assert m.sync_deck("3") is True                  # c follows the master a (c is not playing: tempo only)
    assert c.synced and c.effective_bpm == pytest.approx(120.0, abs=0.01)
    assert m.snapshot("3").sync_master == "1"
    a.pause()                                        # master stops -> b leads, c re-targets
    m.tick(256)
    assert c.sync_master == "2"
    assert c.effective_bpm == pytest.approx(126.0, abs=0.01)
    b.set_tempo_percent(0.5)                         # master's tempo moves -> c follows live
    b.synced = False
    m.tick(256)
    assert c.effective_bpm == pytest.approx(b.effective_bpm, abs=0.01)
    assert m.snapshot("3").sync_master == "2"


def test_a_deck_never_follows_itself():
    m = _mixer()
    a, b = _load(m, "1", 120), _load(m, "2", 126)
    b.play()
    b.set_tempo_percent(0.3)
    a.play()                                         # a is the newer one: b stays master
    assert m.sync_deck("2")                          # SYNC on the master hands mastership to a
    # b was the only reason for mastership; pressing SYNC on it steps it back behind a
    assert m.sync_master_id() == "1"
    assert b.sync_master == "1"
    a.pause()                                        # a stops: b is the only one playing -> it leads itself
    m.tick(256)
    assert m.sync_master_id() == "2"
    assert b.synced and b.sync_master is None
    assert b.effective_bpm == pytest.approx(120.0, abs=0.01)   # keeps the synced tempo, no jump
    assert m.snapshot("2").sync_master is None and not m.snapshot("2").is_sync_master   # nobody follows it


def test_sync_on_the_only_playing_deck_keeps_its_tempo():
    m = _mixer()
    a, b = _load(m, "1", 120), _load(m, "2", 126)
    a.play()
    assert m.sync_deck("1")
    assert a.synced and a.effective_bpm == pytest.approx(120.0)
    assert not m.snapshot("1").is_sync_master and m.snapshot("1").sync_master is None   # alone: no MASTER badge
    assert not m.snapshot("2").is_sync_master


def test_snapshot_exposes_master():
    m = _mixer()
    a, b = _load(m, "1", 120), _load(m, "2", 126)
    a.play()
    assert not m.snapshot("1").is_sync_master        # nobody synced: no badge
    b.play()
    assert m.sync_deck("2")
    s1, s2 = m.snapshot("1"), m.snapshot("2")
    assert s1.is_sync_master and s1.sync_master is None
    assert not s2.is_sync_master and s2.sync_master == "1"
    b.set_tempo_percent(0.1)                         # by hand: no longer synced
    assert m.snapshot("2").sync_master is None


def test_deck_widget_shows_master_and_sync_target(qtbot):
    from moum_deck.audio.deck import DeckState
    from moum_deck.ui.deck_widget import DeckWidget

    for variant in ("column", "column_compact", "row", "row_compact"):
        dw = DeckWidget("B", variant=variant)
        qtbot.addWidget(dw)
        dw.sync_color_for = lambda d: "#ff6a1a"
        dw.refresh(DeckState(loaded=True, synced=True, sync_master="1"), motion=False)
        assert dw.sync_tag.text() == "SYNC → A" and not dw.sync_tag.isHidden()
        assert "#ff6a1a" in dw.sync_tag.styleSheet()
        dw.refresh(DeckState(loaded=True, synced=True, is_sync_master=True), motion=False)
        assert dw.sync_tag.text() == "MASTER"
        dw.refresh(DeckState(loaded=True), motion=False)
        assert dw.sync_tag.isHidden()


def test_sync_button_toggles_and_the_led_state_follows():
    """Pressing SYNC on a synced deck turns sync OFF (it used to just re-sync, so the SYNC
    LED stayed lit until the tempo fader was moved)."""
    from moum_deck.controllers.actions import Action
    from moum_deck.controllers.led_state import compute_deck_led_state
    from moum_deck.controllers.session import ControllerSession
    m = _mixer()
    a, b = _load(m, "1", 128.0), _load(m, "2", 124.0)
    a.play()
    b.play()
    assert m.toggle_sync("2") is True and b.synced
    assert compute_deck_led_state(b, Action.PAD_MODE_HOTCUE).synced is True
    assert m.toggle_sync("2") is False and not b.synced and b.sync_master is None
    assert compute_deck_led_state(b, Action.PAD_MODE_HOTCUE).synced is False
    # the controller's SYNC button toggles the same way
    from moum_deck.controllers.actions import ControllerEvent
    session = ControllerSession("c", m, ("1", "2"))
    session.handle(ControllerEvent(1, Action.SYNC, 0.0))
    assert b.synced
    session.handle(ControllerEvent(1, Action.SYNC, 0.0))
    assert not b.synced
