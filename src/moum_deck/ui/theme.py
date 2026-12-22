"""Visual design tokens - v4 handoff (`design_handoff_moum_deck_v4/README.md`, "Design
Tokens"): warm beige ground, rounded tiles, black controls. Only elements that say
*which controller* carry colour (S2 MK3 orange, DDJ-400 blue); every button / chip /
segment / pad is greyscale (on = ink fill + paper text, off = raised fill + ink text).

Two palettes: "light" (the paper look above) and "dark" (warm charcoal, low-glare cream
text, for dim clubs). Every module reads colours as `theme.NAME` at build / paint time;
`apply(name)` swaps the module-level tokens and `ui/theme_apply.py` re-colours the live
widgets (stylesheets, stored colours, cached pixmaps). The roles are the same in both
palettes (PAPER = pads / list surface and the text on an "on" fill, INK = text and the
"on" fill), only the values differ - in dark, surfaces rise TILE < PAPER < RAISED.

Font: Inter Tight (SIL OFL 1.1), bundled in `ui/fonts/` so the app stays fully offline.
Falls back to the platform sans-serif if the files can't be loaded.
"""
from __future__ import annotations

import re
from pathlib import Path

# ---- palettes (README "Colors" are the light values) -----------------------------------------
LIGHT = {
    "GROUND": "#d4ccc3",   # screen background
    "TILE": "#c9c0b6",     # deck / mixer / waveform strip / sidebar / detail panel tiles
    "RAISED": "#e3ddd5",   # off chips / round buttons, tags, selected rows
    "PAPER": "#f8f6f2",    # pads, library list, white tiles, text on "on" state
    "WELL": "#b9afa4",     # segment groove, fader groove, meter groove, hover ring
    "GROOVE": "#a3998e",   # dotted borders, fader centre line, unassigned-pad dashes
    "INK": "#141312",      # text, knobs, fader caps, "on" fill
    "MUTE": "#5d564e",     # small labels / secondary text
    "SOFT": "#857c72",     # second line of the two-line headings, disabled text
    "S2": "#ff6a1a",       # Traktor Kontrol S2 MK3 identity
    "DDJ": "#2f6bff",      # Pioneer DDJ-400 / DDJ-FLX4 identity, also "track ending" warning
    "PAGE": "#e8e5e1",
    "PLATTER": "#141312",       # jog platter (stays dark in the dark palette too)
    "PLATTER_MARK": "#f8f6f2",  # jog registration line
    "ON_ACCENT": "#ffffff",     # text on an identity-coloured badge
    "LOOP": "#17a34a",          # an active loop: fills / region overlay (Traktor green)
    "LOOP_TEXT": "#0b7a35",     # the same green as text on a tile
    "LOOP_ON_TEXT": "#ffffff",  # text on a LOOP fill
    "METER_HOT": "#f08a00",     # level meter: hot zone (about -6..-1 dBFS)
    "METER_CLIP": "#e5322d",    # level meter: clip zone (above about -1 dBFS) / peak
    "CAUTION_TEXT": "#b3500b",  # a caution written on a tile (something does not work)
    "WAVE_LOW": "#26344d",      # kick / bass: ink navy, the widest layer at the back
    "WAVE_MID": "#cf7449",      # vocals / snares / synths: terracotta, in front of the low body
    "WAVE_HIGH": "#f7eadb",     # hi-hats / air: unbleached cream core, in front
    "EQ_HI": "#1f5fe0",         # mixer knob rings: HI / MID / LOW / FILTER each have a colour
    "EQ_MID": "#168a55",
    "EQ_LOW": "#cc5410",
    "EQ_FILTER": "#a67c00",
}
DARK = {
    "GROUND": "#171410",
    "TILE": "#221e1a",
    "RAISED": "#3a342e",
    "PAPER": "#2d2823",
    "WELL": "#12100e",
    "GROOVE": "#5c5349",
    "INK": "#ebe4d8",
    "MUTE": "#aaa196",
    "SOFT": "#8a8176",
    "S2": "#ff6a1a",
    "DDJ": "#3d78ff",
    "PAGE": "#1d1a16",
    "PLATTER": "#0d0c0b",
    "PLATTER_MARK": "#ebe4d8",
    "ON_ACCENT": "#ffffff",
    "LOOP": "#2fcf75",
    "LOOP_TEXT": "#4de28b",
    "LOOP_ON_TEXT": "#062312",
    "METER_HOT": "#ff9d1f",
    "METER_CLIP": "#ff4a42",
    "CAUTION_TEXT": "#ffae4d",
    "WAVE_LOW": "#3f68b8",
    "WAVE_MID": "#e0885a",
    "WAVE_HIGH": "#efe0cc",
    "EQ_HI": "#7fb2ff",         # mixer knob rings: HI / MID / LOW / FILTER each have a colour
    "EQ_MID": "#8fe0a8",
    "EQ_LOW": "#ff9d5c",
    "EQ_FILTER": "#f2c300",
}
# cue colours stay vivid; only the last ("black") one follows the ink
LIGHT_CUE = ["#ff6a1a", "#2f6bff", "#f2c300", "#e8453c", "#2bb673", "#8a5cf6", "#141312", "#ff9ec2"]
DARK_CUE = ["#ff6a1a", "#3d78ff", "#f2c300", "#ff5a4f", "#2bb673", "#9b72ff", "#ebe4d8", "#ff9ec2"]
LIGHT_SHEEN, DARK_SHEEN = 0.28, 0.2    # each band lightens this much from the centre line to its edge
PALETTES = {"light": (LIGHT, LIGHT_CUE, LIGHT_SHEEN), "dark": (DARK, DARK_CUE, DARK_SHEEN)}
THEME_NAMES = ("light", "dark")
DEFAULT_THEME = "light"
ART_COLORS = ["#e9b949", "#9aa7b0", "#d9764a", "#6f7f73", "#b9a38c", "#3d4a5c"]   # cover placeholders

