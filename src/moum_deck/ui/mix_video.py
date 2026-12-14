"""Mix video: the recording controller used by ● Rec, and the dialog where the user chooses what the
video shows (Edit > Mix video...). Rendering is in mix_video_render.py, ffmpeg in video/encoder.py."""
from __future__ import annotations

import copy
import logging
import queue
import threading
import time
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QEventLoop, QObject, QPoint, QPointF, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QImage, QPainter, QPen
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QProgressDialog,
    QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from .. import ffmpeg_setup
from ..audio import decode
from ..video import encoder
from ..video.options import (
    COLOR_KEYS, FORMATS, LOGO_SEC_RANGE, PART_KEYS, PART_LABELS, SPIN_RANGE, MixVideoOptions, clean_layout,
)
from ..video.session import DeckInfo, MixVideoSession, SetlistEntry
from . import theme
from .i18n import tr
from .mix_video_render import (
    compose_frame, default_art, fade_alpha, frame_bytes, headline, hires_art, load_custom_logo, now_playing,
    effective_layout, hit_part, palette_for,
    render_custom_logo_card, render_end_card, render_frame, render_layers, render_moum_card, scaled_layers,
    waveform_points,
)

logger = logging.getLogger(__name__)
AUDIO_NOT_WRITTEN = "the audio recording was still being written to disk, so the video could not be joined"


class _Compositor(threading.Thread):
    """Turns (layers, angle) jobs into raw frames and hands them to ffmpeg, off the GUI thread:
    laying a spinning jacket under the picture costs tens of milliseconds a frame."""

    def __init__(self, writer: encoder.VideoWriter, audio=None):
        super().__init__(daemon=True, name="mix-video-compose")
        self._writer = writer
        self._audio = audio                         # the audio Recorder: its window() feeds the swinging rule
        self._jobs: "queue.Queue" = queue.Queue(maxsize=45)
        self._still: tuple | None = None            # (layers, bytes): a picture with no jacket is the same every frame

    def submit(self, layers, angle: float, t: float) -> bool:
        try:
            self._jobs.put_nowait((layers, angle, t))
            return True
        except queue.Full:
            return False

    def _wave(self, t: float):
        return waveform_points(self._audio.window(t)) if self._audio is not None else None

    def frame(self, layers, angle: float, t: float) -> bytes:
        if layers.line is not None:
            return frame_bytes(compose_frame(layers, angle, t, self._wave(t)))
        if layers.disc is None and fade_alpha(layers, t) >= 1.0:
            if self._still is None or self._still[0] is not layers:
                self._still = (layers, frame_bytes(compose_frame(layers)))
            return self._still[1]
        return frame_bytes(compose_frame(layers, angle, t))

    def run(self):
        while True:
            job = self._jobs.get()
            if job is None:
                return
            try:
                self._writer.push(self.frame(*job), wait=True)
            except Exception:  # noqa: BLE001 - one bad frame must not end the video
                logger.exception("mix video frame failed")

    def close(self):
        self._jobs.put(None)
        self.join(timeout=60)


