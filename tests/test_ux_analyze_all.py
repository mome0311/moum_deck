"""UX audit P1-6: ANALYZE ALL sits next to the library search box; one click starts a long,
CPU-heavy job. While a deck is playing (or scratched) it asks first, default No."""
import pytest
from PySide6.QtWidgets import QMessageBox


@pytest.fixture
def window(qapp, monkeypatch):
    from moum_deck.ui.main_window import MainWindow
    w = MainWindow()
    started = []
    monkeypatch.setattr(w, "_start_analysis", lambda gather, force: started.append(force))
    yield w, started
    w.close(); w.controller_manager.stop(); w.usb_watcher.stop(); w.audio_engine.close(); w.library.close_all()


def _asks(monkeypatch, answer):
    asked = []

    def question(parent, title, text, buttons=None, default=None):
        asked.append((text, default))
        return answer
    monkeypatch.setattr(QMessageBox, "question", question)
    return asked


def test_no_question_while_the_decks_are_quiet(window, monkeypatch):
    w, started = window
    asked = _asks(monkeypatch, QMessageBox.No)
    w._on_analyze_all()
    assert asked == [] and started == [False]


@pytest.mark.parametrize("answer, runs", [(QMessageBox.No, False), (QMessageBox.Yes, True)])
def test_asks_first_while_a_deck_is_playing(window, monkeypatch, answer, runs):
    w, started = window
    deck = w.audio_engine.mixer.decks["1"]
    monkeypatch.setattr(type(deck), "playing", property(lambda self: True, lambda self, v: None))
    asked = _asks(monkeypatch, answer)
    w.library_widget.analyze_all_button.click()          # the header button
    assert len(asked) == 1
    assert asked[0][1] == QMessageBox.No                   # the safe answer is the default
    assert started == ([False] if runs else [])


def test_a_scratched_paused_deck_counts_as_playing(window, monkeypatch):
    w, started = window
    w.audio_engine.mixer.decks["2"].scratching = True
    asked = _asks(monkeypatch, QMessageBox.No)
    w._on_analyze_all()
    assert len(asked) == 1 and started == []