# ---- deck/slot helpers ----------------------------------------------------------------
DECK_LETTERS = {"1": "A", "2": "B", "3": "C", "4": "D"}
DECK_SLOT_KEY = {"1": "slot1", "2": "slot1", "3": "slot2", "4": "slot2"}

_name = DEFAULT_THEME
_listeners: list = []   # callables run after every apply(): modules that derive colours at import


def on_apply(fn):
    """Register `fn()` to run after each `apply()` (and once now): for modules that
    precompute values from the tokens (waveform pixel colours)."""
    _listeners.append(fn)
    return fn


def current_name() -> str:
    return _name


def normalize(name) -> str:
    return name if name in PALETTES else DEFAULT_THEME


def apply(name: str) -> str:
    """Make `name` the active palette: rebinds every module-level token (GROUND, INK,
    CUE_COLORS, STYLESHEET, ...). Widgets already on screen keep their old colours until
    `ui.theme_apply.switch_theme` re-colours them - call that instead from the UI."""
    global _name, STYLESHEET, SLOT_COLOR, NEUTRAL, ACCENT, ACCENT2, WARNING, CUE_COLORS, WAVE_SHEEN
    name = normalize(name)
    _name = name
    tokens, cues, sheen = PALETTES[name]
    g = globals()
    g.update(tokens)
    CUE_COLORS = list(cues)
    WAVE_SHEEN = sheen
    WARNING = tokens["DDJ"]
    # Fallback identity colour by slot, for controllers that are neither of the two named
    # models (any MIDI/HID controller can occupy a slot).
    SLOT_COLOR = {"slot1": tokens["S2"], "slot2": tokens["DDJ"]}
    # backwards-compatible aliases (older widgets / dialogs)
    g["BG"], g["SURFACE"], g["TEXT"], g["DIVIDER"] = g["GROUND"], g["TILE"], g["INK"], g["WELL"]
    NEUTRAL = {100: g["PAPER"], 200: g["RAISED"], 300: g["RAISED"], 400: g["WELL"], 500: g["GROOVE"],
               600: g["SOFT"], 700: g["MUTE"], 800: g["INK"], 900: g["INK"]}
    ACCENT = {k: g["S2"] for k in range(100, 1000, 100)}
    ACCENT2 = {k: g["DDJ"] for k in range(100, 1000, 100)}
    STYLESHEET = build_stylesheet()
    for fn in _listeners:
        fn()
    return name