class MixVideoRecorder:
    """Runs next to the audio recorder. tick() is called ~10 times a second with the audio
    recorder's elapsed time; finish() (after the WAV is closed) writes the closing screens, then
    muxes picture and sound into the MP4 on a worker thread."""

    def __init__(self, options: MixVideoOptions, title: str, ffmpeg: str | None = None, audio=None):
        self.options = options
        self.session = MixVideoSession(title)
        self._writer = encoder.VideoWriter()
        self._compositor = _Compositor(self._writer, audio)
        self._audio = audio
        self._ffmpeg = ffmpeg
        self._pushed = 0
        self._signature = None
        self._layers = None
        self._disc_key: str | None = None          # the cover on the disc now, and the one fading out
        self._disc = None
        self._fade_from = None
        self._fade_start = -1e9
        self._angle = 0.0
        self._prev_spin: tuple[float, float, str | None] | None = None   # (elapsed, angle, deck) at the last tick
        self.video_path: Path | None = None
        self.worker: threading.Thread | None = None
        self._tmp: Path | None = None

    @property
    def error(self) -> str | None:
        return self._writer.error

    def start(self, mp4_path: Path):
        self.video_path = Path(mp4_path)
        self._tmp = self.video_path.with_name(self.video_path.stem + ".picture.mp4")
        w, h = self.options.size()
        self._writer.start(w, h, self._tmp, self._ffmpeg)
        try:
            if self._audio is not None:
                self._audio.enable_tap()
            self._compositor.start()
        except BaseException:
            # half started: stop ffmpeg and its thread, remove the picture file, then report as before
            logger.exception("mix video: preparing the picture failed, cleaning up")
            self._writer.abort()
            try:
                self._tmp.unlink(missing_ok=True)
            except OSError:
                logger.warning("mix video: could not remove %s", self._tmp)
            raise

    def tick(self, elapsed: float, decks: list[DeckInfo]):
        if not self._writer.active:
            return
        self.session.update(elapsed, decks)
        playing = now_playing(decks)
        sig = (self.session.signature(), self._art_ready(playing))
        if sig != self._signature or self._layers is None:
            self._signature = sig
            layers = render_layers(self.session, self.options)
            if layers.key != self._disc_key or (layers.disc is None) != (self._disc is None):
                self._fade_from, self._fade_start = self._disc, elapsed      # the cover changed: fade from the old one
                self._disc_key, self._disc = layers.key, layers.disc
            layers.prev_disc, layers.fade_start = self._fade_from, self._fade_start
            self._layers = layers
        angle = playing.spin * self.options.spin_speed / 100.0 if playing is not None else 0.0
        deck_id = playing.deck_id if playing is not None else None
        if self._prev_spin is None or self._prev_spin[2] != deck_id:
            self._prev_spin = (elapsed, angle, deck_id)           # another deck: no turning between the two
        t0, a0, _ = self._prev_spin
        target = int(elapsed * encoder.FEED_FPS) + 1
        while self._pushed < target:
            t = self._pushed / encoder.FEED_FPS                    # frames since the last tick turn from a0 to angle
            f = 1.0 if elapsed <= t0 else min(1.0, max(0.0, (t - t0) / (elapsed - t0)))
            if not self._compositor.submit(self._layers, a0 + (angle - a0) * f, t):
                break                                              # busy: offer it again next tick
            self._pushed += 1
        self._prev_spin = (elapsed, angle, deck_id)
        self._angle = angle

    def _art_ready(self, playing=None) -> tuple:
        """Which covers have arrived: the picture is redrawn when one does."""
        if not self.options.show_artwork:
            return ()
        paths = [d.art_path for d in self.session.decks] + [e.art_path for e in self.session.entries]
        big = playing.art_path if playing is not None else ""
        return tuple(default_art(p) is not None for p in paths) + (hires_art(big) is not None,)

    def closing_cards(self) -> list[tuple[bytes, int]]:
        """The screens after the mix, as (frame, seconds): the finished setlist, the user's own
        logo (if set and readable), then the moum deck logo."""
        o = self.options
        cards = []
        if o.end_card_sec and o.show_setlist and self.session.entries:
            cards.append((frame_bytes(render_end_card(self.session, o)), o.end_card_sec))
        own = load_custom_logo(o.custom_logo)
        if own is not None:
            cards.append((frame_bytes(render_custom_logo_card(o, own)), o.logo_sec))
        if o.show_logo:
            cards.append((frame_bytes(render_moum_card(o)), o.logo_sec))
        return cards

    def finish(self, wav_path: Path, elapsed: float, on_done: Callable[[Path | None, str | None], None],
               wait_audio: Callable[[], bool] | None = None):
        """Call after the audio recording has stopped. on_done(path, error) runs on the worker thread.
        The closing screens are drawn here, on the GUI thread; only the piping and muxing is threaded.
        wait_audio (run on the worker) blocks until the WAV is fully written and closed, True when it
        is: a slow disk can still be writing it when the recording stops."""
        cards = self.closing_cards()
        self.worker = threading.Thread(target=self._finish,
                                       args=(Path(wav_path), elapsed, cards, on_done, wait_audio),
                                       daemon=True, name="mix-video-finish")
        self.worker.start()

    def _finish(self, wav_path: Path, elapsed: float, cards, on_done, wait_audio=None):
        try:
            if self._compositor.is_alive():
                self._compositor.close()                           # every frame queued so far is out
            total = int(elapsed * encoder.FEED_FPS) + 1
            while self._writer.active and self._pushed < total and self._layers is not None:
                frame = self._compositor.frame(self._layers, self._angle, self._pushed / encoder.FEED_FPS)
                if not self._writer.push(frame, wait=True):
                    break
                self._pushed += 1
            for card, seconds in cards:
                for _ in range(seconds * encoder.FEED_FPS):
                    if not self._writer.push(card, wait=True):
                        break
            ok = self._writer.finish()
            if not ok:
                logger.warning("mix video: the picture could not be written: %s", self._writer.error)
                on_done(None, self._writer.error or "the video could not be written")
                return
            if wait_audio is not None and not wait_audio():
                logger.warning("mix video: %s was still being written; the video was not joined", wav_path)
                on_done(None, AUDIO_NOT_WRITTEN)
                return
            err = encoder.mux(self._tmp, wav_path, self.video_path, self._ffmpeg)
            if err:
                logger.warning("mix video: joining picture and sound failed: %s", err)
                on_done(None, err)
                return
            self._tmp.unlink(missing_ok=True)
            logger.info("mix video saved: %s", self.video_path)
            on_done(self.video_path, None)
        except Exception as exc:  # noqa: BLE001 - reported through on_done, never raised into the thread
            logger.exception("mix video failed")
            on_done(None, str(exc))


