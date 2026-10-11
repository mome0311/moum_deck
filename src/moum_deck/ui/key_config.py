"""Keyboard shortcuts ("key config"): lets the app be played/tested without a
controller attached, and lets the user rebind keys via the Edit menu.

Deliberately reuses the same action vocabulary a controller driver would trigger
(play/pause, cue, sync, keylock, hot cues) rather than inventing a parallel system -
`ACTION_HANDLERS` in main_window.py is the single place that knows how to actually
perform each one.
"""
from __future__ import annotations

# key text (as Qt's QKeySequence renders it, e.g. "Q", "Ctrl+1") -> "deck_id:action"
DEFAULT_BINDINGS: dict[str, str] = {
    "Q": "1:play_pause", "A": "1:cue", "1": "1:hotcue_1", "2": "1:hotcue_2",
    "3": "1:hotcue_3", "4": "1:hotcue_4",
    "W": "2:play_pause", "S": "2:cue", "5": "2:hotcue_1", "6": "2:hotcue_2",
    "7": "2:hotcue_3", "8": "2:hotcue_4",
    "E": "3:play_pause", "D": "3:cue",
    "R": "4:play_pause", "F": "4:cue",
}

ACTION_LABELS: dict[str, str] = {
    "play_pause": "Play / Pause",
    "cue": "Cue",
    "sync": "Sync",
    "keylock_toggle": "Key Lock",
    "hotcue_1": "Hot Cue 1",
    "hotcue_2": "Hot Cue 2",
    "hotcue_3": "Hot Cue 3",
    "hotcue_4": "Hot Cue 4",
}

DECK_LABELS = {"1": "A", "2": "B", "3": "C", "4": "D"}

DECKS = ["1", "2", "3", "4"]
ALL_TARGETS = [f"{deck}:{action}" for deck in DECKS for action in ACTION_LABELS]


def binding_description(binding: str) -> str:
    """'1:play_pause' -> 'Deck A: Play / Pause' (in the UI language)."""
    from .i18n import tr
    deck_id, _, action = binding.partition(":")
    deck_label = DECK_LABELS.get(deck_id, deck_id)
    action_label = tr(ACTION_LABELS[action]) if action in ACTION_LABELS else action
    return tr("Deck {deck}: {action}", deck=deck_label, action=action_label)