# ---- recolouring helpers (used by ui/theme_apply.py) -------------------------------------
# Tokens only read at paint time are left out: they may share a hex with another token
# (PLATTER == INK in light) and must not take part in the old -> new colour map.
_PAINT_ONLY = {"PLATTER", "PLATTER_MARK", "ON_ACCENT"}
_HEX = re.compile(r"#[0-9a-fA-F]{6}\b")


def color_map(src: str, dst: str) -> dict[str, str]:
    """Lower-case hex of every `src` palette colour -> the matching `dst` one (only those
    that differ). Colours stored in stylesheets / widget attributes are re-coloured through it."""
    s_tokens, s_cues, _ = PALETTES[normalize(src)]
    d_tokens, d_cues, _ = PALETTES[normalize(dst)]
    out: dict[str, str] = {}
    pairs = [(s_tokens[k], d_tokens[k]) for k in s_tokens if k not in _PAINT_ONLY]
    pairs += list(zip(s_cues, d_cues))
    for a, b in pairs:
        a, b = a.lower(), b.lower()
        if a != b:
            out.setdefault(a, b)
    return out


def remap_text(text: str, mapping: dict[str, str]) -> str:
    """`text` (a stylesheet) with every mapped hex colour swapped."""
    return _HEX.sub(lambda m: mapping.get(m.group(0).lower(), m.group(0)), text)


def cue_color(color: str | None) -> str:
    """Display colour for a stored hot-cue colour: a cue saved under either palette shows in
    the current palette's version of that cue colour (identical except the "black" one,
    which follows the ink, and the blue / violet / red tuned for dark)."""
    if not color:
        return CUE_COLORS[0]
    low = color.lower()
    for cues in (LIGHT_CUE, DARK_CUE):
        for i, c in enumerate(cues):
            if c.lower() == low:
                return CUE_COLORS[i]
    return color


def controller_color(label: str | None, slot_key: str | None = None) -> str:
    """Identity colour for a connected controller: by model when recognisable, else by
    the slot it occupies. Not-connected is GROOVE (header dot) - callers decide that."""
    text = (label or "").lower()
    if "s2" in text or "traktor" in text:
        return S2
    if "ddj" in text or "pioneer" in text:
        return DDJ
    return SLOT_COLOR.get(slot_key or "", GROOVE)


def short_controller_name(label: str | None) -> str:
    """'Traktor Kontrol S2 MK3' -> 'S2 MK3', 'DDJ-400 MIDI 1' -> 'DDJ-400' (header /
    ctrlLine / mixer "Out ·" text in the mockup uses the short model names)."""
    text = (label or "").strip()
    low = text.lower()
    if "s2" in low and "mk3" in low:
        return "S2 MK3"
    if "ddj-400" in low or "ddj400" in low:
        return "DDJ-400"
    if "ddj" in low and "flx4" in low:
        return "DDJ-FLX4"
    return text[:22]


# ---- fonts ------------------------------------------------------------------------------
FONT_DIR = Path(__file__).with_name("fonts")
FONT_FAMILY = "Inter Tight"
# Inter Tight has no Japanese glyphs: titles/artists in Japanese fall back to these
# (first one installed wins; Windows / macOS / Linux).
CJK_FALLBACKS = ["Yu Gothic UI", "Meiryo UI", "Meiryo", "Hiragino Sans", "Hiragino Kaku Gothic ProN",
                 "Noto Sans CJK JP", "Noto Sans JP", "MS Gothic"]
_font_family_loaded: str | None = None


def load_fonts() -> str:
    """Register the bundled Inter Tight weights with Qt (idempotent). Needs a
    QGuiApplication. Returns the family name to use."""
    global _font_family_loaded
    if _font_family_loaded is not None:
        return _font_family_loaded
    from PySide6.QtGui import QFontDatabase

    family = ""
    for path in sorted(FONT_DIR.glob("InterTight-*.ttf")):
        font_id = QFontDatabase.addApplicationFont(str(path))
        if font_id >= 0 and not family:
            families = QFontDatabase.applicationFontFamilies(font_id)
            family = families[0] if families else ""
    _font_family_loaded = family or "Segoe UI, Helvetica Neue, Arial"
    from PySide6.QtGui import QFont, QGuiApplication

    if QGuiApplication.instance() is not None:
        default = QFont(_font_family_loaded.split(",")[0].strip())
        default.setFamilies([default.family(), *CJK_FALLBACKS])
        default.setPixelSize(13)
        default.setWeight(QFont.Weight(500))
        QGuiApplication.setFont(default)
    return _font_family_loaded