# ---- ffmpeg installation -------------------------------------------------------------------
class _InstallRelay(QObject):
    progress = Signal(int, int)
    done = Signal(object)            # None = installed, else the error message


def install_ffmpeg_with_progress(parent: QWidget) -> bool:
    """Download and install ffmpeg behind a progress dialog (the user already clicked Install).
    True when ffmpeg is usable afterwards."""
    if QMessageBox.question(parent, tr("Install ffmpeg"), tr(
            "moum deck will download ffmpeg (about 100 MB) from gyan.dev, check its checksum, and keep it in "
            "its own data folder. Nothing else on this PC is changed.\n\nContinue?")) != QMessageBox.Yes:
        return False
    relay = _InstallRelay(parent)
    box = QProgressDialog(tr("Downloading ffmpeg..."), "", 0, 0, parent)
    box.setWindowTitle(tr("Install ffmpeg"))
    box.setCancelButton(None)
    box.setWindowModality(Qt.WindowModal)
    box.setMinimumDuration(0)
    loop = QEventLoop()
    result: list = []

    def on_progress(done: int, total: int):
        if total:
            box.setMaximum(total)
            box.setValue(done)

    def on_done(err):
        result.append(err)
        loop.quit()

    relay.progress.connect(on_progress)
    relay.done.connect(on_done)

    def work():
        try:
            ffmpeg_setup.install(relay.progress.emit)
            relay.done.emit(None)
        except ffmpeg_setup.InstallError as exc:
            relay.done.emit(str(exc))
        except Exception as exc:  # noqa: BLE001 - any failure is shown, never left as a hung dialog
            logger.exception("ffmpeg install failed")
            relay.done.emit(str(exc))

    threading.Thread(target=work, daemon=True, name="ffmpeg-install").start()
    box.show()
    loop.exec()
    box.close()
    err = result[0] if result else "interrupted"
    if err:
        QMessageBox.warning(parent, tr("Install ffmpeg"), tr("ffmpeg could not be installed:\n{exc}", exc=err))
        return False
    decode.reset_ffmpeg_cache()
    QMessageBox.information(parent, tr("Install ffmpeg"), tr("ffmpeg is installed. The video can be recorded now; "
                                                              "m4a files appear in the library after a restart."))
    return True


# ---- settings dialog -----------------------------------------------------------------------
PREVIEW_W = 680


def section_visible(widget: QWidget) -> bool:
    return widget is not None and not widget.isHidden()


def _sample_signal(now: float):
    """A stand-in for the master signal in the preview: a kick on every beat over a bright tone."""
    import numpy as np

    tau = now - np.arange(1764)[::-1] / 44100.0
    beat = np.exp(-((tau * 2.2) % 1.0) * 5.0)
    return (0.6 * beat * np.sin(2 * np.pi * 70 * tau) + 0.15 * np.sin(2 * np.pi * 900 * tau)).astype(np.float32)

_SAMPLE_DECKS = [
    DeckInfo("1", "A", True, True, "Sunset Drive (Extended Club Mix) [feat. Someone With A Very Long Name]",
             "Night Cruiser", 124.0, "8A", ("p", 1), "a", fader=0.9),
    DeckInfo("2", "B", True, False, "Blue Hour", "Kaito Arai", 126.0, "9A", ("p", 2), "b", cued=True, fader=0.0),
]
_SAMPLE_ENTRIES = [SetlistEntry("Opening Light", "Mira", 120.0, "5A", art_path="c"),
                   SetlistEntry("Warm Up", "Yuu", 122.0, "6A", art_path="d"),
                   SetlistEntry("Sunset Drive", "Night Cruiser", 124.0, "8A", art_path="a")]


def _sample_art(path: str) -> QImage | None:
    """Stand-in covers for the preview (the real ones come from the tracks' files)."""
    if not path:
        return None
    hue = (sum(map(ord, path)) * 47) % 360
    img = QImage(256, 256, QImage.Format_RGB32)
    img.fill(QColor.fromHsv(hue, 120, 200))
    return img


