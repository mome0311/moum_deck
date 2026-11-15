"""Mix video settings (Qt-free, so config.py can load and save them)."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

FORMATS = {                          # key -> (label, width, height)
    "landscape": ("Landscape 1920x1080", 1920, 1080),
    "portrait": ("Portrait 1080x1920", 1080, 1920),
    "square": ("Square 1080x1080", 1080, 1080),
}
THEMES = ("dark", "light")
COLOR_KEYS = (                       # key -> label: the colours the user may override on top of the theme
    ("ground", "Background"),
    ("card", "Cards (decks)"),
    ("text", "Text"),
    ("mute", "Secondary text"),
    ("accent", "Deck A / B colour"),
    ("accent2", "Deck C / D colour"),
    ("rule", "Lines"),
)
PART_KEYS = ("title", "elapsed", "decks", "setlist", "jacket")    # the parts of the picture the user can move
PART_LABELS = {"title": "Title and logo", "elapsed": "Elapsed time", "decks": "Decks",
               "setlist": "Setlist", "jacket": "Jacket"}
END_CARD_RANGE = (0, 60)             # seconds the finished setlist stays on screen at the end
LOGO_SEC_RANGE = (1, 10)
DISC_STYLES = ("plain", "record", "cd")        # how the spinning jacket is drawn
SPIN_RANGE = (0, 200)                # jacket spin speed in percent of the deck platter (0 = still)


def clean_layout(raw) -> dict:
    """Keep only well-formed numbers for known sizes / parts (anything else in settings.json is dropped)."""
    out: dict = {}
    if not isinstance(raw, dict):
        return out
    for fmt, parts in raw.items():
        if fmt not in FORMATS or not isinstance(parts, dict):
            continue
        for part, vals in parts.items():
            want = 3 if part == "jacket" else 4
            if part not in PART_KEYS or not isinstance(vals, (list, tuple)) or len(vals) != want:
                continue
            if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) < 1e6
                       for v in vals):
                continue
            v = [float(x) for x in vals]
            v[0], v[1] = max(-0.5, min(1.5, v[0])), max(-0.5, min(1.5, v[1]))
            if part == "jacket":
                v[2] = max(0.03, min(1.0, v[2]))
            else:
                v[2], v[3] = max(0.03, min(2.0, v[2])), max(0.03, min(2.0, v[3]))
            out.setdefault(fmt, {})[part] = v
    return out


@dataclass
class MixVideoOptions:
    enabled: bool = False            # record a video together with ● Rec
    fmt: str = "landscape"
    theme: str = "dark"
    title: str = ""                  # headline; empty = the playlist name, else "moum deck"
    playlist_id: int | None = None   # set in advance: it names the mix and the setlist builds up as tracks play
    show_decks: bool = True          # the tracks loaded on the decks (the default view)
    show_artist: bool = True
    show_bpm_key: bool = True
    show_elapsed: bool = True
    show_setlist: bool = True        # played tracks pile up in a list beside the decks
    show_artwork: bool = True        # cover images on the decks and in the setlist
    show_logo: bool = True           # the moum deck logo: in the corner of the picture and as the last screen
    end_card_sec: int = 8            # final setlist card; 0 = none
    custom_logo: str = ""            # the user's own logo: shown for logo_sec before the moum deck logo screen
    logo_sec: int = 3                # each logo screen (own logo, moum deck logo)
    disc_style: str = "plain"        # the jacket as it is, a vinyl record with the cover as its label, or a CD
    spin_speed: int = 50             # how fast the jacket disc turns, % of the deck platter (100 = the same)
    colors: dict = field(default_factory=dict)   # COLOR_KEYS key -> '#rrggbb'; missing = the theme's own colour
    # Moved / resized parts, per picture size: {fmt: {part: [x, y, w, h]}} as fractions of the picture
    # (the jacket is [centre x, centre y, radius as a fraction of the width]). Missing = the default place.
    layout: dict = field(default_factory=dict)

    def size(self) -> tuple[int, int]:
        _label, w, h = FORMATS.get(self.fmt, FORMATS["landscape"])
        return w, h

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data) -> "MixVideoOptions":
        """Tolerant of anything in settings.json: unknown keys / wrong types fall back to defaults."""
        base = cls()
        if not isinstance(data, dict):
            return base

        def flag(key):
            v = data.get(key)
            return v if isinstance(v, bool) else getattr(base, key)

        def whole(v):
            return isinstance(v, int) and not isinstance(v, bool)

        fmt = data.get("fmt")
        theme = data.get("theme")
        title = data.get("title")
        pid = data.get("playlist_id")
        end = data.get("end_card_sec")
        logo = data.get("custom_logo")
        logo_sec = data.get("logo_sec")
        spin = data.get("spin_speed")
        style = data.get("disc_style")
        raw = data.get("colors")
        colors = {k: v.lower() for k, v in raw.items()
                  if k in dict(COLOR_KEYS) and isinstance(v, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", v)
                  } if isinstance(raw, dict) else {}
        return cls(
            enabled=flag("enabled"),
            fmt=fmt if fmt in FORMATS else base.fmt,
            theme=theme if theme in THEMES else base.theme,
            title=title[:120] if isinstance(title, str) else base.title,
            playlist_id=pid if whole(pid) else None,
            show_decks=flag("show_decks"), show_artist=flag("show_artist"),
            show_bpm_key=flag("show_bpm_key"), show_elapsed=flag("show_elapsed"),
            show_setlist=flag("show_setlist"), show_artwork=flag("show_artwork"), show_logo=flag("show_logo"),
            end_card_sec=max(END_CARD_RANGE[0], min(END_CARD_RANGE[1], end)) if whole(end) else base.end_card_sec,
            custom_logo=logo[:1024] if isinstance(logo, str) else "",
            logo_sec=max(LOGO_SEC_RANGE[0], min(LOGO_SEC_RANGE[1], logo_sec)) if whole(logo_sec) else base.logo_sec,
            spin_speed=max(SPIN_RANGE[0], min(SPIN_RANGE[1], spin)) if whole(spin) else base.spin_speed,
            colors=colors,
            disc_style=style if style in DISC_STYLES else base.disc_style,
            layout=clean_layout(data.get("layout")),
        )