def font(px: int, weight: int = 500):
    """QFont at a pixel size with a CSS-style numeric weight (400..800)."""
    from PySide6.QtGui import QFont

    f = QFont(load_fonts().split(",")[0].strip())
    f.setFamilies([f.family(), *CJK_FALLBACKS])
    f.setPixelSize(max(1, int(px)))
    f.setWeight(QFont.Weight(weight))
    f.setHintingPreference(QFont.PreferNoHinting)
    return f


def css_font(px: int, weight: int = 500) -> str:
    return f"font-size:{px}px; font-weight:{weight};"


# ---- stylesheet for stock Qt widgets (menus, inputs, tables, dialogs) ----------------------
_SVGS = {
    "chevron": '<svg xmlns="http://www.w3.org/2000/svg" width="12" height="8" viewBox="0 0 12 8"><path d="M1.5 1.5 6 6l4.5-4.5" '
               'fill="none" stroke="{c}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    "check": '<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 12 12"><path d="M2.5 6.3l2.4 2.4 4.6-5" '
             'fill="none" stroke="{c}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
}


def _icon_url(kind: str, color: str) -> str:
    """Path of a small SVG (written once to the app-data folder) for a stylesheet `image:url()`;
    "" when it cannot be written (the rule is then left out and Qt draws its own arrow / tick).
    Not a fixed name in the temp folder: on a shared temp dir another user could plant it."""
    try:
        from ..library.paths import app_data_dir
        folder = app_data_dir() / "ui_icons"
        folder.mkdir(exist_ok=True)
        f = folder / f"{kind}_{color.lstrip('#').lower()}.svg"
        if not f.exists():
            f.write_text(_SVGS[kind].format(c=color), encoding="utf-8")
        return f.as_posix()
    except OSError:
        return ""


def build_stylesheet() -> str:
    g = globals()
    chev, tick = _icon_url("chevron", g["MUTE"]), _icon_url("check", g["PAPER"])
    return _STYLESHEET_TEMPLATE.format(
        FONT_FAMILY=FONT_FAMILY,
        CHEVRON_RULE=f'QComboBox::down-arrow {{ image:url("{chev}"); width:12px; height:8px; margin-right:6px; }}' if chev else "",
        CHECK_RULE=f'QCheckBox::indicator:checked {{ image:url("{tick}"); }}' if tick else "",
        **{k: g[k] for k in LIGHT})


