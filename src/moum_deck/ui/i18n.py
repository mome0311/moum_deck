"""UI localisation: English is the source language, Japanese the one translation.

    tr("Scan folder...")                 -> "フォルダーをスキャン..." when the language is "ja"
    tr("Added {n} tracks", n=3)          -> "3曲を追加しました" ({placeholders} filled by str.format)
    trn("{n} track", "{n} tracks", n)    -> English picks the singular/plural; Japanese has no plural

Dictionary based (no Qt Linguist toolchain): the Japanese strings live in `i18n_ja.py`, keyed
by the exact English text. A string with no entry falls back to the English text, so a
missing translation is never an error (`missing()` lists what was asked for but not found).

`tr()` returns a `TrStr` - a plain `str` that remembers its English source and arguments -
so widgets built with it can be re-translated in place when the language changes
(`retranslate_widgets()`); text set at run time is simply produced again by the next refresh.

Hardware labels (CUE, PLAY, SYNC, KEY LOCK, LOOP, FX, ...) are deliberately not wrapped: the
controller prints them in English.

Scope of the Japanese UI: only DESCRIPTIVE text is translated - explanations, help text,
tooltips, instructions, status / progress messages and dialogs. Buttons, menus, headings,
column headers, option names and other short labels stay English, like the hardware and
most DJ software (the user asked for exactly this). `is_descriptive()` decides: a sentence
(ends with . ! ? :, or contains one), five or more words, or one of the short messages in
`_SHORT_MESSAGES`. The dictionary keeps the label translations anyway (unused for now).
"""
from __future__ import annotations

import logging
import re
import sys
from functools import lru_cache

logger = logging.getLogger(__name__)

LANGUAGES = (("en", "English"), ("ja", "日本語"))
DEFAULT_LANGUAGE = "en"

_language = DEFAULT_LANGUAGE
_missing: set[str] = set()
_table: dict[str, str] | None = None


class TrStr(str):
    """A translated string that still knows what it was made from."""
    src: str
    kw: dict

    def __new__(cls, text: str, src: str, kw: dict):
        obj = super().__new__(cls, text)
        obj.src = src
        obj.kw = kw
        return obj


def normalize(code) -> str:
    return code if code in dict(LANGUAGES) else DEFAULT_LANGUAGE


def language() -> str:
    return _language


def set_language(code: str) -> bool:
    """Make `code` the live language. False when it already was (nothing changed)."""
    global _language
    code = normalize(code)
    if code == _language:
        return False
    _language = code
    return True


def system_language() -> str:
    """"ja" when the OS UI language is Japanese, else "en" (used for a first launch)."""
    try:
        from PySide6.QtCore import QLocale
        return "ja" if QLocale.system().language() == QLocale.Language.Japanese else "en"
    except Exception:  # noqa: BLE001 - no Qt: English
        return DEFAULT_LANGUAGE


# short texts that are messages / instructions (translated), not labels (kept English)
_SHORT_MESSAGES = frozenset({
    "Recording saved: {path}", "Recording saved (audio only): {path}", "Writing the recording to disk...",
    "USB drive removed", "Cancelling...",
    "Scanning  counting files...", "Importing  reading library file...", "Reading tags  starting...",
    "Import cancelled: {n} tracks", "Import finished: {n} tracks",
    "Analysis cancelled: {n} analysed", "Analysis finished: {n} analysed", ", {k} failed",
    'Added "{title}" to "{name}"', "No track loaded", "Drop a track here", "Press a key…",
    "No track selected", "Click a row", "No tracks", "Last scanned {when}", "Last scanned: unknown",
    "not found right now", "Not mapped yet", "{n} messages received", "⚠ read error: {err}",
    "Listening…", "Detecting the control… {hint}", "Calibrating…", "Ready to save", "Testing…",
    "Press test passed", "Turn fully left", "Turn fully right", "Leave the jog untouched",
    "No controller found yet", "Playing a short tone…", "Could not play: {exc}",
    "No controller connected", "You're all set", "Have a good set", "None connected yet",
    "Not added yet", "Recording to {path}",
    "Recording saved", "Audio: {path}", "Video: {path}", "Show in Explorer", "Show in Finder",
    "this computer", "the USB drive",   # inserted into a translated sentence
    "{n} beat grids", "hot cues for {n} tracks", "{n} playlists",   # parts of the rekordbox import line
    "rekordbox library (imported earlier)", "Traktor collection (imported earlier)",
})


@lru_cache(maxsize=None)
def is_descriptive(text: str) -> bool:
    """True for explanations / messages (translated), False for labels (kept English)."""
    if text in _SHORT_MESSAGES:
        return True
    core = re.sub(r"\{[^}]*\}", "X", text.strip())
    if core.endswith(("...", "…")):          # "Scan folder..." is a menu item, not a sentence
        core = core.rstrip(".…").rstrip()
    if re.search(r"[.!?:]\s*$", core) or re.search(r"[.!?]\s+[A-Z]", core):
        return True
    return len(re.findall(r"[A-Za-z0-9']+", core)) >= 5


def _ja_text(text: str) -> str | None:
    """The Japanese text for a descriptive `text`; None for labels / missing entries."""
    if not is_descriptive(text):
        return None
    return _ja().get(text)


def _ja() -> dict[str, str]:
    global _table
    if _table is None:
        from .i18n_ja import JA
        _table = JA
    return _table


