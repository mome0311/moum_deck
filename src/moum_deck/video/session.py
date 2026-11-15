"""What the mix video shows at a given moment (Qt-free).

Time is the recorder's elapsed audio time, so the video can never drift from the sound.
A track joins the setlist once it has been *playing* for PLAY_SECONDS on a deck - a track that
is only cued or auditioned never appears. With a playlist chosen in advance the list starts
empty and fills up in the order the tracks are actually played (not the playlist's order)."""
from __future__ import annotations

from dataclasses import dataclass

PLAY_SECONDS = 30.0
FADER_ON_AIR = 0.02       # above this the channel is audible


@dataclass
class DeckInfo:
    deck_id: str
    letter: str
    loaded: bool = False
    playing: bool = False
    title: str = ""
    artist: str = ""
    bpm: float = 0.0
    key: str = ""
    track_ref: tuple | None = None       # (store key, track id): identifies a track for the setlist
    art_path: str = ""                   # audio file the cover is read from
    cued: bool = False                   # CUE (headphone pre-listen) is on for this deck
    fader: float = 1.0                   # channel volume fader, 0..1
    spin: float = 0.0                    # platter angle in degrees, unwrapped (the jacket turns with it)

    revealed: bool = True                # has this track been on air yet? (the session sets it; see update)

    @property
    def off_air(self) -> bool:
        """Cued with the channel fader down: nothing of this deck is going out."""
        return self.cued and self.fader <= FADER_ON_AIR

    @property
    def hidden(self) -> bool:
        """Left out of the picture: a track just loaded (it is shown from the moment it first plays
        on air - the next track is not given away while it is being prepared), or one that is cued
        with the fader down."""
        return self.off_air or not self.revealed


@dataclass
class SetlistEntry:
    title: str
    artist: str = ""
    bpm: float | None = None
    key: str = ""
    started_at: float = 0.0              # elapsed seconds in the recording when it joined
    art_path: str = ""


class MixVideoSession:
    def __init__(self, title: str = ""):
        self.title = title
        self.elapsed = 0.0
        self.decks: list[DeckInfo] = []
        self.entries: list[SetlistEntry] = []
        self._seen: set = set()
        self._played_for: dict[str, tuple[tuple | None, float]] = {}   # deck -> (track_ref, seconds played)
        self._revealed: dict[str, tuple | None] = {}                   # deck -> the track that has played on air
        self._last_t: float | None = None

    def update(self, elapsed: float, decks: list[DeckInfo]):
        dt = 0.0 if self._last_t is None else max(0.0, min(elapsed - self._last_t, 2.0))
        self._last_t = elapsed
        self.elapsed = elapsed
        self.decks = decks
        for d in decks:
            if d.loaded and d.playing and not d.off_air and d.track_ref is not None:
                self._revealed[d.deck_id] = d.track_ref
            d.revealed = d.track_ref is not None and self._revealed.get(d.deck_id) == d.track_ref
            if not d.loaded or d.track_ref is None:
                self._played_for.pop(d.deck_id, None)
                continue
            ref, secs = self._played_for.get(d.deck_id, (None, 0.0))
            if ref != d.track_ref:               # a different track was loaded
                secs = 0.0
            if d.playing and not d.off_air:     # a track only heard in the headphones is not "played"
                secs += dt
            self._played_for[d.deck_id] = (d.track_ref, secs)
            if secs >= PLAY_SECONDS and d.track_ref not in self._seen:
                self._seen.add(d.track_ref)
                self.entries.append(SetlistEntry(d.title, d.artist, d.bpm or None, d.key, elapsed, d.art_path))

    def signature(self) -> tuple:
        """Changes whenever the picture would: lets the recorder skip identical frames."""
        return (int(self.elapsed), len(self.entries),
                tuple((d.deck_id, d.loaded, d.playing, d.title, d.artist, round(d.bpm, 1), d.key, d.art_path,
                       d.hidden) for d in self.decks))