_STYLESHEET_TEMPLATE = """
QMainWindow, QDialog {{ background:{GROUND}; }}
QWidget {{ color:{INK}; }}
QLineEdit, QComboBox, QMenu, QMenuBar, QTableView, QToolTip, QPushButton, QCheckBox, QRadioButton, QMessageBox QLabel {{
    font-family:"{FONT_FAMILY}", "Yu Gothic UI", "Meiryo", "Hiragino Sans", "Noto Sans CJK JP"; font-size:13px; font-weight:500; }}
QMenuBar {{ background:{GROUND}; color:{INK}; }}
QMenuBar::item:selected {{ background:{RAISED}; border-radius:6px; }}
QMenu {{ background:{PAPER}; color:{INK}; border:1px solid {WELL}; border-radius:10px; padding:6px; }}
QMenu::item {{ padding:6px 18px; border-radius:6px; }}
QMenu::item:selected {{ background:{RAISED}; }}
QMenu::item:disabled {{ color:{SOFT}; }}
QMenu::separator {{ height:1px; background:{WELL}; margin:4px 8px; }}
QLineEdit {{ background:{PAPER}; border:none; border-radius:17px; padding:7px 14px; selection-background-color:{INK}; selection-color:{PAPER}; }}
QComboBox {{ background:{PAPER}; border:none; border-radius:15px; padding:6px 14px; min-height:18px; }}
QComboBox::drop-down {{ border:none; width:22px; }}
QComboBox QAbstractItemView {{ background:{PAPER}; border:1px solid {WELL}; selection-background-color:{RAISED}; selection-color:{INK}; outline:0; }}
QPushButton {{ background:{RAISED}; color:{INK}; border:none; border-radius:15px; padding:6px 16px; font-weight:700; }}
QPushButton:hover {{ background:{PAPER}; }}
QPushButton:checked {{ background:{INK}; color:{PAPER}; }}
QPushButton:disabled {{ color:{SOFT}; }}
QPushButton:focus {{ outline:none; }}
QPushButton:disabled {{ background:{RAISED}; }}
QCheckBox, QRadioButton {{ spacing:8px; }}
QCheckBox::indicator {{ width:16px; height:16px; border-radius:5px; border:2px solid {GROOVE}; background:{PAPER}; }}
QCheckBox::indicator:hover {{ border-color:{MUTE}; }}
QCheckBox::indicator:checked {{ background:{INK}; border-color:{INK}; }}
{CHECK_RULE}
QRadioButton::indicator {{ width:16px; height:16px; border-radius:9px; border:2px solid {GROOVE}; background:{PAPER}; }}
QRadioButton::indicator:checked {{ background:{INK}; border-color:{INK}; }}
QLineEdit:focus, QComboBox:focus {{ border:2px solid {INK}; padding:5px 12px; }}
{CHEVRON_RULE}
QToolTip {{ background:{INK}; color:{PAPER}; border:1px solid {INK}; padding:4px 8px; }}
QTableView {{ background:{PAPER}; border:none; outline:0; selection-background-color:{RAISED}; selection-color:{INK}; }}
QHeaderView::section {{ background:{PAPER}; color:{MUTE}; border:none; padding:4px 10px; font-size:11px; font-weight:700; }}
QListWidget {{ background:transparent; border:none; outline:0; }}
QScrollBar:vertical {{ background:transparent; width:10px; margin:2px; }}
QScrollBar::handle:vertical {{ background:{WELL}; border-radius:3px; min-height:30px; }}
QScrollBar:horizontal {{ background:transparent; height:10px; margin:2px; }}
QScrollBar::handle:horizontal {{ background:{WELL}; border-radius:3px; min-width:30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width:0; height:0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background:transparent; }}
QGroupBox {{ border:none; background:{TILE}; border-radius:16px; margin-top:22px; padding:12px; font-weight:800; }}
QGroupBox::title {{ subcontrol-origin:margin; left:4px; padding:0 4px; }}
QStatusBar {{ background:{GROUND}; color:{MUTE}; }}
QSplitter::handle {{ background:transparent; }}
QMessageBox {{ background:{GROUND}; }}
QMessageBox QLabel, QInputDialog QLabel {{ color:{INK}; }}
QDialogButtonBox QPushButton, QMessageBox QPushButton {{ min-width:72px; }}
QTextBrowser, QPlainTextEdit, QTextEdit {{ background:{PAPER}; border:none; border-radius:12px; padding:6px; selection-background-color:{INK}; selection-color:{PAPER}; }}
QSpinBox, QDoubleSpinBox {{ background:{PAPER}; border:none; border-radius:15px; padding:5px 12px; }}
QListView, QTreeView {{ background:{PAPER}; border:none; outline:0; selection-background-color:{RAISED}; selection-color:{INK}; }}
QProgressBar {{ background:{RAISED}; border:none; border-radius:5px; height:10px; text-align:center; }}
QProgressBar::chunk {{ background:{INK}; border-radius:5px; }}
"""


def toggle_style(active: bool) -> str:
    """Greyscale pill: on = ink fill + paper text, off = raised fill + ink text."""
    if active:
        return f"background:{INK}; color:{PAPER}; border:none; border-radius:14px; font-weight:700;"
    return f"background:{RAISED}; color:{INK}; border:none; border-radius:14px; font-weight:700;"


apply(DEFAULT_THEME)


def apply_app_stylesheet():
    """Put the stock-widget stylesheet on the QApplication as well, so what has no themed
    parent - tool tips, menu pop-ups, dialogs created without a parent - looks like the app."""
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is not None and app.styleSheet() != STYLESHEET:
        app.setStyleSheet(STYLESHEET)