def translate(text: str) -> str:
    """The text in the live language, placeholders untouched."""
    if _language == "ja":
        out = _ja_text(text)
        if out is None:
            if is_descriptive(text) and text not in _ja():
                _missing.add(text)
            return text
        return out
    return text


_CTRL_SHORTCUT = re.compile(r"\bCtrl\+(Shift\+)?(?=\S)")


def platform_shortcut_text(s: str, platform: str | None = None) -> str:
    """Shortcuts named in help texts as "Ctrl+L" are Cmd+L on macOS (Qt maps the Ctrl of a
    QKeySequence to the Command key there), so show them the Mac way: "⌘L", "⇧⌘D"."""
    if (platform or sys.platform) != "darwin" or "Ctrl+" not in s:
        return s
    return _CTRL_SHORTCUT.sub(lambda m: "⇧⌘" if m.group(1) else "⌘", s)


def tr(text: str, **kw) -> TrStr:
    s = translate(text)
    if kw:
        try:
            s = s.format(**kw)
        except (KeyError, IndexError, ValueError):
            logger.debug("bad placeholders in %r", text)
    return TrStr(platform_shortcut_text(s), text, kw)


def trn(singular: str, plural: str, n: int, **kw) -> TrStr:
    """Singular/plural for English; Japanese uses the plural entry's translation (no plural)."""
    kw = {**kw, "n": n}
    return tr(singular if n == 1 else plural, **kw)


def missing() -> set[str]:
    """English texts that were asked for in Japanese but have no translation."""
    return set(_missing)


def source_of(text) -> tuple[str, dict] | None:
    return (text.src, text.kw) if isinstance(text, TrStr) else None


def tip(widget, text) -> None:
    """setToolTip that can be re-translated later."""
    widget.setToolTip(text)
    if isinstance(text, TrStr):
        widget._tr_tip = (text.src, text.kw)


def _render(pair: tuple[str, dict], lang: str) -> str:
    """The text of `pair` (source, args) in `lang`; arguments that are themselves `tr()`
    texts are rendered in `lang` too."""
    text, kw = pair
    s = (_ja_text(text) or text) if lang == "ja" else text
    if kw:
        args = {k: (_render((v.src, v.kw), lang) if isinstance(v, TrStr) else v) for k, v in kw.items()}
        try:
            s = s.format(**args)
        except (KeyError, IndexError, ValueError):
            pass
    return platform_shortcut_text(s)


def retr(pair: tuple[str, dict]) -> TrStr:
    text, kw = pair
    return TrStr(_render(pair, _language), text, kw)


def retranslate_widgets(old_language: str) -> None:
    """Re-apply the live language to every existing widget built from `tr()` texts: labels,
    buttons / pills, headings, tooltips. A widget whose text was since replaced by something
    else (run-time text) is left alone. Pages that rebuild themselves - Settings, Onboarding,
    Controller Setup - are simply rebuilt by the caller."""
    from PySide6.QtWidgets import QApplication, QWidget

    app = QApplication.instance()
    if app is None:
        return
    for w in list(app.allWidgets()):
        if not isinstance(w, QWidget):     # stale wrapper (PySide6 6.9): see theme_apply.switch_theme
            continue
        pair = getattr(w, "_tr", None)
        if pair is not None and hasattr(w, "text") and hasattr(w, "setText"):
            expected = _render(pair, old_language)
            if getattr(w, "_upper", False):
                expected = expected.upper()
            if w.text() == expected:
                w.setText(retr(pair))
                w.updateGeometry()
        lines = getattr(w, "_tr_lines", None)
        if lines is not None and hasattr(w, "set_lines"):
            cur = (getattr(w, "_l1", ""), getattr(w, "_l2", ""))
            w.set_lines(*[retr(p) if p is not None else c for p, c in zip(lines, cur)])
        tip_pair = getattr(w, "_tr_tip", None)
        if tip_pair is not None and w.toolTip() == _render(tip_pair, old_language):
            w.setToolTip(retr(tip_pair))
        QWidget.update(w)   # not w.update(): see theme_apply.switch_theme (PySide6 6.9 item views)


_qt_translator = None


def apply_qt_translator() -> bool:
    """Qt's own texts (the Yes / No / OK / Cancel buttons of standard message boxes, ...) follow
    the UI language too: load Qt's bundled `qtbase_ja` for Japanese, nothing for English.
    Returns True when a translator is installed. Never raises (a missing file just means
    those few buttons stay English)."""
    global _qt_translator
    try:
        from pathlib import Path

        import PySide6
        from PySide6.QtCore import QCoreApplication, QTranslator

        app = QCoreApplication.instance()
        if app is None:
            return False
        if _qt_translator is not None:
            app.removeTranslator(_qt_translator)
            _qt_translator = None
        if True:
            # standard dialog buttons (OK / Cancel / Yes / No) are buttons: they stay English
            # (the loading code below is kept for when that changes)
            return False
        translator = QTranslator(app)
        folder = Path(PySide6.__file__).parent / "translations"
        if translator.load(str(folder / "qtbase_ja.qm")):
            app.installTranslator(translator)
            _qt_translator = translator
            return True
    except Exception:  # noqa: BLE001
        logger.debug("could not load the Qt translation", exc_info=True)
    return False


def clear_missing() -> None:
    _missing.clear()