class PreviewLabel(QLabel):
    """The preview picture. While editing, presses and drags are reported as positions on the
    picture (fractions of its width / height)."""
    pressed = Signal(float, float)
    dragged = Signal(float, float)
    released = Signal()

    def __init__(self):
        super().__init__()
        self.editing = False

    def _frac(self, pos):
        pm = self.pixmap()
        if pm is None or pm.isNull():
            return None
        dpr = pm.devicePixelRatio()
        w, h = pm.width() / dpr, pm.height() / dpr
        return (pos.x() - (self.width() - w) / 2) / w, (pos.y() - (self.height() - h) / 2) / h

    def mousePressEvent(self, event):  # noqa: N802 - Qt override
        f = self._frac(event.position()) if self.editing and event.button() == Qt.LeftButton else None
        if f:
            self.pressed.emit(*f)

    def mouseMoveEvent(self, event):  # noqa: N802 - Qt override
        f = self._frac(event.position()) if self.editing and event.buttons() & Qt.LeftButton else None
        if f:
            self.dragged.emit(*f)

    def mouseReleaseEvent(self, event):  # noqa: N802 - Qt override
        if self.editing and event.button() == Qt.LeftButton:
            self.released.emit()


class MixVideoDialog(QDialog):
    def __init__(self, options: MixVideoOptions, playlists: list[tuple[int, str]], parent: QWidget | None = None,
                 recording_dir: str = "", default_recording_dir: str = ""):
        super().__init__(parent)
        self.setWindowTitle(tr("Rec settings"))
        self._playlists = playlists
        self.recording_dir = recording_dir                 # "" = the default folder
        self._default_recording_dir = default_recording_dir
        self._live_layers = None
        self._anchors: dict[str, QWidget] = {}              # where the settings menu can jump to
        self._jump: str | None = None
        self._scroll: QScrollArea | None = None
        self._speed = options.spin_speed
        self._angle_base = 0.0
        self._preview_clock = time.monotonic()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._animate)
        o = options
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 20, 20, 20)
        outer.setSpacing(14)
        root = QHBoxLayout()
        root.setSpacing(20)
        outer.addLayout(root, 1)
        left = QVBoxLayout()
        left.setSpacing(10)
        self.preview = PreviewLabel()
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setMinimumSize(640, 340)
        left.addWidget(self.preview, 1)
        edit_row = QHBoxLayout()
        self.edit_check = QCheckBox(tr("Edit layout"))
        reset_layout = QPushButton(tr("Reset layout (this picture size)"))
        edit_row.addWidget(self.edit_check, 1)
        edit_row.addWidget(reset_layout)
        left.addLayout(edit_row)
        edit_hint = QLabel(tr("Drag a part in the preview to move it; drag its corner square to resize it."))
        edit_hint.setWordWrap(True)
        edit_hint.setStyleSheet(f"color:{theme.MUTE};")
        left.addWidget(edit_hint)
        root.addLayout(left, 1)
        self._layout = copy.deepcopy(options.layout)       # {fmt: {part: [...]}}: the moved / resized parts
        self._eff: dict = {}                              # fractions of every part for the current size
        self._drag: dict | None = None
        self._last_img = None
        self.edit_check.toggled.connect(self._edit_toggled)
        reset_layout.clicked.connect(self._reset_layout)
        self.preview.pressed.connect(self._drag_start)
        self.preview.dragged.connect(self._drag_move)
        self.preview.released.connect(self._drag_end)

        panel = QWidget()
        side = QVBoxLayout(panel)
        side.setContentsMargins(0, 0, 12, 0)
        side.setSpacing(8)
        scroll = QScrollArea()                          # many settings: the panel scrolls, the buttons stay put
        scroll.setWidget(panel)
        self._scroll, self._panel = scroll, panel
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # the app's stylesheet paints scroll areas with the light "base" colour: let the dialog show through
        panel.setObjectName("recPanel")
        scroll.setObjectName("recScroll")
        scroll.setStyleSheet("QScrollArea#recScroll, QScrollArea#recScroll > QWidget > QWidget#recPanel "
                             "{ background: transparent; border: none; }")
        scroll.viewport().setAutoFillBackground(False)
        scroll.setMinimumWidth(420)
        scroll.setMinimumHeight(480)
        self.resize(1280, 800)
        root.addWidget(scroll)
        if default_recording_dir:                       # the audio recording folder lives here too
            self._anchors["folder"] = self._caption(tr("Recording folder"))
            side.addWidget(self._anchors["folder"])
            folder_row = QHBoxLayout()
            self.folder_edit = QLineEdit(recording_dir or default_recording_dir)
            self.folder_edit.setReadOnly(True)
            folder_pick = QPushButton(tr("Choose..."))
            folder_reset = QPushButton(tr("Use default"))
            folder_pick.clicked.connect(self._choose_folder)
            folder_reset.clicked.connect(self._reset_folder)
            folder_row.addWidget(self.folder_edit, 1)
            folder_row.addWidget(folder_pick)
            folder_row.addWidget(folder_reset)
            side.addLayout(folder_row)
        self.enabled_check = QCheckBox(tr("Record a video with ● Rec"))
        self.enabled_check.setChecked(o.enabled)
        side.addWidget(self.enabled_check)
        self.ffmpeg_note = QLabel("")
        self.ffmpeg_note.setWordWrap(True)
        self.ffmpeg_note.setStyleSheet(f"color:{theme.MUTE};")
        self.ffmpeg_button = QPushButton("")
        side.addWidget(self.ffmpeg_note)
        side.addWidget(self.ffmpeg_button)
        self.ffmpeg_button.clicked.connect(self._install_ffmpeg)
        self._refresh_ffmpeg()

        self._anchors["video"] = self.enabled_check
        self._anchors["ffmpeg"] = self.ffmpeg_button
        self._anchors["size"] = self._caption(tr("Size"))
        side.addWidget(self._anchors["size"])
        self.format_combo = QComboBox()
        for key, (label, _w, _h) in FORMATS.items():
            self.format_combo.addItem(tr(label), key)
        self.format_combo.setCurrentIndex(max(0, self.format_combo.findData(o.fmt)))
        side.addWidget(self.format_combo)
        side.addWidget(self._caption(tr("Theme")))
        self.theme_combo = QComboBox()
        self.theme_combo.addItem(tr("Dark (ink)"), "dark")
        self.theme_combo.addItem(tr("Light (paper)"), "light")
        self.theme_combo.setCurrentIndex(max(0, self.theme_combo.findData(o.theme)))
        side.addWidget(self.theme_combo)
        side.addWidget(self._caption(tr("Title (empty: the playlist name)")))
        self.title_edit = QLineEdit(o.title)
        side.addWidget(self.title_edit)
        side.addWidget(self._caption(tr("Playlist set in advance")))
        self.playlist_combo = QComboBox()
        self.playlist_combo.addItem(tr("None"), None)
        for pid, name in playlists:
            self.playlist_combo.addItem(name, pid)
        self.playlist_combo.setCurrentIndex(max(0, self.playlist_combo.findData(o.playlist_id)))
        side.addWidget(self.playlist_combo)

        self._anchors["colors"] = self._caption(tr("Colors (the theme's own unless set)"))
        side.addWidget(self._anchors["colors"])
        self._colors = dict(o.colors)
        self._color_buttons: dict[str, QPushButton] = {}
        for key, text in COLOR_KEYS:
            crow = QHBoxLayout()
            crow.addWidget(QLabel(tr(text)), 1)
            button = QPushButton()
            button.setFixedWidth(120)
            button.clicked.connect(lambda _=False, k=key: self._pick_color(k))
            self._color_buttons[key] = button
            crow.addWidget(button)
            side.addLayout(crow)
        reset_colors = QPushButton(tr("Reset colors"))
        reset_colors.clicked.connect(self._reset_colors)
        side.addWidget(reset_colors)
        self._refresh_color_buttons()
        self._anchors["show"] = self._caption(tr("Show"))
        side.addWidget(self._anchors["show"])
        self.checks = {}
        for key, label in (("show_decks", tr("Tracks on the decks")), ("show_artist", tr("Artist")),
                           ("show_bpm_key", tr("BPM / key")), ("show_elapsed", tr("Elapsed time")),
                           ("show_setlist", tr("Setlist (builds up as tracks are played)")),
                           ("show_artwork", tr("Cover art")), ("show_logo", tr("moum deck logo"))):
            box = QCheckBox(label)
            box.setChecked(getattr(o, key))
            self.checks[key] = box
            side.addWidget(box)
        row = QHBoxLayout()
        row.addWidget(QLabel(tr("Setlist at the end (seconds, 0 = none)")), 1)
        self.end_spin = QSpinBox()
        self.end_spin.setRange(0, 60)
        self.end_spin.setValue(o.end_card_sec)
        row.addWidget(self.end_spin)
        side.addLayout(row)
        self._anchors["logo"] = self._caption(tr("Your logo (shown before the moum deck logo)"))
        side.addWidget(self._anchors["logo"])
        logo_row = QHBoxLayout()
        self.logo_edit = QLineEdit(o.custom_logo)
        self.logo_edit.setPlaceholderText(tr("No logo"))
        self.logo_edit.setReadOnly(True)
        logo_pick = QPushButton(tr("Choose..."))
        logo_clear = QPushButton(tr("Clear"))
        logo_pick.clicked.connect(self._choose_logo)
        logo_clear.clicked.connect(lambda: self.logo_edit.setText(""))
        logo_row.addWidget(self.logo_edit, 1)
        logo_row.addWidget(logo_pick)
        logo_row.addWidget(logo_clear)
        side.addLayout(logo_row)
        row2 = QHBoxLayout()
        row2.addWidget(QLabel(tr("Seconds per logo screen")), 1)
        self.logo_spin = QSpinBox()
        self.logo_spin.setRange(*LOGO_SEC_RANGE)
        self.logo_spin.setValue(o.logo_sec)
        row2.addWidget(self.logo_spin)
        side.addLayout(row2)
        style_row = QHBoxLayout()
        self._anchors["style"] = QLabel(tr("Jacket style"))
        style_row.addWidget(self._anchors["style"], 1)
        self.style_combo = QComboBox()
        for key, text in (("plain", tr("Cover")), ("record", tr("Record")), ("cd", tr("CD"))):
            self.style_combo.addItem(text, key)
        self.style_combo.setCurrentIndex(max(0, self.style_combo.findData(o.disc_style)))
        style_row.addWidget(self.style_combo)
        side.addLayout(style_row)
        row3 = QHBoxLayout()
        self._anchors["spin"] = QLabel(tr("Jacket spin speed (100% = like the deck, 0 = still)"))
        row3.addWidget(self._anchors["spin"], 1)
        self.spin_spin = QSpinBox()
        self.spin_spin.setRange(*SPIN_RANGE)
        self.spin_spin.setSingleStep(10)
        self.spin_spin.setSuffix(" %")
        self.spin_spin.setValue(o.spin_speed)
        row3.addWidget(self.spin_spin)
        side.addLayout(row3)
        self.view_combo = QComboBox()
        self.view_combo.addItem(tr("Preview: during the mix"), "live")
        self.view_combo.addItem(tr("Preview: closing setlist"), "end")
        self.view_combo.addItem(tr("Preview: your logo"), "logo")
        self.view_combo.addItem(tr("Preview: moum deck logo"), "moum")
        side.addWidget(self.view_combo)
        side.addStretch(1)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

        for w in (self.format_combo, self.theme_combo, self.playlist_combo, self.view_combo):
            w.currentIndexChanged.connect(self._update)
        self.theme_combo.currentIndexChanged.connect(lambda *_: self._refresh_color_buttons())
        self.title_edit.textChanged.connect(self._update)
        self.end_spin.valueChanged.connect(self._update)
        self.logo_spin.valueChanged.connect(self._update)
        self.spin_spin.valueChanged.connect(self._speed_changed)
        self.style_combo.currentIndexChanged.connect(self._update)
        self.logo_edit.textChanged.connect(self._update)
        for box in self.checks.values():
            box.toggled.connect(self._update)
        self._update()

    def _refresh_ffmpeg(self):
        ready = encoder.ffmpeg_path() is not None
        self.ffmpeg_note.setVisible(not ready)
        self.ffmpeg_button.setVisible(not ready)
        if ready:
            return
        if ffmpeg_setup.can_install():
            self.ffmpeg_note.setText(tr("ffmpeg is needed to make the video. moum deck can download and install it "
                                        "for you (it also lets moum deck play m4a files)."))
            self.ffmpeg_button.setText(tr("Install ffmpeg"))
        else:
            self.ffmpeg_note.setText(tr("ffmpeg is needed to make the video. Install it yourself (the download page "
                                        "has the options) and restart moum deck."))
            self.ffmpeg_button.setText(tr("Open ffmpeg download page"))

    def _install_ffmpeg(self):
        if not ffmpeg_setup.can_install():
            QDesktopServices.openUrl(QUrl(ffmpeg_setup.DOWNLOAD_PAGE))
            return
        if install_ffmpeg_with_progress(self):
            self._refresh_ffmpeg()

    @staticmethod
    def _caption(text: str) -> QLabel:
        lab = QLabel(text.upper())
        lab.setStyleSheet(f"color:{theme.MUTE}; font-size:11px; font-weight:700; letter-spacing:1px;")
        return lab

    def options(self) -> MixVideoOptions:
        return MixVideoOptions(
            enabled=self.enabled_check.isChecked(), fmt=self.format_combo.currentData(),
            theme=self.theme_combo.currentData(), title=self.title_edit.text(),
            playlist_id=self.playlist_combo.currentData(),
            end_card_sec=self.end_spin.value(), custom_logo=self.logo_edit.text(), logo_sec=self.logo_spin.value(),
            spin_speed=self.spin_spin.value(), colors=dict(self._colors), disc_style=self.style_combo.currentData(),
            layout={f: dict(parts) for f, parts in copy.deepcopy(self._layout).items() if parts},
            **{k: b.isChecked() for k, b in self.checks.items()})

    def _theme_colors(self) -> dict:
        return palette_for(self.theme_combo.currentData())

    def _color_of(self, key: str) -> str:
        theme_pal = self._theme_colors()
        default = {"ground": "ground", "card": "card", "text": "text", "mute": "mute", "accent": "s2",
                   "accent2": "ddj", "rule": "rule"}[key]
        return self._colors.get(key) or theme_pal[default]

    def _refresh_color_buttons(self):
        for key, button in self._color_buttons.items():
            color = QColor(self._color_of(key))
            ink = "#000000" if color.lightness() > 140 else "#ffffff"
            own = key in self._colors
            button.setText(color.name() if own else tr("Theme"))
            button.setStyleSheet(f"QPushButton {{ background: {color.name()}; color: {ink}; "
                                 f"border: 1px solid {theme.MUTE}; border-radius: 6px; padding: 5px; }}")

    def _pick_color(self, key: str):
        picked = QColorDialog.getColor(QColor(self._color_of(key)), self, tr("Choose a colour"))
        if picked.isValid():
            self._colors[key] = picked.name()
            self._refresh_color_buttons()
            self._update()

    def _reset_colors(self):
        self._colors.clear()
        self._refresh_color_buttons()
        self._update()

    def jump_to(self, section: str):
        """Open scrolled to a section: folder, video, size, show, logo, spin or ffmpeg (the settings menu)."""
        self._jump = section
        if section == "logo":
            self.view_combo.setCurrentIndex(max(0, self.view_combo.findData("logo")))   # show what the choice affects
        if self.isVisible():
            self._do_jump()

    def _do_jump(self):
        widget = self._anchors.get(self._jump or "")
        if widget is None or self._scroll is None:
            return
        y = widget.mapTo(self._panel, QPoint(0, 0)).y() if section_visible(widget) else 0
        self._scroll.verticalScrollBar().setValue(max(0, y - 6))
        self._jump = None

    def _choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, tr("Recording folder"),
                                                  self.recording_dir or self._default_recording_dir)
        if folder:
            self.recording_dir = folder
            self.folder_edit.setText(folder)

    def _reset_folder(self):
        self.recording_dir = ""
        self.folder_edit.setText(self._default_recording_dir)

    def _choose_logo(self):
        path, _ = QFileDialog.getOpenFileName(self, tr("Choose your logo"), self.logo_edit.text(),
                                              "Images (*.png *.jpg *.jpeg *.bmp *.gif *.webp)")
        if path:
            self.logo_edit.setText(path)

    def _speed_changed(self, *_):
        self._speed = self.spin_spin.value()          # the running preview picks it up on its next frame

    def _update(self, *_):
        o = self.options()
        self._eff = effective_layout(o)
        self._speed = o.spin_speed
        name = next((n for pid, n in self._playlists if pid == o.playlist_id), "")
        session = MixVideoSession(headline(o, name))
        session.update(754.0, [d for d in _SAMPLE_DECKS])
        session.entries = list(_SAMPLE_ENTRIES)
        view = self.view_combo.currentData()
        own = load_custom_logo(o.custom_logo)
        self._live_layers = None
        if view == "end":
            img = render_end_card(session, o, _sample_art)
        elif view == "logo" and own is not None:
            img = render_custom_logo_card(o, own)
        elif view in ("logo", "moum"):
            img = render_moum_card(o)               # "logo" with nothing chosen: the screen that would follow
        else:
            # the live picture turns its jacket: keep a small copy of the layers and let the timer redraw it
            self._live_layers = scaled_layers(render_layers(session, o, _sample_art), PREVIEW_W)
            self._preview_clock = time.monotonic()
            self._angle_base = 0.0
            self._animate()
            return
        self._show_image(img)

    # ---- layout editing -----------------------------------------------------------------------
    def _refresh_eff(self):
        self._eff = effective_layout(self.options())

    def _edit_toggled(self, on: bool):
        if on and self.view_combo.currentData() != "live":
            self.view_combo.setCurrentIndex(self.view_combo.findData("live"))   # layout is edited on the live picture
        self.preview.editing = on
        self.preview.setCursor(Qt.CrossCursor if on else Qt.ArrowCursor)
        self._refresh_eff()
        if self._last_img is not None:
            self._show_image(self._last_img)

    def _reset_layout(self):
        self._layout.pop(self.format_combo.currentData(), None)
        self._update()

    def _aspect(self) -> float:
        w, h = self.options().size()
        return w / h

    def _drag_start(self, fx: float, fy: float):
        self._refresh_eff()
        hit = hit_part(self._eff, fx, fy, self._aspect())
        self._drag = None if hit is None else {"part": hit[0], "mode": hit[1], "start": (fx, fy),
                                               "orig": list(self._eff[hit[0]])}
        if self._last_img is not None:
            self._show_image(self._last_img)

    def _drag_move(self, fx: float, fy: float):
        d = self._drag
        if d is None:
            return
        dx, dy = fx - d["start"][0], fy - d["start"][1]
        v = list(d["orig"])
        if d["part"] == "jacket":
            if d["mode"] == "move":
                v[0], v[1] = v[0] + dx, v[1] + dy
            else:
                v[2] = v[2] + dx
        elif d["mode"] == "move":
            v[0], v[1] = v[0] + dx, v[1] + dy
        else:
            v[2], v[3] = v[2] + dx, v[3] + dy
        self._layout.setdefault(self.format_combo.currentData(), {})[d["part"]] = v
        self._layout = clean_layout(self._layout)
        self._refresh_eff()
        if self._last_img is not None:
            self._show_image(self._last_img)               # only the outlines move while dragging

    def _drag_end(self):
        if self._drag is not None:
            self._drag = None
            self._update()                                  # draw the picture again with the part in its new place

    def _draw_overlay(self, pm):
        """Outlines of the parts with their names and corner handles, over the preview."""
        if not self._eff:
            return
        dpr = pm.devicePixelRatio()
        w, h = pm.width() / dpr, pm.height() / dpr
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        active = self._drag["part"] if self._drag else None
        for part in PART_KEYS:
            x, y, a, b = self._eff[part] if part != "jacket" else (0, 0, 0, 0)
            color = QColor("#ffb020" if part == active else "#4da3ff")
            pen = QPen(color, 2.0 if part == active else 1.2, Qt.DashLine)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            if part == "jacket":
                cx, cy, r = self._eff[part]
                p.drawEllipse(QPointF(cx * w, cy * h), r * w, r * w)
                handle = QPointF((cx + r) * w, cy * h)
                label_at = QPointF(max(4.0, cx * w + 6), min(h - 6, cy * h - r * w * 0.5))
            else:
                p.drawRect(QRectF(x * w, y * h, a * w, b * h))
                handle = QPointF((x + a) * w, (y + b) * h)
                label_at = QPointF(x * w + 4, y * h + 12)
            p.setPen(Qt.NoPen)
            p.setBrush(color)
            p.drawRect(QRectF(handle.x() - 4, handle.y() - 4, 8, 8))
            p.setPen(color)
            font = p.font()
            font.setPixelSize(10)
            font.setBold(True)
            p.setFont(font)
            p.drawText(label_at, tr(PART_LABELS[part]))
        p.end()

    def _show_image(self, img):
        dpr = self.devicePixelRatioF()
        pm = QPixmap.fromImage(img.scaled(QSize(int(PREVIEW_W * dpr), int(470 * dpr)), Qt.KeepAspectRatio,
                                          Qt.SmoothTransformation))
        pm.setDevicePixelRatio(dpr)
        self._last_img = img
        if self.preview.editing and self.view_combo.currentData() == "live":
            self._draw_overlay(pm)
        self.preview.setPixmap(pm)

    def _animate(self):
        """~24 fps: the jacket turns at the chosen speed, like the platter it follows (33.3 rpm = 200 deg/s)."""
        layers = self._live_layers
        if layers is None:
            return
        now = time.monotonic()
        self._angle_base += (now - self._preview_clock) * 200.0 * self._speed / 100.0
        self._preview_clock = now
        self._show_image(compose_frame(layers, self._angle_base, None, waveform_points(_sample_signal(now))))

    def showEvent(self, event):  # noqa: N802 - Qt override
        super().showEvent(event)
        self._timer.start(1000 // encoder.FEED_FPS)
        if self._jump:
            QTimer.singleShot(0, self._do_jump)                  # after the layout has its final size

    def hideEvent(self, event):  # noqa: N802 - Qt override
        self._timer.stop()
        super().hideEvent(event)
