"""Top-level window: wires deck/mixer/library widgets to the audio engine, controller
sessions, and library stores (F-00 through F-23 for stage 1).

Visuals follow the v4 handoff (`design_handoff_moum_deck_v4`): a page stack of
main screen / Settings / Controller Setup. The main screen can be laid out as 1a Columns
(waveform strip on top, decks either side of the mixer) or 1b Rows (one full-width row
per deck, mixer on the right), with 2 or 4 decks - the handoff leaves 1a vs 1b open, so
both are built from the same swappable parts (header / deck / mixer / library)."""
from __future__ import annotations

import logging
import sqlite3
import math
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFileDialog, QHBoxLayout, QMainWindow, QMessageBox, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from .. import pad_colors, updater
from ..audio.decode import DecodeError, UnsupportedFormatError
from ..audio.deck import HotCue, LoopRegion
from ..audio.engine import AudioEngine, CrossfaderCurve, OutputDeviceConfig, XfaderAssign, remote_id
from ..config import AppSettings, default_recording_dir
from ..controllers.manager import ControllerManager
from .recording_saved import RecordingSavedDialog
from ..library.analysis_pipeline import AnalysisError, analyze_and_store, needs_analysis
from ..library import jobs as library_jobs
from ..library import sources as library_sources
from ..library.manager import LibraryManager, ResolvedTrack
from ..library.models import BeatGridRecord, CuePointRecord, LoopRecord, Track
from ..library.usb import RemovableVolume, UsbWatcher
from ..partner import protocol as partner_protocol
from ..partner.audio import PartnerAudio
from ..partner.service import PartnerService
from ..partner.state import (DeckState as PartnerDeckState, PeerClock, pack_wave as partner_pack_wave,
                             signature as partner_signature, track_key as partner_track_key)
from ..partner.view import LOCAL_FOR_PARTNER, RemoteDeckView
from ..video import encoder as video_encoder
from ..video.session import DeckInfo
from . import i18n, theme
from .notices import Notices
from .i18n import tr, trn
from .theme_apply import switch_theme
from .deck_strip import DeckStrip
from .deck_widget import DeckWidget
from .header_widget import HeaderWidget
from .key_config import DEFAULT_BINDINGS
from .library_widget import TRACK_MIME_TYPE, LibraryWidget, art_color_for, decode_track_rows
from .library_splitter import LibrarySplitter
from .mac_permissions import input_monitoring_path
from .mix_video import MixVideoDialog, MixVideoRecorder
from .partner_dialog import PartnerDialog
from .partner_strip import PartnerStrip
from .mix_video_render import headline, spin_angle
from .mixer_widget import MixerWidget
from .settings_dialog import SettingsPage
from .update_dialog import UpdateChecker, UpdateDialog
from .waveform_widget import WaveformWidget
from .widgets import Badge, Tile, dispose, label

logger = logging.getLogger(__name__)


class _TrackDropLane(QWidget):
    """One lane of the beat-matching strip (badge + BPM + zoomed waveform): a library row
    dropped anywhere on it loads that deck, like dropping it on the deck itself."""
    row_dropped = Signal(int)          # row index into the library's current track list

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.waveform = None           # outlined while a track is over the lane

    def _hint(self, on: bool):
        if self.waveform is not None:
            self.waveform.set_drop_hint(on)

    def dragEnterEvent(self, e):  # noqa: N802
        if e.mimeData().hasFormat(TRACK_MIME_TYPE):
            self._hint(True)
            e.acceptProposedAction()

    def dragLeaveEvent(self, e):  # noqa: N802
        self._hint(False)

    def dropEvent(self, e):  # noqa: N802
        self._hint(False)
        data = e.mimeData().data(TRACK_MIME_TYPE)
        rows = decode_track_rows(data) if data else []
        if rows:
            e.acceptProposedAction()
            self.row_dropped.emit(rows[0])     # the row the drag started from


class _WaveStrip(Tile):
    """The beat-matching strip. When the user drags the library up the strip gets short; its
    deck badges then shrink with the lanes instead of being clipped (DEC-82)."""

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.on_resize = None

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        if self.on_resize is not None:
            self.on_resize(self.height())


class _BackgroundEventRelay(QObject):
    """ControllerManager, UsbWatcher, and the track-loading worker thread call their
    callbacks directly from their own background threads, but the handlers touch Qt
    widgets - which is only safe on the GUI thread. Routing through Qt signals here is
    what makes that safe: PySide6 auto-queues a signal emitted from a different thread
    than its receiver's, so the connected slot (the real handler) actually runs on the
    main thread."""
    controller_status_changed = Signal(str, bool, str)
    usb_changed = Signal(list, list)
    track_loaded = Signal(str, object)
    player_changes_done = Signal(object)            # (store, BatchResult | None, retry later)
    grid_reanalysed = Signal(str, object, object)   # grid editor RE-ANALYSE: deck_id, resolved track, BeatGrid (None = failed)
    track_load_error = Signal(str, str, int)   # deck_id, message, request number
    preview_finished = Signal()
    preview_error = Signal(str)
    ui_action = Signal(str, str, float)   # controller browse/load: action, deck_id, value
    job_progress = Signal(str, int, int, str)   # library job: kind, done, total, current name
    job_item_done = Signal(object)              # bulk analysis: (store_key, track_id, rel_path, fields)
    job_finished = Signal(str, object)          # kind, result (or the exception)
    partner_event = Signal(object)              # partner PC service thread: an event dict
    # mix video worker thread: (mp4 path or None, error or None, the wav path, show the saved note?)
    mix_video_done = Signal(object, object, object, object)

# A re-read request that could not be read (file still being written) is tried again after this.
RESCAN_RETRY_DELAY_MS = 45_000
# a folder another app registered whose scan was cut short by a long lock: tried again once, later
DEFERRED_SCAN_RETRY_DELAY_MS = 60_000

DECK_IDS = ["1", "2", "3", "4"]
DECK_PAIRS = {"slot1": ("1", "2"), "slot2": ("3", "4")}
LEFT_COLUMN = ["1", "3"]   # A, C
RIGHT_COLUMN = ["2", "4"]  # B, D
UI_REFRESH_MS = 100   # labels, buttons, pads, library markers (~10 Hz is plenty for text)
MOTION_REFRESH_MS = 16  # waveforms, jog platters, meters (~60 fps)
CLOCK_REFRESH_MS = 1000
LOCAL_REOPEN_EVERY_MS = 10000   # how often a locked-at-start-up library file is tried again
AUDIO_ERROR_MESSAGE_MS = 5000   # an audio error's status bar note (checked once a second)
SAVED_POLL_MS = 250   # audio-only recording on a slow disk: how often to look whether its file is closed
MIX_VIDEO_AUDIO_WAIT_SEC = 120.0  # how long the video worker waits for the WAV to be written (close joins 180 s)


class MainWindow(QMainWindow):
    def __init__(self, defer_warnings: bool = False):
        super().__init__()
        # defer_warnings (main.py, with the splash): warnings raised while the app is still
        # starting (audio device, USB, ...) are queued and shown by finish_startup() once the
        # window is up - the splash stays on top, and a modal box hidden behind it looked like
        # the app never started
        self._startup_done = not defer_warnings
        # when the window became the thing on screen (finish_startup); the start-up update
        # announcement waits UPDATE_POPUP_DELAY_SEC after it (0 = long ago: tests, no splash)
        self._startup_done_at = 0.0
        self._deferred_warnings: list[tuple[str, str]] = []
        self.setWindowTitle("moum deck")
        self.resize(1600, 960)
        theme.load_fonts()
        self.settings = AppSettings.load()
        theme.apply(self.settings.ui_theme)      # before any widget is built: they read the tokens
        pad_colors.apply_settings(self.settings)  # pad colour scheme: screen pads + controller LEDs
        i18n.set_language(self.settings.ui_language)   # likewise: texts are made with tr() at build time
        i18n.apply_qt_translator()                     # Qt's own button texts (OK / Cancel / Yes / No)
        self.setStyleSheet(theme.STYLESHEET)
        theme.apply_app_stylesheet()      # tool tips, menus and dialogs without a parent follow the theme too
        self.audio_engine = AudioEngine(DECK_IDS, samplerate=self.settings.sample_rate)
        self.library = LibraryManager()
        self._report_library_problems()
        self._job_source_id: int | None = None   # the library source the running scan / import reads
        self._job_state: dict | None = None      # what Settings > Library shows for the running job
        self._master_info: tuple | None = None   # (owner, auto, frames, ms) of the master output labels
        # folders another app (moum player) registers in library_sources are scanned once, by us
        # (D6): sources recorded until now count as known; ids we record ourselves are skipped
        self._own_source_ids: set[int] = set()
        self._job_scan_folder: str | None = None  # the folder the running scan reads
        # another app's folders whose scan a long lock cut short: the one automatic retry is used
        self._deferred_scan_retried: set[int] = set()
        self._deferred_scan_due: list[tuple[str, int, int]] = []   # (folder, source, files left): retries waiting for an idle window
        self._source_check_due = True            # also look once after start-up (registered while we were closed)
        # files whose tags another app rewrote (rescan_requests, R2): also once after start-up
        self._rescan_check_due = True
        # changes moum player handed over (player_changes, D-4): also once after start-up
        self._player_changes_due = True
        self._player_changes_running = False
        self._player_changes_refresh_due = False
        self._player_changes_stop = threading.Event()
        self._player_changes_thread: threading.Thread | None = None
        self._init_local_library_sources()
        # the library file was locked at start-up (moum player writing): a stand-in is used, and
        # the real file is taken as soon as it is free
        self._local_reopen_timer = QTimer(self)
        self._local_reopen_timer.setInterval(LOCAL_REOPEN_EVERY_MS)
        self._local_reopen_timer.timeout.connect(self._try_reopen_local_library)
        if self.library.waiting_for_local():
            self._local_reopen_timer.start()

        self._relay = _BackgroundEventRelay()
        self._relay.controller_status_changed.connect(self._on_controller_status_change)
        self._relay.usb_changed.connect(self._on_usb_change)
        self._relay.track_loaded.connect(self._on_track_loaded)
        self._relay.player_changes_done.connect(self._on_player_changes_done)
        self._relay.grid_reanalysed.connect(self._on_grid_reanalysed)
        self._reanalysing: set[str] = set()
        self._relay.track_load_error.connect(self._notify_load_error)
        self._relay.preview_finished.connect(self._on_preview_finished)
        self._relay.preview_error.connect(self._on_preview_error)
        self._relay.ui_action.connect(self._on_controller_ui_action)
        self._relay.job_progress.connect(self._on_job_progress)
        self._relay.job_item_done.connect(self._on_job_item_done)
        self._relay.job_finished.connect(self._on_job_finished)
        self._relay.mix_video_done.connect(self._on_mix_video_done)
        self._relay.partner_event.connect(self._on_partner_event)
        # one background library job at a time (scan / import / bulk analysis)
        self._job_kind: str | None = None
        self._job_cancel = threading.Event()
        self._job_refresh_timer = QTimer(self)   # periodic list refresh while a scan runs
        self._job_refresh_timer.setInterval(3000)
        self._job_refresh_timer.timeout.connect(self._refresh_library_view_keep_scroll)

        # Constructed but not yet started: even with the signal relay marshaling their
        # callbacks onto the GUI thread, a device detected in the first few
        # milliseconds could still be delivered before _build_ui() below has created
        # the widgets the handlers touch (Qt processes queued signals on the next
        # event loop iteration, not before it, but better to not race it at all).
        # Start only after the UI is fully built.
        self.controller_manager = ControllerManager(
            mixer=self.audio_engine.mixer,
            settings=self.settings,
            on_status_change=self._relay.controller_status_changed.emit,
            on_ui_action=self._relay.ui_action.emit,
        )
        self.usb_watcher = UsbWatcher(on_change=self._relay.usb_changed.emit)

        self._grid_edit_mode: dict[str, bool] = {d: False for d in DECK_IDS}
        self._loaded_tracks: dict[str, tuple] = {}    # deck_id -> (track id, rel_path)
        self._loaded_info: dict[str, DeckInfo] = {}   # deck_id -> what the mix video shows for the loaded track
        self._mix_video: MixVideoRecorder | None = None
        self._partner: PartnerService | None = None
        self._partner_audio = PartnerAudio(self.audio_engine.samplerate)
        self._partner_audio.silence_speakers = self.settings.partner_silence_speakers
        self.audio_engine.partner_audio = self._partner_audio     # the engine hands it our master to send
        self.audio_engine.mixer.remote = self._partner_audio      # and the mixer takes the partner's from it
        self._partner_stats_at = 0.0
        self._partner_dialog: PartnerDialog | None = None
        self._partner_name_now = ""
        self._partner_sig = None
        self._partner_sent = 0.0
        self._deck_wave: dict[str, tuple] = {}           # deck id -> (overview, its s/col, duration, detail) of the loaded track
        self._partner_decks_on = False                   # a partner is connected: its decks 1, 2 are our decks 3, 4
        self._remote_decks: dict[str, RemoteDeckView] = {}   # our deck id (3, 4) -> the partner deck shown there
        self._peer_clock = PeerClock()
        self._partner_wave_sent: dict[str, str] = {}     # deck id -> track key already sent to the partner
        self._finishing_videos: list[MixVideoRecorder] = []
        self._saved_dialogs: list = []          # the "recording saved" notes that are open
        self._beat_cache: dict[str, tuple] = {}
        self._shown_auto_db: dict[str, float] = {}
        self._jog_scratching: set[str] = set()   # decks whose on-screen jog started a scratch
        self._pos_clock: dict[str, tuple[float, float]] = {}   # deck_id -> (position, time seen)
        self._motion_frame = 0
        self._cue_signature: dict[str, tuple] = {}   # deck_id -> last persisted cues/loop
        self._grid_seen: dict[str, tuple] = {}       # deck_id -> (grid signature, when first seen) while an edit settles
        # deck_id -> (track key, request number) of the load in flight; a repeated request
        # for the same track is ignored, a newer one for another track supersedes it
        self._loading: dict[str, tuple[tuple, int]] = {}
        self._load_seq = 0

        self._library_view = False    # library view (decks hidden); not remembered across launches (DEC-82)
        self._key_shortcuts: list[QShortcut] = []
        self._build_ui()
        self._refresh_library_view()
        # one-time background tag re-read for libraries scanned by an older tag reader
        # (album / artist / track number); started once the window is up
        self._retag_timer = QTimer(self)
        self._retag_timer.setSingleShot(True)
        self._retag_timer.timeout.connect(self._start_retag_if_needed)
        self._retag_timer.start(1500)
        self._update_controller_indicators()
        self._apply_key_bindings()
        self._esc_shortcut = QShortcut(QKeySequence(Qt.Key_Escape), self)      # Esc leaves library view
        self._esc_shortcut.activated.connect(self._leave_library_view_with_esc)
        # Re-open whatever output device the user picked last time (persisted in
        # settings.json) - without this, a previously-configured master output only
        # ever gets (re)opened when the user happens to open Preferences and click OK
        # again, so every fresh launch was silently producing no audio at all even
        # with a valid saved config.
        self._apply_output_settings()

        self.controller_manager.start()
        self.usb_watcher.start()

        self._ui_timer = QTimer(self)
        self._ui_timer.timeout.connect(self._refresh_deck_ui)
        self._ui_timer.start(UI_REFRESH_MS)
        # Separate fast timer for everything that moves: at the old single 66 ms tick
        # the waveforms scrolled at ~15 fps. PreciseTimer: the default coarse timer on
        # Windows can stretch a 16 ms interval noticeably.
        self._motion_timer = QTimer(self)
        self._motion_timer.setTimerType(Qt.PreciseTimer)
        self._motion_timer.timeout.connect(self._refresh_motion)
        self._motion_timer.start(MOTION_REFRESH_MS)

        self._audio_errors_seen = 0          # audio callback errors already said in the status bar
        self._audio_error_note = ""          # the text of that note while it may still be up
        self._clock_timer = QTimer(self)
        self._clock_timer.timeout.connect(self._refresh_clock)
        self._clock_timer.start(CLOCK_REFRESH_MS)
        self._refresh_clock()
        if self.settings.partner_enabled:
            QTimer.singleShot(0, self._partner_start)

        # another process (moum player) committing to the local library: reload when idle
        from .library_watch import ExternalChangeWatcher
        self._external_watch = ExternalChangeWatcher(self.library.poll_local_external_change,
                                                     self._library_idle, self._on_external_library_change,
                                                     parent=self, after_tick=self._idle_source_check)
        self._external_watch.start()

        # update check (updater.py): runs on a worker thread, started by finish_startup()
        self._update_checker = UpdateChecker(self)
        self._update_checker.finished.connect(self._on_update_result)
        self._update_manual = False
        self._available_release: updater.Release | None = None
        self._update_dialog: UpdateDialog | None = None

    # ---- deck color/letter helpers -----------------------------------------------------
    def _accent_for_deck(self, deck_id: str) -> str:
        """Identity colour of the controller driving this deck (S2 orange / DDJ blue);
        groove grey while no controller is on that deck pair."""
        slot_key = theme.DECK_SLOT_KEY[deck_id]
        if self.controller_manager.slot_connected(slot_key):
            return theme.controller_color(self.controller_manager.label_for_slot(slot_key), slot_key)
        return theme.GROOVE

    # ---- UI construction -----------------------------------------------------
    def _build_ui(self):
        self._build_menu_bar()

        self.stack = QStackedWidget()
        self.setCentralWidget(self.stack)

        self.main_page = QWidget()
        page_layout = QVBoxLayout(self.main_page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(0)
        self.header = HeaderWidget()
        self.header.deck_count_changed.connect(self._set_deck_count)
        self.header.layout_changed.connect(self._set_ui_layout)
        self.header.settings_clicked.connect(self._show_settings_menu)
        self.header.record_clicked.connect(self._toggle_recording)
        self.header.update_clicked.connect(self._show_update_dialog)
        self.clock_label = self.header.clock_label
        page_layout.addWidget(self.header)
        self.partner_strip = PartnerStrip()
        page_layout.addWidget(self.partner_strip)       # the partner's decks, only while connected
        self.partner_strip.changed.connect(self._refresh_partner_chip)
        self._content_host = QVBoxLayout()
        self._content_host.setContentsMargins(0, 0, 0, 0)
        page_layout.addLayout(self._content_host, 1)
        self.stack.addWidget(self.main_page)

        # ---- 1a beat-matching strip: one zoom lane per deck ------------------------------------
        self.wave_strip = _WaveStrip(theme.TILE, 24)
        self.wave_strip.on_resize = self._fit_lane_badges
        self.zoom_waveforms: dict[str, WaveformWidget] = {}
        self.zoom_row_widgets: dict[str, QWidget] = {}
        self._lane_badges: dict[str, Badge] = {}
        self._lane_bpm: dict[str, object] = {}
        strip_layout = QVBoxLayout(self.wave_strip)
        strip_layout.setContentsMargins(20, 16, 20, 16)
        self._strip_layout = strip_layout
        self._strip_spacing = strip_layout.spacing()
        for deck_id in DECK_IDS:
            lane = _TrackDropLane()
            lane.row_dropped.connect(lambda r, d=deck_id: self._on_track_row_dropped(r, d))
            row = QHBoxLayout(lane)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(16)
            badge = Badge(theme.DECK_LETTERS[deck_id], self._accent_for_deck(deck_id), 36)
            bpm = label("--", 14, 800)
            left = QWidget()
            left.setFixedWidth(100)
            ll = QHBoxLayout(left)
            ll.setContentsMargins(0, 0, 0, 0)
            ll.setSpacing(10)
            ll.addWidget(badge)
            ll.addWidget(bpm)
            ll.addStretch(1)
            wf = WaveformWidget(zoomed=True)
            wf.accent_color = self._accent_for_deck(deck_id)
            lane.waveform = wf
            row.addWidget(left)
            row.addWidget(wf, 1)
            self.zoom_waveforms[deck_id] = wf
            self.zoom_row_widgets[deck_id] = lane
            self._lane_badges[deck_id] = badge
            self._lane_bpm[deck_id] = bpm
            strip_layout.addWidget(lane, 1)

        # ---- decks -----------------------------------------------------
        self.deck_widgets: dict[str, DeckWidget] = {}
        for deck_id in DECK_IDS:
            dw = DeckWidget(theme.DECK_LETTERS[deck_id], accent_color=self._accent_for_deck(deck_id))
            self.deck_widgets[deck_id] = dw
            self._wire_deck_widget(deck_id, dw)

        # ---- mixer -----------------------------------------------------
        self.mixer_widget = MixerWidget(
            [theme.DECK_LETTERS[d] for d in DECK_IDS],
            accent_colors={theme.DECK_LETTERS[d]: self._accent_for_deck(d) for d in DECK_IDS},
        )
        for deck_id in DECK_IDS:
            self._wire_channel_strip(deck_id)
        self.mixer_widget.crossfader_curve_changed.connect(self._set_crossfader_curve)
        self.mixer_widget.crossfader_changed.connect(self._set_crossfader)
        self.mixer_widget.master_volume_changed.connect(
            lambda v: setattr(self.audio_engine.mixer, "master_gain", v))
        self.mixer_widget.limiter_toggled.connect(
            lambda on: setattr(self.audio_engine.mixer, "limiter_enabled", on))
        self.mixer_widget.fx_toggled.connect(self.audio_engine.mixer.fx.toggle)
        self.mixer_widget.master_knob.setValue(self.audio_engine.mixer.master_gain)
        self.headphone_buses = {}
        for slot_key in DECK_PAIRS:
            bus = self.mixer_widget.add_headphone_bus(slot_key)
            self.headphone_buses[slot_key] = bus
            bus.volume_changed.connect(lambda v, s=slot_key: self._set_headphone_volume(s, v))
            bus.mix_changed.connect(lambda v, s=slot_key: self._set_headphone_mix(s, v))

        # ---- library -----------------------------------------------------
        self.library_widget = LibraryWidget(DECK_IDS)
        self._selected_playlist_id = None
        self._last_playlist_id = None      # most recently used / created playlist (controller add target)
        self.library_widget.search_changed.connect(lambda _: self._refresh_library_list())
        self.library_widget.full_view_toggled.connect(self._toggle_library_view)
        self.library_widget.set_sort(self.settings.library_sort_key, self.settings.library_sort_desc)
        self.library_widget.sort_state_changed.connect(self._on_library_sort_changed)
        # a sort inside a playlist is not saved, but the row -> track mapping must follow it
        self.library_widget.view_order_changed.connect(self._sync_resolved_rows)
        self.library_widget.playlist_order_changed.connect(self._on_playlist_order_changed)
        self.library_widget.load_to_deck_requested.connect(self._on_load_to_deck)
        self.library_widget.scan_folder_requested.connect(self._on_scan_folder)
        self.library_widget.itunes_import_requested.connect(self._on_itunes_import)
        self.library_widget.analyze_tracks_requested.connect(self._on_analyze_tracks)
        self.library_widget.analyze_all_requested.connect(self._on_analyze_all)
        self.library_widget.job_cancel_requested.connect(self._on_job_cancel)
        self.library_widget.playlist_selected.connect(self._on_playlist_selected)
        self.library_widget.genre_edited.connect(self._on_genre_edited)
        self.library_widget.rating_changed.connect(self._on_rating_changed)
        self.library_widget.preview_requested.connect(self._on_preview_requested)
        self.library_widget.new_playlist_requested.connect(self._on_new_playlist_requested)
        self.library_widget.rename_playlist_requested.connect(self._on_rename_playlist_requested)
        self.library_widget.delete_playlist_requested.connect(self._on_delete_playlist_requested)
        self.library_widget.duplicate_playlist_requested.connect(self._on_duplicate_playlist_requested)
        self.library_widget.add_to_playlist_requested.connect(self._on_add_to_playlist_requested)
        self.library_widget.tracks_dropped_on_playlist.connect(self._on_tracks_dropped_on_playlist)
        self.library_widget.deck_dropped_on_playlist.connect(self._add_deck_track_to_playlist)
        self.library_widget.remove_from_playlist_requested.connect(self._on_remove_from_playlist)
        export_sig = getattr(self.library_widget, "export_setlist_requested", None)   # added by the library widget
        if export_sig is not None:
            export_sig.connect(self._on_export_setlist_requested)

        self.deck_strip = DeckStrip(DECK_IDS)        # slim deck status, library view only
        self.deck_strip.track_row_dropped.connect(lambda row, d: self._on_track_row_dropped(row, d))
        for deck_id in DECK_IDS:
            self.deck_strip.set_accent(deck_id, self._accent_for_deck(deck_id))
        self.deck_strip.hide()

        # parking spot for parts the current layout doesn't use
        self._stash = QWidget(self)
        self._stash.hide()
        self._content: QWidget | None = None

        self.settings_page: SettingsPage | None = None
        self.setup_page = None
        self.onboarding_page = None
        self._apply_layout()
        self._apply_waveform_zoom()

    def _four(self) -> bool:
        """Four decks on screen: as set, and always while a partner is connected (its two are decks 3 and 4)."""
        return self.settings.deck_count == 4 or self._partner_decks_on

    def _local_deck_ids(self) -> list[str]:
        """Our own decks that are in use (the partner's stand in for 3 and 4 while it is connected)."""
        if self._partner_decks_on:
            return ["1", "2"]
        return DECK_IDS if self.settings.deck_count == 4 else ["1", "2"]

    def _lane_badge_size(self, strip_height: int) -> int:
        lanes = 4 if self._four() else 2
        full = 28 if lanes == 4 else 36
        m = self._strip_layout.contentsMargins()
        gap = self._strip_layout.spacing()
        lane_h = (strip_height - m.top() - m.bottom() - gap * (lanes - 1)) / lanes   # margins, lane gaps
        return int(max(14, min(full, lane_h)))

    def _fit_lane_badges(self, strip_height: int):
        size = self._lane_badge_size(strip_height)
        for badge in self._lane_badges.values():
            if badge._size != size:
                badge.set_size(size)
        # thin lanes (4 decks on a short screen): the BPM beside the badge steps down with it
        px = 14 if size >= 22 else (12 if size >= 17 else 10)
        for bpm in self._lane_bpm.values():
            if bpm.font().pixelSize() != px:
                bpm.setFont(theme.font(px, 800))

    def _apply_layout(self):
        """(Re)arrange the shared parts for the current layout (columns/rows) and deck
        count (2/4). Parts are reparented, never recreated, so state and wiring survive."""
        four = self._four()
        rows = self.settings.ui_layout == "rows"
        visible = DECK_IDS if four else ["1", "2"]
        variant = ("row_compact" if four else "row") if rows else ("column_compact" if four else "column")
        for w in [self.wave_strip, *self.deck_widgets.values(), self.mixer_widget, self.library_widget]:
            w.setParent(self._stash)
        for deck_id, dw in self.deck_widgets.items():
            dw.set_variant(variant)
            dw.set_remote(deck_id in self._remote_decks)
        for deck_id in DECK_IDS:
            on = deck_id in visible
            self.zoom_row_widgets[deck_id].setVisible(on)
            self._lane_badges[deck_id].set_size(self._lane_badge_size(self.wave_strip.height() or 999))
        own = [d for d in visible if d not in self._remote_decks]     # a track cannot be loaded onto the partner's deck
        self.library_widget.visible_deck_ids = own

        order = ["C", "A", "B", "D"] if four else ["A", "B"]          # the mixer widget puts the partner's in C and D
        master_width = {(False, False): 150, (False, True): 130, (True, False): 130, (True, True): 110}[(rows, four)]
        self.mixer_widget.set_channel_order(order, master_width)
        self.mixer_widget.set_deck_letters("A · C" if four else "A", "B · D" if four else "B")
        self.headphone_buses["slot2"].setVisible(four)

        content = QWidget()
        outer = QVBoxLayout(content)
        outer.setContentsMargins(24, 0, 24, 24)
        outer.setSpacing(16)
        outer.addWidget(self.deck_strip)         # shown in library view only
        # the deck area (everything but the library) is one widget so a splitter can divide it
        # from the library
        top = QWidget()
        top_layout = QVBoxLayout(top)
        top_layout.setContentsMargins(0, 0, 0, 0)
        top_layout.setSpacing(16)
        self._outer_layout = outer
        self._gap_layouts = [top_layout]
        if rows:
            mid = QHBoxLayout()
            mid.setSpacing(16)
            decks = QVBoxLayout()
            decks.setSpacing(16)
            self._gap_layouts += [mid, decks]
            for deck_id in visible:
                decks.addWidget(self.deck_widgets[deck_id], 1)
            mid.addLayout(decks, 1)
            self.mixer_widget.setFixedWidth((456 if four else 400) + self.mixer_widget.remote_extra_width())
            mid.addWidget(self.mixer_widget)
            top_layout.addLayout(mid, 1)
            self.library_widget.setMinimumHeight(160)
            weights = (560, 376)
        else:
            top_layout.addWidget(self.wave_strip, 200)
            mid = QHBoxLayout()
            mid.setSpacing(16)
            self._gap_layouts.append(mid)
            for column in (["1", "3"], ["2", "4"]):
                col = QVBoxLayout()
                col.setSpacing(16)
                self._gap_layouts.append(col)
                for deck_id in column:
                    if deck_id in visible:
                        col.addWidget(self.deck_widgets[deck_id], 1)
                mid.addLayout(col, 1)
                if column[0] == "1":
                    # 2 decks: knob labels sit under the knobs, so the mixer can be
                    # narrower than the 4-deck one and the decks get the width
                    extra = self.mixer_widget.remote_extra_width()
                    if four:
                        self.mixer_widget.setMaximumWidth(600 + extra)
                        self.mixer_widget.setMinimumWidth(500 + extra)
                    else:
                        self.mixer_widget.setMinimumWidth(0)
                        self.mixer_widget.setMaximumWidth(16777215)
                        self.mixer_widget.setFixedWidth(400 + extra)
                    mid.addWidget(self.mixer_widget)
            top_layout.addLayout(mid, 440)
            self.library_widget.setMinimumHeight(128)
            weights = (640, 280)
        self.library_widget.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._top = top
        self.library_splitter = LibrarySplitter(top, self.library_widget, weights)
        self.library_splitter.default_min_library = lambda: self.library_widget.height_for_rows(self.LIBRARY_ROWS)
        self.library_splitter.set_library_height(self.settings.library_heights.get(self._library_height_key()))
        self.library_splitter.library_height_changed.connect(self._on_library_height_changed)
        self.library_splitter.reset_requested.connect(self._on_library_height_reset)
        outer.addWidget(self.library_splitter, 1)
        for w in [self.wave_strip, *self.deck_widgets.values(), self.mixer_widget, self.library_widget]:
            if w.parent() is not self._stash:
                w.show()
        for deck_id, dw in self.deck_widgets.items():
            if deck_id not in visible:
                dw.hide()

        if self._content is not None:
            self._content_host.removeWidget(self._content)
            self._content.deleteLater()
        self._content_host.addWidget(content)
        content.show()   # added after the window was shown -> not shown automatically
        self._content = content
        self.deck_strip.set_visible_decks(own)
        self._apply_library_view()
        # below its natural size: fits shorter screens (it trims its meters / margins to fit)
        self.mixer_widget.setMinimumHeight(276 if not rows and not four else 340)
        self.header.set_mode(4 if four else 2, self.settings.ui_layout)
        self._short_screen = None
        self._apply_short_screen()
        for key, action in getattr(self, "deck_layout_actions", {}).items():
            action.setChecked(key == str(4 if four else 2))
        if getattr(self, "audio_engine", None) is not None and getattr(self, "settings", None) is not None:
            self._apply_deck_outputs(only_if_changed=True)      # the DAW outputs follow the decks on show

    # below this window height (1366x768 and other laptop screens) the gaps, the header and
    # the strip margins tighten so the library keeps more rows
    SHORT_HEIGHT = 800
    LIBRARY_ROWS = 5         # rows the library keeps by default when the decks can spare the height

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        if hasattr(self, "header"):
            self._apply_short_screen()

    def _apply_short_screen(self):
        h = self.height()
        # the 104px design header only when there is height to spare
        self.header.setFixedHeight(104 if h >= 1000 else (56 if h < self.SHORT_HEIGHT else 76))
        short = h < self.SHORT_HEIGHT
        if short == getattr(self, "_short_screen", None):
            return
        self._short_screen = short
        gap = 10 if short else 16
        outer = getattr(self, "_outer_layout", None)
        if outer is not None:
            outer.setContentsMargins(24, 0, 24, 8 if short else 24)
            outer.setSpacing(gap)
        for lay in getattr(self, "_gap_layouts", []):
            lay.setSpacing(gap)
        v = 8 if short else 16
        self._strip_layout.setContentsMargins(20, v, 20, v)
        # thinner margins give the lanes the height back: a short strip's lanes are still
        # taller than the full-size strip's were
        four = self._four()
        self.wave_strip.setMinimumHeight((80 if four else 60) if short else (100 if four else 80))
        self._strip_layout.setSpacing(4 if short else self._strip_spacing)
        self._fit_lane_badges(self.wave_strip.height() or 999)
        self.library_widget.set_short(short)
        self.partner_strip.set_short(short)

    def _refresh_partner_chip(self):
        text = self.partner_strip.chip_text()
        self.header.partner_chip.setText(text)
        self.header.partner_chip.setVisible(bool(text))

    ZOOM_STEPS = [1, 2, 4, 8, 12, 16, 24, 32, 48, 64, 96, 128]

    def _zoom_waveforms(self, step: int):
        """Change the zoomed waveform width (beats per lane) on every lane; saved."""
        steps = self.ZOOM_STEPS
        current = self.settings.waveform_zoom_beats
        i = min(range(len(steps)), key=lambda k: abs(steps[k] - current))
        i = max(0, min(len(steps) - 1, i + step))
        self.settings.waveform_zoom_beats = steps[i]
        self._apply_waveform_zoom()
        self.notify(tr("Waveform: {n} beats", n=steps[i]), "info")
        self.settings.save()

    def _apply_waveform_zoom(self):
        views = list(self.zoom_waveforms.values()) + [dw.zoom_waveform for dw in self.deck_widgets.values()]
        for view in views:
            view.zoom_beats = self.settings.waveform_zoom_beats
            view.zoom_changed = self._zoom_waveforms
            view.update()

    def _set_deck_count(self, count: int):
        if count not in (2, 4) or count == self.settings.deck_count:
            self.header.set_mode(4 if self._four() else 2, self.settings.ui_layout)
            return
        self.settings.deck_count = count
        self.settings.save()
        self._apply_layout()           # (while a partner is connected the window stays at four decks)

    def _set_ui_layout(self, layout: str):
        if layout not in ("columns", "rows") or layout == self.settings.ui_layout:
            return
        self.settings.ui_layout = layout
        self.settings.save()
        self._apply_layout()

    # ---- library size / library view (DEC-82) -------------------------------------------------
    def _library_height_key(self) -> str:
        return f"{self.settings.ui_layout}{4 if self._four() else 2}"

    def _save_settings_safely(self):
        """settings.json can be locked for a moment (antivirus, sync client): never raise into a Qt slot."""
        try:
            self.settings.save()
        except OSError:
            logger.warning("could not save settings", exc_info=True)

    def _on_library_height_changed(self, height: int):
        """The user dragged the handle: remember the library height for this layout."""
        self.settings.library_heights[self._library_height_key()] = int(height)
        self._save_settings_safely()

    def _on_library_height_reset(self):
        self.settings.library_heights.pop(self._library_height_key(), None)
        self._save_settings_safely()

    @property
    def library_view(self) -> bool:
        return self._library_view

    def _toggle_library_view(self):
        self._set_library_view(not self._library_view)

    def _set_library_view(self, on: bool):
        """Library view: the decks, mixer and waveform strip are hidden and the library takes the
        whole window under the header, with a slim status strip per deck on top. Audio, the
        controllers and playback are not touched. Not saved: every launch starts in the normal view."""
        on = bool(on)
        if on == self._library_view:
            self._apply_library_view()
            return
        self._library_view = on
        self._apply_library_view()
        self.notify(tr("Library view - press Esc or BACK to return") if on else "", "info")

    def _apply_library_view(self):
        on = self._library_view
        self._top.setVisible(not on)
        self.deck_strip.setVisible(on)
        self.library_widget.set_full_view(on)
        action = getattr(self, "library_view_action", None)
        if action is not None and action.isChecked() != on:
            action.blockSignals(True)
            action.setChecked(on)
            action.blockSignals(False)
        if on:
            self._refresh_deck_strip()
        else:
            self.library_splitter.apply_height()

    def _leave_library_view_with_esc(self):
        if self._library_view and self.stack.currentWidget() is self.main_page:
            self._set_library_view(False)

    def _refresh_deck_strip(self):
        for deck_id in self.deck_strip.visible_ids:
            snap = self.audio_engine.mixer.snapshot(deck_id)
            dw = self.deck_widgets[deck_id]
            dur = snap.duration_sec or 0.0
            self.deck_strip.set_deck(
                deck_id, title=getattr(dw, "_title", "") if snap.loaded else "",
                bpm=snap.effective_bpm or 0.0, remain=snap.remaining_sec, loaded=bool(snap.loaded),
                fraction=(snap.position_sec / dur) if dur else 0.0, playing=bool(snap.playing),
                warning=bool(0 < snap.remaining_sec < 30 and snap.playing))

    def _set_ui_theme(self, name: str):
        """Light / dark, applied live (no restart): the palette is swapped and every
        existing widget re-coloured by ui/theme_apply.py; the choice is saved."""
        name = theme.normalize(name)
        self.settings.ui_theme = name
        self.settings.save()
        if switch_theme(name):
            self.setStyleSheet(theme.STYLESHEET)
            self.notices.recolor()
            self.notify(tr("Dark mode") if name == "dark" else tr("Light mode"), "info")
        if hasattr(self, "dark_mode_action") and self.dark_mode_action.isChecked() != (name == "dark"):
            self.dark_mode_action.blockSignals(True)
            self.dark_mode_action.setChecked(name == "dark")
            self.dark_mode_action.blockSignals(False)
        if self.settings_page is not None:
            self.settings_page.set_theme_choice(name)

    def _show_master_info(self):
        info = self._master_info
        if info is None:
            return
        owner, auto, frames, ms = info
        text = (tr("Auto · {frames} · {ms} ms", frames=frames, ms=f"{ms:.1f}") if auto
                else tr("{frames} · {ms} ms", frames=frames, ms=f"{ms:.1f}"))
        self.header.set_master(owner, text)
        self.mixer_widget.master_out_label.setText(tr("Out · {owner}", owner=owner))

    def _set_ui_language(self, code: str):
        """English / Japanese, applied live: menus are rebuilt, labels re-translated in place,
        the Settings page rebuilt; pages that are not on screen are dropped and rebuilt (in the
        new language) the next time they open. The choice is saved."""
        code = i18n.normalize(code)
        old = i18n.language()
        self.settings.ui_language = code
        self.settings.save()
        for key, action in getattr(self, "language_actions", {}).items():
            action.blockSignals(True)
            action.setChecked(key == code)
            action.blockSignals(False)
        if not i18n.set_language(code):
            return
        i18n.apply_qt_translator()
        self._retranslate(old)

    def _retranslate(self, old_language: str):
        from PySide6.QtWidgets import QMenu

        menu_bar = self.menuBar()
        for menu in menu_bar.findChildren(QMenu):
            menu.deleteLater()
        menu_bar.clear()
        self._build_menu_bar()
        for key, action in self.deck_layout_actions.items():
            action.setChecked(key == str(4 if self._four() else 2))
        i18n.retranslate_widgets(old_language)
        for dw in self.deck_widgets.values():
            dw.retranslate()
        self.header.set_mode(4 if self._four() else 2, self.settings.ui_layout)
        self.library_widget.retranslate()
        self._update_controller_indicators()
        self._show_master_info()
        self._refresh_library_view_keep_scroll()      # sidebar names
        self.notices.clear()
        for attr in ("setup_page", "onboarding_page"):
            page = getattr(self, attr)
            if page is not None and self.stack.currentWidget() is not page:
                self.stack.removeWidget(page)
                dispose(page)
                setattr(self, attr, None)
        if self.settings_page is not None:
            # rebuilt on the next event-loop turn: the click that got us here came from a widget of that page
            QTimer.singleShot(0, lambda: self.settings_page is not None and self.settings_page.load(self.settings))

    def _set_deck_layout(self, mode: str):  # legacy entry point ("2" / "4")
        self._set_deck_count(int(mode))

    def _show_main(self):
        self.stack.setCurrentWidget(self.main_page)

    def _build_menu_bar(self):
        menu_bar = self.menuBar()

        file_menu = menu_bar.addMenu(tr("&File"))
        file_menu.addAction(tr("Scan folder..."), self._prompt_scan_folder)
        file_menu.addAction(tr("Import iTunes/Music..."), self._prompt_itunes_import)
        file_menu.addAction(tr("Analyze all (unanalysed)"), self._on_analyze_all)
        file_menu.addSeparator()
        file_menu.addAction(tr("Export library as CSV..."), self._export_library_csv)
        file_menu.addAction(tr("Export setlist image..."), self._export_setlist_from_menu)
        file_menu.addAction(tr("Export play history image..."), self._export_history_image)
        file_menu.addSeparator()
        file_menu.addAction(tr("Start / stop recording"), self._toggle_recording)
        file_menu.addAction(tr("Rec settings..."), self._open_mix_video_dialog)
        file_menu.addSeparator()
        self.exit_action = file_menu.addAction(tr("Exit"), self.close)

        edit_menu = menu_bar.addMenu(tr("&Edit"))
        edit_menu.addAction(tr("Controller Setup..."), self._open_controller_setup_dialog)
        edit_menu.addAction(tr("Key Config..."), self._open_key_config_dialog)
        self.settings_action = edit_menu.addAction(tr("Settings..."), self._open_settings_dialog)

        workspace_menu = menu_bar.addMenu(tr("&Workspace"))
        self.deck_layout_actions: dict[str, object] = {}
        for key, text in (("2", tr("2 Decks")), ("4", tr("4 Decks"))):
            action = workspace_menu.addAction(text)
            action.setCheckable(True)
            action.triggered.connect(lambda _checked=False, k=key: self._set_deck_count(int(k)))
            self.deck_layout_actions[key] = action
        workspace_menu.addSeparator()
        for key, text in (("columns", tr("Columns layout (1a)")), ("rows", tr("Rows layout (1b)"))):
            workspace_menu.addAction(text, lambda k=key: self._set_ui_layout(k))
        workspace_menu.addSeparator()
        zoom_in = workspace_menu.addAction(tr("Waveform zoom in"), lambda: self._zoom_waveforms(-1))
        zoom_in.setShortcut(QKeySequence("Ctrl+="))
        zoom_out = workspace_menu.addAction(tr("Waveform zoom out"), lambda: self._zoom_waveforms(1))
        zoom_out.setShortcut(QKeySequence("Ctrl+-"))
        workspace_menu.addSeparator()
        self.library_view_action = workspace_menu.addAction(tr("Library view"))
        self.library_view_action.setCheckable(True)
        self.library_view_action.setChecked(getattr(self, "_library_view", False))
        self.library_view_action.setShortcut(QKeySequence("Ctrl+L"))
        self.library_view_action.toggled.connect(self._set_library_view)
        workspace_menu.addSeparator()
        self.dark_mode_action = workspace_menu.addAction(tr("Dark mode"))
        self.dark_mode_action.setCheckable(True)
        self.dark_mode_action.setChecked(theme.current_name() == "dark")
        self.dark_mode_action.setShortcut(QKeySequence("Ctrl+Shift+D"))
        self.dark_mode_action.toggled.connect(lambda on: self._set_ui_theme("dark" if on else "light"))
        language_menu = workspace_menu.addMenu(tr("Language"))
        self.language_actions: dict[str, object] = {}
        for code, name in i18n.LANGUAGES:
            action = language_menu.addAction(name)       # language names stay in their own language
            action.setCheckable(True)
            action.setChecked(code == i18n.language())
            action.triggered.connect(lambda _checked=False, c=code: self._set_ui_language(c))
            self.language_actions[code] = action

        help_menu = menu_bar.addMenu(tr("&Help"))
        help_menu.addAction(tr("Setup guide..."), self.show_onboarding)
        help_menu.addAction(tr("Check for updates..."), self.check_for_updates_now)
        self.about_action = help_menu.addAction(tr("About moum deck"), self._show_about_dialog)
        help_menu.addAction(tr("macOS permissions..."), self._show_macos_permissions_dialog)
        self._set_menu_roles(menu_bar)

    def _set_menu_roles(self, menu_bar):
        """macOS moves menu items into the application menu by their text (Qt's default
        TextHeuristicRole): "Setup guide..." / "Controller Setup..." were taken for
        "Preferences..." and opened the setup guide. Every item gets an explicit role: only
        Settings is Preferences (⌘,), About and Exit move to the app menu, nothing else."""
        from PySide6.QtGui import QAction
        from PySide6.QtWidgets import QMenu

        for menu in menu_bar.findChildren(QMenu):
            for action in menu.actions():
                action.setMenuRole(QAction.MenuRole.NoRole)
        self.settings_action.setMenuRole(QAction.MenuRole.PreferencesRole)
        self.about_action.setMenuRole(QAction.MenuRole.AboutRole)
        self.exit_action.setMenuRole(QAction.MenuRole.QuitRole)

    def _refresh_clock(self):
        self.header.refresh_clock()
        self._check_audio_errors()

    @property
    def notices(self) -> Notices:
        """The status bar's notices in four levels (ui/notices.py)."""
        n = self.__dict__.get("_notices_obj")
        if n is None:
            n = self._notices_obj = Notices(self.statusBar())
        return n

    def notify(self, text: str, level: str = "info", ms: int | None = None) -> bool:
        """One line on the status bar: level info / done / warn / error (colour and time
        follow the level; a warning or an error is not written over by a lighter notice)."""
        return self.notices.show(text, level, ms)

    def _check_audio_errors(self):
        """Once a second: blocks the audio callback had to replace with silence (an error while
        rendering) are said in the status bar, so a silent master is never a mystery. Another
        message on the bar is never written over: the count waits and is said once the bar is
        free (or still shows this note). The details are in the log."""
        engine = self.audio_engine
        count = engine.callback_errors
        seen = self._audio_errors_seen
        if count <= seen:
            return
        bar = self.statusBar()
        if bar.currentMessage() not in ("", self._audio_error_note):
            return                                       # someone else's message: say it later
        self._audio_errors_seen = count
        self._audio_error_note = tr(
            "Audio error: {n} blocks played as silence ({msg}). Details are in the log.",
            n=count - seen, msg=engine.last_callback_error or "?")
        self.notify(self._audio_error_note, "error", AUDIO_ERROR_MESSAGE_MS)

    def _prompt_scan_folder(self):
        folder = QFileDialog.getExistingDirectory(self, tr("Select a folder to scan"))
        if folder:
            self._on_scan_folder(folder)

    def _prompt_itunes_import(self):
        path, _ = QFileDialog.getOpenFileName(self, tr("Select iTunes/Music Library.xml"), filter="XML (*.xml)")
        if path:
            self._on_itunes_import(path)

    def _export_library_csv(self):
        from ..library.export import export_tracks_csv

        path, _ = QFileDialog.getSaveFileName(self, tr("Export library as CSV"),
                                              str(Path.home() / "moum_deck_library.csv"), filter="CSV (*.csv)")
        if not path:
            return
        tracks = [r.track for r in self._resolved_by_row]
        try:
            export_tracks_csv(tracks, Path(path))
        except OSError as exc:
            self._warn(tr("Export library"), tr("Could not write {path}:\n{exc}", path=path, exc=exc))
            return
        self.notify(tr("Exported {n} tracks to {path}", n=len(tracks), path=path), "done")

    # ---- setlist image export (DEC-58) ----------------------------------------------------
    @staticmethod
    def _setlist_track_dict(t: Track) -> dict:
        return {"title": t.title or Path(t.rel_path).stem, "artist": t.artist, "album": t.album,
                "bpm": t.bpm, "key": t.musical_key, "duration": t.duration_sec}

    def _open_setlist_dialog(self, title: str, tracks: list[Track]):
        from .setlist_image import SetlistExportDialog

        if not tracks:
            QMessageBox.information(self, tr("Export setlist image"), tr('"{title}" has no tracks yet.', title=title))
            return
        SetlistExportDialog(title, [self._setlist_track_dict(t) for t in tracks], self).exec()

    def _on_export_setlist_requested(self, playlist_id):
        store, _ = self.library.stores["local"]
        playlist = next((p for p in store.list_playlists() if p.id == playlist_id), None)
        if playlist is None:
            return
        tracks = [t for t in (store.get_track(tid) for tid in playlist.track_ids) if t is not None]
        self._open_setlist_dialog(playlist.name, tracks)

    def _export_setlist_from_menu(self):
        store, _ = self.library.stores["local"]
        playlists = store.list_playlists()
        if not playlists:
            QMessageBox.information(self, tr("Export setlist image"), tr("Create a playlist first."))
            return
        pid = self._selected_playlist_id
        if pid is None or not any(p.id == pid for p in playlists):
            from PySide6.QtWidgets import QInputDialog

            names = [p.name for p in playlists]
            name, ok = QInputDialog.getItem(self, tr("Export setlist image"), tr("Playlist:"), names, 0, False)
            if not ok:
                return
            pid = playlists[names.index(name)].id
        self._on_export_setlist_requested(pid)

    def _export_history_image(self):
        """The most recent play session (plays less than 3 h apart), oldest first."""
        from datetime import datetime, timedelta

        rows = self.library.history(limit=200)       # newest first, every store (USB plays too)
        session: list[Track] = []
        last = None
        for store_key, track_id, played_at in rows:
            store = self.library.stores[store_key][0]
            try:
                when = datetime.fromisoformat(played_at)
            except ValueError:
                when = None
            if last is not None and when is not None and last - when > timedelta(hours=3):
                break
            last = when or last
            track = store.get_track(track_id)
            if track is not None:
                session.append(track)
        session.reverse()
        self._open_setlist_dialog(tr("Play history"), session)

    def _open_key_config_dialog(self):
        from .key_config_dialog import KeyConfigDialog

        current = self.settings.key_bindings or DEFAULT_BINDINGS
        dialog = KeyConfigDialog(current, self)
        if dialog.exec():
            self.settings.key_bindings = dialog.bindings
            self.settings.save()
            self._apply_key_bindings()

    def _apply_key_bindings(self):
        for shortcut in self._key_shortcuts:
            shortcut.setParent(None)
        self._key_shortcuts = []
        for key_text, target in (self.settings.key_bindings or DEFAULT_BINDINGS).items():
            deck_id, _, action_name = target.partition(":")
            if deck_id not in self.audio_engine.mixer.decks:
                continue
            shortcut = QShortcut(QKeySequence(key_text), self)
            # ApplicationShortcut (not the default WindowShortcut) so a DJ mid-set
            # doesn't lose keyboard control just because focus is on a text field or a
            # child widget somewhere in the deck/library view.
            shortcut.setContext(Qt.ApplicationShortcut)
            shortcut.activated.connect(lambda d=deck_id, a=action_name: self._run_key_action(d, a))
            self._key_shortcuts.append(shortcut)

    def _run_key_action(self, deck_id: str, action_name: str):
        if deck_id in self.audio_engine.mixer.suspended:
            return          # decks 3 and 4 are the partner's while connected: our hidden ones do not move
        deck = self.audio_engine.mixer.decks[deck_id]
        if action_name == "play_pause":
            deck.play_pause_toggle()
        elif action_name == "cue":
            # a key shortcut only fires on press: act like a quick CUE tap
            deck.cue_button_press()
            deck.cue_button_release()
        elif action_name == "sync":
            self._sync_deck(deck_id)
        elif action_name == "keylock_toggle":
            deck.set_keylock(not deck.keylock)
        elif action_name.startswith("hotcue_"):
            # a key only reports the press: behave like a quick tap on the pad
            idx = int(action_name.rsplit("_", 1)[1])
            self._trigger_or_set_hotcue(deck_id, idx)
            deck.hot_cue_release(idx)

    def _open_controller_setup_dialog(self, controller_id: str = ""):
        """Controller Setup page (Settings › Calibrate…, Edit menu). Done returns to
        wherever it was opened from."""
        from .controller_setup_dialog import ControllerSetupPage

        if self.setup_page is None:
            self.setup_page = ControllerSetupPage(self.controller_manager)
            self.setup_page.done.connect(self._close_controller_setup)
            self.stack.addWidget(self.setup_page)
        self._setup_return_to = self.stack.currentWidget()
        self.stack.setCurrentWidget(self.setup_page)
        if controller_id:
            self.setup_page.select_controller(controller_id)

    def _close_controller_setup(self):
        back = getattr(self, "_setup_return_to", None) or self.main_page
        if back is self.settings_page and self.settings_page is not None:
            self.settings_page.load(self.settings)
        self.stack.setCurrentWidget(back)
        self._update_controller_indicators()

    # ---- first-run setup guide (ui/onboarding.py) ---------------------------------
    def _warn(self, title: str, text: str):
        """QMessageBox.warning, but queued until start-up has finished (see __init__)."""
        if not self._startup_done:
            if (title, text) not in self._deferred_warnings:
                self._deferred_warnings.append((title, text))
            return
        QMessageBox.warning(self, title, text)

    def finish_startup(self):
        """Called by main.py once the window is shown and the splash is gone: show what went
        wrong while starting, then the first-run guide if needed."""
        self._startup_done = True
        self._startup_done_at = time.monotonic()
        pending, self._deferred_warnings = self._deferred_warnings, []
        for title, text in pending:
            QMessageBox.warning(self, title, text)
        self.start_onboarding_if_needed()
        self.start_update_check_if_due()
        threading.Thread(target=updater.clean_update_dir, daemon=True, name="moum-update-cleanup").start()

    def start_onboarding_if_needed(self):
        """Called once after the window is shown (main.py): a fresh install, or a settings
        file with nothing configured yet, gets the guide; configured users do not."""
        if not self.settings.onboarding_done:
            self.show_onboarding()

    def show_onboarding(self):
        """Open the setup guide from its first step (also Help > Setup guide...)."""
        from .onboarding import OnboardingPage

        if self.onboarding_page is None:
            self.onboarding_page = OnboardingPage(self.settings, self.controller_manager)
            self.onboarding_page.finished.connect(self._close_onboarding)
            self.onboarding_page.skipped.connect(self._close_onboarding)
            self.onboarding_page.audio_committed.connect(self._on_onboarding_audio)
            self.onboarding_page.calibrate_requested.connect(self._open_controller_setup_dialog)
            self.onboarding_page.scan_folder_requested.connect(self._onboarding_scan_folder)
            self.onboarding_page.itunes_import_requested.connect(self._prompt_itunes_import)
            self.stack.addWidget(self.onboarding_page)
        self.onboarding_page.settings = self.settings
        self.onboarding_page.go_to(0)
        self.stack.setCurrentWidget(self.onboarding_page)

    def _close_onboarding(self):
        self.settings.onboarding_done = True
        self.settings.save()
        self._show_main()
        self._update_controller_indicators()

    def _on_onboarding_audio(self):
        self.settings.save()
        self._update_controller_indicators()
        self._apply_output_settings()

    def _onboarding_scan_folder(self):
        folder = QFileDialog.getExistingDirectory(self, tr("Select a folder to scan"))
        if folder:
            self._on_scan_folder(folder)
            self.onboarding_page.add_library_source(folder)

    # ---- updates (updater.py, ui/update_dialog.py) -----------------------------------
    def start_update_check_if_due(self) -> bool:
        """Start-up check on a worker thread, on every start (one small request to GitHub) so a
        new release is offered the first time moum deck opens after it is published: only when
        switched on and a repository is configured. Never blocks, never complains (offline is
        normal)."""
        s = self.settings
        self._report_finished_update()
        if not (s.check_updates and updater.configured_repo()):
            return False
        return self._update_checker.start(updater.configured_repo(), self._app_version())

    def _report_finished_update(self):
        """First start after an in-app update: say whether it took."""
        pending = self.settings.pending_update_version
        if not pending:
            return
        self.settings.pending_update_version = ""
        try:
            self.settings.save()
        except OSError:
            logger.exception("could not clear the pending update")
        current = self._app_version()
        if updater.parse_version(current) is not None and not updater.is_newer(pending, current):
            self.notify(tr("Updated to moum deck {version}.", version=current), "done")
        else:
            QMessageBox.information(
                self, tr("Update"),
                tr("The update to moum deck {new} did not finish - this is still {old}. You can try again "
                   "from Help > Check for updates...", new=pending, old=current))

    @staticmethod
    def _app_version() -> str:
        from .. import __version__
        return __version__

    def check_for_updates_now(self):
        """Help > Check for updates...: like the start-up check, but it always says what it found."""
        repo = updater.configured_repo()
        if not repo:
            QMessageBox.information(self, tr("Check for updates"),
                                    tr("Update checks are not set up in this build."))
            return
        self._update_manual = True
        self.notify(tr("Checking for updates..."), "info")
        self._update_checker.start(repo, self._app_version())

    def _on_update_result(self, result):
        manual, self._update_manual = self._update_manual, False
        if result.status in ("update", "current"):   # not on errors / "no release found": try again next start
            self.settings.last_update_check = time.time()
            try:
                self.settings.save()
            except OSError:
                logger.exception("could not save the update check time")
        if result.status == "update" and result.release is not None:
            release = result.release
            if updater.is_skipped(release.version, self.settings.skipped_update_version) and not manual:
                return
            self._available_release = release
            self.header.set_update_available(release.version)
            self.notify(tr("moum deck {new} is available — you have {old}.", new=release.version,
                   old=self._app_version()), "warn")
            if manual:
                self._show_update_dialog(activate=True)
            else:
                self._show_update_dialog_when_ready()
        elif manual:
            if result.status == "current":
                QMessageBox.information(self, tr("Check for updates"),
                                        tr("You're up to date (moum deck {version}).", version=self._app_version()))
            elif result.status == "not_found":
                QMessageBox.information(self, tr("Check for updates"),
                                        tr("No release was found in the update repository. Please check the "
                                           "update settings of this build."))
            elif result.status == "disabled":
                QMessageBox.information(self, tr("Check for updates"),
                                        tr("Update checks are not set up in this build."))
            elif getattr(result, "rate_limited", False):
                when = getattr(result, "retry_at", 0.0)
                text = (tr("GitHub only answers 60 update checks an hour from one connection, and that limit has "
                           "been reached. Please try again after {time}.",
                           time=time.strftime("%H:%M", time.localtime(when)))
                        if when > time.time() else
                        tr("GitHub only answers 60 update checks an hour from one connection, and that limit has "
                           "been reached. Please try again in a while."))
                QMessageBox.information(self, tr("Check for updates"), text)
            else:
                QMessageBox.information(self, tr("Check for updates"),
                                        tr("Could not reach GitHub. Check your internet connection and try again."))

    def _live_reason(self) -> str | None:
        if self.audio_engine.recorder.is_recording:
            return tr("A recording is running.")
        if any(d.playing for d in self.audio_engine.mixer.decks.values()):
            return tr("A deck is playing.")
        return None

    def _show_update_dialog(self, activate: bool = True):
        release = self._available_release
        if release is None:
            return
        dlg = self._update_dialog
        if dlg is not None and (dlg.busy() or dlg.release.version == release.version):
            pass            # same version, or a download / verified installer is in hand: keep this dialog
        else:
            if dlg is not None:
                dlg._cancel.set()
                dlg.close()
                dlg.deleteLater()
            dlg = self._update_dialog = UpdateDialog(
                release, self._app_version(), self, live_check=self._live_reason,
                on_install=self._install_update, on_skip=self._skip_update_version, auto_install=True)
            if not activate:      # start-up: do not steal the keyboard from a deck that may already play
                dlg.setAttribute(Qt.WA_ShowWithoutActivating)
        dlg.reset()
        dlg.show()
        dlg.raise_()
        if activate:
            dlg.activateWindow()

    UPDATE_POPUP_DELAY_SEC = 1.5

    def _show_update_dialog_when_ready(self):
        """Start-up announcement: only once the splash has gone and the main window has been
        on screen for UPDATE_POPUP_DELAY_SEC (never in front of / during the splash)."""
        from PySide6.QtWidgets import QApplication, QSplashScreen
        if self._available_release is None:
            return
        splash_up = any(isinstance(w, QSplashScreen) and w.isVisible() for w in QApplication.topLevelWidgets())
        if not self._startup_done or splash_up:
            QTimer.singleShot(300, self._show_update_dialog_when_ready)
            return
        wait = self.UPDATE_POPUP_DELAY_SEC - (time.monotonic() - self._startup_done_at) if self._startup_done_at else 0
        if wait > 0:
            QTimer.singleShot(int(wait * 1000) + 1, self._show_update_dialog_when_ready)
            return
        self._show_update_dialog(activate=False)

    def _skip_update_version(self, version: str):
        self.settings.skipped_update_version = version
        self.settings.save()
        self._available_release = None
        self.header.set_update_available(None)

    def _install_update(self, path) -> bool:
        """Launch the downloaded installer and quit cleanly (closeEvent stops audio / controllers).
        On Windows the installer then runs without its wizard and moum deck starts again."""
        dlg = self._update_dialog
        digest = dlg.asset.digest if dlg is not None and dlg.asset else ""
        if not updater.launch_installer(path, digest, relaunch=updater.relaunch_target()):
            return False
        self.settings.pending_update_version = dlg.release.version if dlg is not None else ""
        try:
            self.settings.save()
        except OSError:
            logger.exception("could not save settings before installing the update")
        QTimer.singleShot(300, self._quit_for_update)
        return True

    def _quit_for_update(self):
        self.close()
        from PySide6.QtWidgets import QApplication
        QApplication.quit()

    def _on_deck_out_changed(self):
        self.settings.save()
        self._apply_deck_outputs(dialog=True)

    def _apply_deck_outputs(self, dialog: bool = False, only_if_changed: bool = False):
        """(Re)open the deck outputs (Settings > Recording > DAW outputs) for the decks on show; a device that
        cannot be opened leaves the normal outputs untouched. `dialog`: the user just switched it on, so a
        failure is a dialog; otherwise (start-up, a new audio setup) it is one note, so a missing
        VoiceMeeter does not greet the DJ with a dialog every time. only_if_changed: a layout change
        reopens only when the decks on show, or the master's buffer, are not the ones the open outputs were built for."""
        from ..audio.engine import DeckOutputConfig

        s = self.settings
        engine = self.audio_engine
        decks = tuple(self._local_deck_ids())
        if only_if_changed and (not s.deck_out_enabled or not s.deck_out_device
                                or engine.deck_out_key == (decks, engine.master_block_frames)):
            return
        engine.close_deck_outputs()
        if not s.deck_out_enabled:
            return
        if not s.deck_out_device:
            if dialog:
                self.notify(tr("DAW outputs: choose a device first."), "info")
            return
        try:
            engine.open_deck_outputs(DeckOutputConfig(
                device_name_or_index=s.deck_out_device, hostapi_name=s.deck_out_hostapi, dry=s.deck_out_dry,
                first_channel=s.deck_out_first_channel, decks=decks,
                engine_frames=engine.master_block_frames))
        except Exception as exc:  # noqa: BLE001 - the master output is not affected
            logger.warning("deck outputs could not be opened: %s", exc)
            if dialog:
                self._warn(tr("DAW outputs"), tr("Could not open the deck outputs on {device}:\n{exc}\n\nThe other "
                                                  "outputs are not affected. Pick a device with enough channels "
                                                  "(2 per deck).", device=s.deck_out_device, exc=exc))
            else:
                self.notify(tr("DAW outputs could not be opened on {device}: {exc}", device=s.deck_out_device,
                               exc=exc), "warn")
            return
        self.notify(tr("DAW outputs are on: {device}, {n} channels", device=s.deck_out_device,
                       n=engine.deck_out_channels), "done")

    def _on_check_updates_changed(self, on: bool):
        self.settings.check_updates = bool(on)
        self.settings.save()

    def _show_about_dialog(self):
        from .. import __version__
        QMessageBox.information(
            self, tr("About moum deck"),
            f"moum deck {__version__}\n\n"
            + tr("A DJ application. The Traktor Kontrol S2 MK3 (HID) is specifically "
                 "supported; any class-compliant MIDI DJ controller is auto-detected, and any "
                 "controller can be mapped and calibrated in Settings › Calibrate… (Controller "
                 "Setup). The Pioneer DDJ-400 and DDJ-FLX4 have a built-in default mapping.") + "\n"
            + tr("Font: Inter Tight (SIL Open Font License 1.1).") + "\n"
            + tr("See README_ja.md for details, known limitations, and real-hardware verification steps."),
        )

    def _show_macos_permissions_dialog(self):
        QMessageBox.information(
            self, tr("macOS permissions"),
            tr("If controller input doesn't respond on macOS, check:") + "\n\n"
            + (input_monitoring_path() if sys.platform == "darwin"
               else tr("System Settings > Privacy & Security > Input Monitoring > moum deck")) + "\n\n"
            + tr("See README_ja.md §2 for the full checklist (this needs real-hardware "
                 "verification - see README_ja.md §7 ★VERIFY list)."),
        )

    def _toggle_recording(self):
        if self.audio_engine.recorder.is_recording:
            self._stop_recording()
            return

        # straight into the folder chosen in Settings > Recording, named by date and time -
        # no dialog in the middle of a set
        name = f"moum_deck_{time.strftime('%Y%m%d_%H%M%S')}.wav"
        folder = self.settings.effective_recording_dir()
        try:
            folder.mkdir(parents=True, exist_ok=True)
            path = str(folder / name)
            self.audio_engine.start_recording(path)
        except (OSError, RuntimeError) as exc:     # RuntimeError: libsndfile could not open the file
            # folder unavailable (unplugged drive, no permission): ask once instead
            self._warn(tr("Recording"), tr("Could not record to {folder}:\n{exc}\n\nChoose where to save this "
                                           "recording; the folder can be changed in Settings > Recording.",
                                           folder=folder, exc=exc))
            path, _ = QFileDialog.getSaveFileName(self, tr("Save recording as"), str(Path.home() / name),
                                                  filter="WAV (*.wav)")
            if not path:
                return
            try:
                self.audio_engine.start_recording(path)
            except (OSError, RuntimeError) as exc2:
                self._warn(tr("Recording"), tr("Could not write {path}:\n{exc}", path=path, exc=exc2))
                return
        self.header.set_recording("0:00")
        self._start_deck_files(Path(path))
        self._start_mix_video(Path(path))
        if self._mix_video is not None:
            self.notify(tr("Recording audio and video to {path}", path=path), "info")
        elif not self.settings.mix_video.enabled:
            self.notify(tr("Recording audio only (video is off in Rec settings): {path}", path=path), "info")
        else:                                  # the video could not start: the warning has said why
            self.notify(tr("Recording to {path}", path=path), "info")

    def _deck_file_names(self, deck_id: str) -> tuple[str, str, str]:
        """(letter, title, artist) of the track on a deck, for the name of its file (read by the stem writer)."""
        info = self._loaded_info.get(deck_id)
        if info is None:
            return theme.DECK_LETTERS.get(deck_id, deck_id), "", ""
        return info.letter, info.title, info.artist

    def _start_deck_files(self, wav_path: Path):
        """With Settings > Recording > separate deck files on: one WAV per track and deck next to the recording."""
        if not self.settings.export_deck_files:
            return
        from ..audio import stems

        folder = wav_path.with_name(wav_path.stem + " (decks)")
        try:
            free = stems.free_bytes(wav_path.parent)
            self.audio_engine.start_stems(folder, self._deck_file_names, dry=self.settings.deck_files_dry)
        except (OSError, RuntimeError) as exc:      # the master recording goes on without them
            self._warn(tr("Recording"), tr("Could not start the separate deck files:\n{exc}", exc=exc))
            return
        if free is not None and free < stems.WARN_FREE_BYTES:
            self.notify(tr("Only {gb:.1f} GB of disk space is left; the deck files may not fit a long set.",
                           gb=free / 1024 ** 3), "warn")
        self._deck_files_warned = False

    # ---- partner PC: a second moum deck on the same network (gear menu > Partner PC...) ------
    def _partner_display_name(self) -> str:
        import platform

        return partner_protocol.clean_name(self.settings.partner_name or platform.node())

    def _partner_start(self):
        if self._partner is not None:
            return
        if not partner_protocol.valid_id(self.settings.partner_id):
            self.settings.partner_id = partner_protocol.new_id()
            self.settings.save()
        service = PartnerService(self.settings.partner_id, self._partner_display_name(),
                                 self.settings.partner_trusted, self._relay.partner_event.emit,
                                 audio=self._partner_audio)
        try:
            service.start()
        except OSError as exc:
            self.notify(tr("Partner PC could not start: {exc}", exc=exc), "error")
            return
        self._partner = service
        self.header.set_partner("searching", tr("Partner PC: looking for another moum deck"))

    def _partner_stop(self):
        service, self._partner = self._partner, None
        if service is not None:
            service.stop()
        self._partner_audio.stop_all()
        self._partner_audio.mode = "off"
        self._partner_name_now = ""
        self.partner_strip.set_link(None)
        self._leave_partner_decks()
        self.header.set_partner("off")

    def _open_partner_dialog(self):
        if self._partner_dialog is None:
            dlg = PartnerDialog(self.settings.partner_enabled, self._partner_display_name(), self)
            dlg.enabled_changed.connect(self._on_partner_enabled)
            dlg.name_changed.connect(self._on_partner_name)
            dlg.connect_requested.connect(self._partner_connect)
            dlg.disconnect_requested.connect(lambda: self._partner and self._partner.disconnect())
            dlg.forget_requested.connect(lambda pid: self._partner and self._partner.forget(pid))
            dlg.audio_mode_requested.connect(lambda mode: self._partner and self._partner.set_audio_mode(mode))
            dlg.silence_changed.connect(self._on_partner_silence)
            dlg.silence_check.setChecked(self.settings.partner_silence_speakers)
            self._partner_dialog = dlg
        dlg = self._partner_dialog
        service = self._partner
        dlg.set_trusted(self.settings.partner_trusted)
        dlg.set_peers(service.peers() if service else [])
        dlg.set_connected(self._partner_name_now or None)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _on_partner_enabled(self, on: bool):
        self.settings.partner_enabled = on
        self.settings.save()
        if on:
            self._partner_start()
        else:
            self._partner_stop()

    def _on_partner_name(self, text: str):
        self.settings.partner_name = partner_protocol.clean_name(text, "")
        self.settings.save()
        if self._partner is not None and not self._partner.connected:       # the new name goes out with a fresh start
            self._partner_stop()
            self._partner_start()

    def _on_partner_silence(self, on: bool):
        self.settings.partner_silence_speakers = on
        self.settings.save()
        self._partner_audio.silence_speakers = on

    # ---- the partner's decks as mixer channels (while its audio comes in) ---------------------------------
    def _sync_remote_channels(self):
        """The partner's decks 1, 2 are channels C and D of our mixer from the moment it connects (silent until its
        audio comes in); an older partner's master, when it arrives, is one more strip, "P", at the right."""
        audio = self._partner_audio
        mixer = self.audio_engine.mixer
        want = [1, 2] if self._partner_decks_on else []
        if self._partner_decks_on and audio.active and 0 in audio.channels():
            want.append(0)
        # the partner's sound reaches us late (network one way + the jitter buffer): SYNC lines up with what is heard
        rtt = self.partner_strip.rtt_ms or 0.0
        self.partner_strip.audio_delay = 0.05 + rtt / 2000.0 if audio.active and self._partner_decks_on else 0.0
        keys = [remote_id(c) for c in want]
        if keys == self.mixer_widget.remote_keys:
            return
        if not want:
            mixer.clear_remote_channels()
        for c in want:
            mixer.add_remote_channel(c)
        name = self._partner_name_now or tr("Partner")
        info = {}
        for c in want:
            rid = remote_id(c)
            if c == 0:
                info[rid] = ("P", tr("{name}: master", name=name))
            else:
                letter = theme.DECK_LETTERS[str(c + 2)]
                info[rid] = (letter, tr("{name}: deck {letter}", name=name, letter=letter))
        self.mixer_widget.set_remote_strips(info)
        for rid in keys:
            self._wire_remote_strip(rid)
        self._apply_layout()

    def _wire_remote_strip(self, rid: str):
        strip = self.mixer_widget.channel_strips[rid]
        if getattr(strip, "_wired", False):
            return
        strip._wired = True

        def deck():
            ch = self.audio_engine.mixer.remote_channels.get(rid)
            return ch.deck if ch is not None else None

        def channel():
            return self.audio_engine.mixer.remote_channels.get(rid)

        def set_gain(v):
            d = deck()
            if d is not None:
                d.trim_gain = v * 2.0

        def set_eq(field, v):
            d = deck()
            if d is not None:
                setattr(d.eq, field, v)
                d.eq.update()

        def set_filter(v):
            d = deck()
            if d is not None:
                d.filter.position = v
                d.filter.update()

        def set_volume(v):
            ch = channel()
            if ch is not None:
                ch.volume = v

        def set_cue(on):
            ch = channel()
            if ch is None:
                return
            bus_id = self._cue_bus_id("slot1")
            self._cue_bus("slot1")
            (ch.cue_controllers.add if on else ch.cue_controllers.discard)(bus_id)

        def set_xf(state):
            ch = channel()
            if ch is not None:
                ch.xfader_assign = {"thru": XfaderAssign.THRU, "A": XfaderAssign.A, "B": XfaderAssign.B}[state]

        strip.gain_changed.connect(set_gain)
        strip.eq_high_changed.connect(lambda v: set_eq("high_gain", v))
        strip.eq_mid_changed.connect(lambda v: set_eq("mid_gain", v))
        strip.eq_low_changed.connect(lambda v: set_eq("low_gain", v))
        strip.filter_changed.connect(set_filter)
        strip.volume_changed.connect(set_volume)
        strip.pfl_toggled.connect(set_cue)
        strip.xf_assign_changed.connect(set_xf)

    def _partner_audio_text(self) -> str:
        snap = self._partner_audio.snapshot()
        if snap["mode"] == "receive":
            if not snap.get("active"):
                return tr("Waiting for the partner to send...")
            return tr("Receiving - buffer {fill:.0f} ms, lost {lost}, late {late}, underruns {under}, "
                      "clock {ppm:+.0f} ppm", fill=snap["fill_ms"], lost=snap["lost"], late=snap["late"],
                      under=snap["underruns"], ppm=snap["drift_ppm"])
        if snap["mode"] == "send":
            if not snap["sending"]:
                return tr("Waiting for the partner to receive...")
            return tr("Sending - {sent} packets", sent=snap["sent"])
        return ""

    def _partner_connect(self, ip: str, port: int):
        if self._partner is not None and not self._partner.connect(ip, port) and self._partner_dialog is not None:
            self._partner_dialog.set_status(tr("Busy with another connection - try again in a moment."))

    def _partner_local_decks(self) -> list:
        decks = []
        for deck_id in self._local_deck_ids():
            snap = self.audio_engine.mixer.snapshot(deck_id)
            info = self._loaded_info.get(deck_id)
            channel = self.audio_engine.mixer.channels[deck_id]
            loaded = bool(snap.loaded and info is not None and deck_id in self._loaded_tracks)
            grid = self.audio_engine.mixer.decks[deck_id].beat_grid if loaded else None
            native = float(getattr(snap, 'bpm', 0.0) or 0.0)
            decks.append(PartnerDeckState(
                deck_id, theme.DECK_LETTERS[deck_id], loaded, bool(snap.playing) and loaded,
                info.title if loaded else "", info.artist if loaded else "", float(snap.effective_bpm or 0.0),
                info.key if loaded else "", float(snap.remaining_sec or 0.0), bool(channel.cue_controllers),
                float(channel.volume),
                position=float(getattr(snap, 'position_sec', 0.0) or 0.0) if loaded else 0.0,
                duration=float(getattr(snap, 'duration_sec', 0.0) or 0.0) if loaded else 0.0,
                rate=(float(snap.effective_bpm) / native) if (loaded and native > 0 and snap.effective_bpm) else 1.0,
                grid_bpm=float(grid.bpm) if grid else 0.0, grid_first=float(grid.first_beat_sec) if grid else 0.0))
        return decks

    # ---- the partner's decks, shown as our decks 3 and 4 ----------------------------------------------------
    PARTNER_ACCENT = theme.S2

    def _enter_partner_decks(self):
        """A partner connected: its decks 1, 2 take the place of our 3, 4 (read-only, with its audio as channels C and D);
        ours are hidden, and silent, until it goes."""
        if self._partner_decks_on:
            return
        mixer = self.audio_engine.mixer
        self._partner_decks_on = True
        self._remote_decks = {local: RemoteDeckView(local) for local in LOCAL_FOR_PARTNER.values()}
        mixer.suspended = frozenset(self._remote_decks)
        for local in self._remote_decks:
            self._jog_scratching.discard(local)
        self._sync_remote_channels()
        for local, view in self._remote_decks.items():
            self.deck_widgets[local].set_accent_color(self.PARTNER_ACCENT)
            self._show_remote_track(local, view)
        self._apply_layout()

    def _leave_partner_decks(self):
        """The partner went: our decks 3, 4 come back as they were."""
        if not self._partner_decks_on:
            self._sync_remote_channels()
            return
        mixer = self.audio_engine.mixer
        gone = list(self._remote_decks)
        self._partner_decks_on = False
        self._remote_decks = {}
        mixer.suspended = frozenset()
        self._sync_remote_channels()
        for local in gone:
            dw = self.deck_widgets[local]
            dw.set_accent_color(self._accent_for_deck(local))
            info = self._loaded_info.get(local)
            snap = mixer.snapshot(local)
            if info is not None and local in self._loaded_tracks and snap.loaded:
                dw.set_track_info(info.title, info.artist, info.key, None, art_path=info.art_path)
            else:
                dw.set_track_info("", "")
            views = [dw.overview_waveform, dw.zoom_waveform, self.zoom_waveforms[local]]
            data = self._deck_wave.get(local)
            for view in views:
                if data is not None and snap.loaded:
                    peaks, bucket_seconds, duration, detail = data
                    view.set_waveform(peaks, bucket_seconds, duration)
                    if detail is not None and view.zoomed:
                        view.set_waveform_detail(*detail)
                else:
                    view.clear()
        self._apply_layout()

    def _on_partner_decks(self, decks, peer_time, arrived):
        """The partner's `state`: its decks 1, 2 are what decks 3, 4 show."""
        now = time.monotonic()
        if peer_time is not None and arrived is not None:
            self._peer_clock.note(peer_time, arrived, self.partner_strip.rtt_ms)
            sent_at = self._peer_clock.to_local(peer_time)
        else:
            sent_at = now
        self.partner_strip.set_decks(decks)
        by_id = {d.deck_id: d for d in decks}
        for partner_id, local in LOCAL_FOR_PARTNER.items():
            view = self._remote_decks.get(local)
            if view is None:
                continue
            view.update(by_id.get(partner_id) or PartnerDeckState(partner_id), sent_at)
            if view.key != view.shown_key:
                self._show_remote_track(local, view)

    def _show_remote_track(self, local: str, view: RemoteDeckView):
        """The title, artist and key of the partner's track on its deck widget, and its waveform if it is here."""
        dw = self.deck_widgets[local]
        d = view.state
        view.shown_key = view.key
        if view.loaded:
            dw.set_track_info(d.title, d.artist, d.key, None)
        else:
            dw.set_track_info("", "")
        for wave in (dw.overview_waveform, dw.zoom_waveform, self.zoom_waveforms[local]):
            wave.clear()
        if view.wave is not None and view.wave_key == view.key:
            self._apply_remote_wave(view)

    def _apply_remote_wave(self, view: RemoteDeckView):
        dw = self.deck_widgets[view.local_id]
        overview, overview_sec, detail, detail_sec = view.wave
        duration = view.state.duration
        if duration <= 0:
            return
        for wave in (dw.overview_waveform, dw.zoom_waveform, self.zoom_waveforms[view.local_id]):
            wave.set_waveform(overview, overview_sec, duration)
            if wave.zoomed:
                wave.set_waveform_detail(detail, detail_sec)

    def _refresh_remote_deck_motion(self, deck_id: str, dw, n: int, stagger: bool, rows: bool):
        """~60 fps: the partner's deck moves on our clock (its position is extrapolated from its last message)."""
        view = self._remote_decks[deck_id]
        snap = view.snapshot()
        pos = snap.position_sec
        if not stagger or (self._motion_frame + n) % 2 == 0:
            dw.refresh_motion(snap, pos)
        beat_times, bar_offset = view.beats()
        dw.overview_waveform.set_playback_state(pos, beat_times, [], None, bar_offset)
        zoom = dw.zoom_waveform if rows else self.zoom_waveforms[deck_id]
        zoom.set_playback_state(pos, beat_times, [], None, bar_offset)

    def _refresh_remote_deck_ui(self, deck_id: str):
        """~10 Hz: the texts of the partner's deck."""
        view = self._remote_decks[deck_id]
        snap = view.snapshot()
        dw = self.deck_widgets[deck_id]
        dw.refresh(snap, motion=False)
        status = tr("PLAYING") if snap.playing else tr("CUED")
        dw.set_controller_line(f"{self._partner_name_now or tr('Partner')} · {status}", False)
        self._lane_bpm[deck_id].setText(f"{snap.effective_bpm:.2f}" if snap.effective_bpm else "--")

    def _partner_sync_menu(self, deck_id: str):
        """SYNC on the partner's deck: choose which of our decks to line up with it (once)."""
        from PySide6.QtGui import QCursor
        from PySide6.QtWidgets import QMenu

        view = self._remote_decks.get(deck_id)
        if view is None:
            return
        letter = theme.DECK_LETTERS[deck_id]
        menu = QMenu(self)
        title = menu.addAction(tr("Sync a deck of mine to deck {letter}", letter=letter))
        title.setEnabled(False)
        menu.addSeparator()
        if view.sync_target() is None:
            menu.addAction(tr("The partner's deck has no beat grid")).setEnabled(False)
        mixer = self.audio_engine.mixer
        for own in ("1", "2"):
            snap = mixer.snapshot(own)
            act = menu.addAction(tr("Deck {letter}", letter=theme.DECK_LETTERS[own]))
            act.setEnabled(bool(snap.loaded and mixer.decks[own].beat_grid) and view.sync_target() is not None)
            act.triggered.connect(lambda _c=False, o=own, v=view: self._sync_to_partner_deck(o, v))
        menu.exec(QCursor.pos())

    def _sync_to_partner_deck(self, local_deck_id: str, view: RemoteDeckView):
        """SYNC one of our decks to a partner deck: its tempo, and its place in the beat (once: the two
        PCs have no phase lock, press again if it drifts)."""
        target = view.sync_target(delay=self.partner_strip.audio_delay)   # taken when chosen
        deck = self.audio_engine.mixer.decks[local_deck_id]
        if target is None or deck.track is None or deck.beat_grid is None:
            self.notify(tr("Deck {letter} has no beat grid to sync with", letter=theme.DECK_LETTERS[local_deck_id]),
                        "warn")
            return
        deck.sync_to_bpm(target[0], target[1], 1.0)         # (the place in the beat is a fraction of a beat of length 1)
        deck.synced = False                  # one-off: the mixer's SYNC lock would pull it back to OUR master's tempo
        deck.sync_master = None
        self.notify(tr("Deck {letter} synced to the partner's deck", letter=theme.DECK_LETTERS[local_deck_id]), "done")

    def _publish_partner_state(self):
        """Tell the partner what our decks are doing: at once on a change, otherwise twice a second."""
        service = self._partner
        if service is None or not service.connected:
            return
        if self._partner_dialog is not None and self._partner_dialog.isVisible() \
                and time.monotonic() - self._partner_stats_at >= 1.0:
            self._partner_stats_at = time.monotonic()
            self._partner_dialog.set_audio_stats(self._partner_audio_text())
        decks = self._partner_local_decks()
        self.partner_strip.set_mine(decks)
        sig = partner_signature(decks)
        now = time.monotonic()
        if sig != self._partner_sig or now - self._partner_sent >= 0.5:
            self._partner_sig, self._partner_sent = sig, now
            service.send_state(decks)
        for d in decks:           # a track's waveform goes once, when it is loaded (and again after a reconnect)
            key = partner_track_key(d) if d.loaded else ""
            if not key:
                self._partner_wave_sent.pop(d.deck_id, None)
            elif self._partner_wave_sent.get(d.deck_id) != key and self._deck_wave.get(d.deck_id):
                peaks, bucket_seconds, _duration, detail = self._deck_wave[d.deck_id]
                if detail is None:
                    continue
                self._partner_wave_sent[d.deck_id] = key
                service.send_wave(d.deck_id, key, partner_pack_wave(peaks, bucket_seconds, detail[0], detail[1]))

    def _on_partner_event(self, ev: dict):
        kind = ev.get("type")
        dlg = self._partner_dialog
        if kind == "peers":
            if dlg is not None:
                dlg.set_peers(ev["peers"])
        elif kind == "show_pin":
            self._open_partner_dialog()                      # the PIN has to be seen: bring the dialog up
            self._partner_dialog.show_pin(ev["pin"], ev["peer_name"])
        elif kind == "need_pin":
            from PySide6.QtWidgets import QInputDialog

            text, ok = QInputDialog.getText(
                self, tr("Partner PC"),
                (tr("Wrong PIN - try again.") + "\n" if ev.get("retry") else "")
                + tr("Type the PIN shown on {name}:", name=ev["peer_name"]))
            if ok and text.strip():
                self._partner.submit_pin(text)
            else:
                self._partner.cancel_pin()
        elif kind == "pin_closed":
            if dlg is not None:
                dlg.hide_pin()
        elif kind in ("paired", "trusted"):
            self.settings.partner_trusted = dict(ev["trusted"])
            self.settings.save()
            if dlg is not None:
                dlg.set_trusted(self.settings.partner_trusted)
        elif kind == "connected":
            self._partner_name_now = ev["peer_name"]
            self._partner_sig = None
            self._partner_wave_sent.clear()
            self._peer_clock.reset()
            self.partner_strip.set_link(ev["peer_name"])
            self._enter_partner_decks()
            self.header.set_partner("connected", tr("Partner PC: connected to {name}", name=ev["peer_name"]))
            if dlg is not None:
                dlg.set_connected(ev["peer_name"])
            self.notify(tr("Connected to partner PC {name}", name=ev["peer_name"]), "done")
        elif kind == "disconnected":
            self._partner_name_now = ""
            self.partner_strip.set_link(None)
            self._leave_partner_decks()
            self.header.set_partner("searching" if self._partner else "off",
                                    tr("Partner PC: looking for another moum deck"))
            if dlg is not None:
                dlg.set_connected(None)
            self.notify(tr("Partner PC disconnected: {reason}", reason=ev.get("reason", "")), "warn")
        elif kind == "audio_mode":
            self._sync_remote_channels()
            if dlg is not None:
                dlg.set_audio_mode(ev["mode"])
        elif kind == "state":
            self._on_partner_decks(ev["decks"], ev.get("peer_time"), ev.get("arrived"))
        elif kind == "wave":
            local = LOCAL_FOR_PARTNER.get(ev["deck_id"])
            view = self._remote_decks.get(local or "")
            if view is not None and view.set_wave(ev["key"], (ev["overview"], ev["overview_sec"], ev["detail"],
                                                              ev["detail_sec"])):
                self._apply_remote_wave(view)
        elif kind == "rtt":
            self._peer_clock.rtt_sec = max(0.0, ev["rtt_ms"]) / 1000.0
            self.partner_strip.set_link(self._partner_name_now, ev["rtt_ms"])
        elif kind == "error":
            self.notify(tr("Partner PC: {msg}", msg=ev["message"]), "error")
            if dlg is not None:
                dlg.set_status(tr("Partner PC: {msg}", msg=ev["message"]))

    # ---- mix video: a video of the mix, recorded together with the audio ------------------
    def _playlist_names(self) -> list[tuple[int, str]]:
        store, _ = self.library.stores["local"]
        return [(p.id, p.name) for p in store.list_playlists()]

    # (menu text, page of the Settings screen it opens)
    SETTINGS_SECTIONS = (("Audio & controllers", 0), ("Library", 1), ("Analysis", 2), ("Appearance", 3))

    def _build_settings_menu(self):
        """The gear in the header: the pages of Settings, the Rec settings, and the setup dialogs."""
        from PySide6.QtWidgets import QMenu

        menu = QMenu(self)
        for text, page in self.SETTINGS_SECTIONS:
            menu.addAction(tr(text), lambda n=page: self._open_settings_section(n))
        menu.addSeparator()
        menu.addAction(tr("Rec settings"), self._open_mix_video_dialog)
        menu.addSeparator()
        menu.addAction(tr("Partner PC..."), self._open_partner_dialog)
        menu.addAction(tr("Controller Setup..."), self._open_controller_setup_dialog)
        menu.addAction(tr("Key Config..."), self._open_key_config_dialog)
        return menu

    def _show_settings_menu(self):
        from PySide6.QtCore import QPoint

        self._settings_menu = self._build_settings_menu()
        button = self.header.settings_button
        menu_width = self._settings_menu.sizeHint().width()
        # drop down from the gear, right-aligned with it (it sits at the right edge of the window)
        self._settings_menu.popup(button.mapToGlobal(QPoint(button.width() - menu_width, button.height() + 4)))

    def _open_settings_section(self, page: int):
        self._open_settings_dialog()
        self.settings_page.show_section(page)

    def _open_mix_video_dialog(self, section=None):
        dlg = MixVideoDialog(self.settings.mix_video, self._playlist_names(), self,
                             recording_dir=self.settings.recording_dir,
                             default_recording_dir=str(default_recording_dir()))
        if isinstance(section, str):                     # (a menu action may hand over its "checked" flag instead)
            dlg.jump_to(section)
        if dlg.exec():
            self.settings.mix_video = dlg.options()
            self.settings.recording_dir = dlg.recording_dir      # takes effect from the next recording
            self.settings.save()

    def _start_mix_video(self, wav_path: Path):
        options = self.settings.mix_video
        self._mix_video = None
        if not options.enabled:
            logger.info("mix video is off in Rec settings: recording audio only (%s)", wav_path)
            return
        if not video_encoder.ffmpeg_path():
            logger.warning("mix video: ffmpeg was not found, recording audio only (%s)", wav_path)
            self._warn(tr("Mix video"), tr("ffmpeg was not found, so only the audio is being recorded. Install "
                                           "ffmpeg from Rec settings... to record the video."))
            return
        try:
            name = next((n for pid, n in self._playlist_names() if pid == options.playlist_id), "")
            recorder = MixVideoRecorder(options, headline(options, name), audio=self.audio_engine.recorder)
            recorder.start(wav_path.with_suffix(".mp4"))
        except Exception as exc:  # noqa: BLE001 - whatever goes wrong, the audio recording goes on
            logger.exception("mix video could not start (%s)", wav_path)
            self._mix_video = None
            self._warn(tr("Mix video"), tr("Could not start the video (only the audio is being recorded):\n{exc}",
                                           exc=exc))
            return
        logger.info("mix video started: %s", recorder.video_path)
        self._mix_video = recorder

    def _mix_video_decks(self) -> list[DeckInfo]:
        decks = []
        for deck_id in self._local_deck_ids():
            info = self._loaded_info.get(deck_id)
            snap = self.audio_engine.mixer.snapshot(deck_id)
            if info is None or deck_id not in self._loaded_tracks or not snap.loaded:
                continue
            channel = self.audio_engine.mixer.channels[deck_id]
            decks.append(DeckInfo(deck_id, info.letter, True, bool(snap.playing), info.title, info.artist,
                                  snap.effective_bpm or 0.0, info.key, info.track_ref, info.art_path,
                                  bool(channel.cue_controllers), channel.volume,
                                  spin_angle(snap.position_sec, 1.0 + snap.tempo_percent * snap.pitch_range)))
        return decks

    def _show_recording_saved(self, wav_path, mp4_path=None, error=None):
        """The (non-modal) note with where the recording went; kept so it is not garbage collected."""
        dlg = RecordingSavedDialog(wav_path, mp4_path, error, self)
        # a note that is still open stays readable: the next one comes a little lower and to the right
        dlg.adjustSize()
        centre = self.frameGeometry().center()
        step = 24 * len(self._saved_dialogs)
        dlg.move(centre.x() - dlg.width() // 2 + step, centre.y() - dlg.height() // 2 + step)
        self._saved_dialogs.append(dlg)
        dlg.closed.connect(lambda d: self._saved_dialogs.remove(d) if d in self._saved_dialogs else None)
        dlg.show()
        return dlg

    def _stop_recording(self, announce: bool = True):
        """announce=False (closing the app): no note is shown."""
        recorder = self.audio_engine.recorder
        elapsed = recorder.elapsed_sec
        deck_files = self.audio_engine.stems
        path = self.audio_engine.stop_recording()
        if deck_files is not None:
            self.notify(tr("Deck files saved: {path}", path=deck_files.folder), "done")
            if deck_files.dropped_blocks:
                self.notify(tr("The deck files lost {n} blocks (the disk was too slow); the recording itself is "
                               "not affected.", n=deck_files.dropped_blocks), "warn")
        self.header.set_recording(None)
        video, self._mix_video = self._mix_video, None
        if path:
            if video is None:
                self._announce_when_written(path, announce)
            else:
                written = recorder.wait_closed(path, timeout=0)
                self.notify((tr("Recording saved: {path}", path=path) if written else tr("Writing the recording to disk..."))
                    + "  " + tr("Finishing the video..."), "done" if written else "info")
                self._finishing_videos.append(video)
                wav = Path(path)
                emit = self._relay.mix_video_done.emit
                video.finish(wav, elapsed, lambda p, e: emit(p, e, wav, announce),
                             wait_audio=lambda: recorder.wait_closed(wav, timeout=MIX_VIDEO_AUDIO_WAIT_SEC))

    def _announce_when_written(self, path, announce: bool):
        """The audio-only "saved" message and note, once the file is really closed: a slow disk can
        still be writing it after stop() returned. Checks again a little later until it is."""
        if not self.audio_engine.recorder.wait_closed(path, timeout=0):
            self.notify(tr("Writing the recording to disk..."), "info")
            QTimer.singleShot(SAVED_POLL_MS, self, lambda: self._announce_when_written(path, announce))
            return
        self.notify(tr("Recording saved (audio only): {path}", path=path), "done")
        if announce:
            self._show_recording_saved(path)

    def _on_mix_video_done(self, path, error, wav_path=None, announce=True):
        self._finishing_videos = [v for v in self._finishing_videos if v.worker is not None and v.worker.is_alive()]
        if error:
            logger.warning("mix video failed: %s", error)
            if wav_path is not None and announce:
                self._show_recording_saved(wav_path, None, error)     # the warning and the audio's place in one note
            else:
                self._warn(tr("Mix video"), tr("The video could not be made (the audio recording is fine):\n{exc}",
                                               exc=error))
        else:
            self.notify(tr("Video saved: {path}", path=path), "done")
            if wav_path is not None and announce:
                self._show_recording_saved(wav_path, path)

    def _refresh_recording_status(self):
        recorder = self.audio_engine.recorder
        if not recorder.is_recording:
            return
        minutes, seconds = divmod(int(recorder.elapsed_sec), 60)
        self.header.set_recording(f"{minutes}:{seconds:02d}")
        if self._mix_video is not None:
            try:
                self._mix_video.tick(recorder.elapsed_sec, self._mix_video_decks())
            except Exception:  # noqa: BLE001 - a picture problem must never reach the audio or the UI tick
                logger.exception("mix video tick failed")
            if self._mix_video.error:
                self.notify(tr("Mix video stopped: {msg}", msg=self._mix_video.error), "warn")
        stems_now = self.audio_engine.stems
        if stems_now is not None and stems_now.problem and not getattr(self, "_deck_files_warned", False):
            self._deck_files_warned = True
            self.notify(tr("The separate deck files stopped: the disk is nearly full. The recording goes on.")
                        if stems_now.problem == "space" else
                        tr("The separate deck files stopped: {msg}. The recording goes on.", msg=stems_now.problem), "warn")
        problems = []
        if recorder.dropped_blocks:
            problems.append(tr("dropped {n} blocks", n=recorder.dropped_blocks))
        if recorder.write_error:
            problems.append(tr("error: {msg}", msg=recorder.write_error))
        if problems:
            self.notify(tr("Recording: {problems}", problems=", ".join(problems)), "warn")

    def _wire_deck_widget(self, deck_id: str, dw: DeckWidget):
        deck = self.audio_engine.mixer.decks[deck_id]
        dw.play_pause_clicked.connect(deck.play_pause_toggle)
        dw.cue_clicked.connect(deck.cue_button_press)
        dw.cue_released.connect(deck.cue_button_release)
        dw.sync_clicked.connect(lambda d=deck_id: self._sync_deck(d))
        dw.sync_color_for = self._accent_for_deck     # "SYNC → A" is drawn in deck A's identity colour
        dw.keylock_toggled.connect(deck.set_keylock)
        dw.quantize_toggled.connect(deck.set_quantize)
        dw.grid_mode_toggled.connect(lambda checked, d=deck: setattr(d, "grid_edit", checked))
        # grid editor: the bar under GRID, and dragging a zoom lane slides the grid
        bar = dw.grid_bar
        bar.shift_ms.connect(deck.shift_grid_ms)
        bar.set_downbeat.connect(deck.set_downbeat_here)
        bar.bpm_step.connect(deck.adjust_bpm)
        bar.scale_bpm.connect(deck.scale_bpm)
        bar.undo.connect(deck.undo_grid)
        bar.reset.connect(deck.reset_grid)
        bar.reanalyse.connect(lambda d=deck_id: self._reanalyse_grid(d))
        for lane in (dw.zoom_waveform, self.zoom_waveforms[deck_id]):
            lane.grid_dragged.connect(deck.nudge_grid)
            # hot cue editing with the mouse on the zoomed waveform
            lane.cue_dragged.connect(lambda idx, sec, snap, d=deck_id: self._drag_hotcue(d, idx, sec, snap))
            lane.cue_drag_finished.connect(lambda _idx, d=deck_id: self._persist_deck_cues_and_loop(d))
            lane.cue_menu_requested.connect(
                lambda idx, sec, pos, d=deck_id: self._hotcue_menu(d, idx or None, pos, at_sec=sec))
            lane.cue_add_requested.connect(lambda sec, d=deck_id: self._add_hotcue_at(d, sec))
        dw.hotcue_clicked.connect(lambda idx, d=deck_id: self._trigger_or_set_hotcue(d, idx))
        dw.hotcue_released.connect(lambda idx, d=deck: d.hot_cue_release(idx))
        dw.hotcue_delete_requested.connect(lambda idx, d=deck_id: self._delete_hotcue(d, idx))
        dw.hotcue_menu_requested.connect(lambda idx, pos, d=deck_id: self._hotcue_menu(d, idx, pos))
        dw.pad_mode_clicked.connect(lambda _mode: None)
        dw.loop_pad_clicked.connect(lambda beats, d=deck_id: self._set_loop_beats(d, beats))
        dw.beatjump_pad_clicked.connect(lambda beats, d=deck_id: self._beatjump(d, beats))
        dw.loop_in_clicked.connect(lambda d=deck_id: self._loop_in(d))
        dw.loop_out_clicked.connect(lambda d=deck_id: self._loop_out(d))
        dw.loop_halve_clicked.connect(lambda d=deck_id: (self.audio_engine.mixer.decks[d].loop_halve(), self._persist_deck_cues_and_loop(d)))
        dw.loop_double_clicked.connect(lambda d=deck_id: (self.audio_engine.mixer.decks[d].loop_double(), self._persist_deck_cues_and_loop(d)))
        dw.beatjump_back_clicked.connect(lambda d=deck_id: self._beatjump(d, -4))
        dw.beatjump_fwd_clicked.connect(lambda d=deck_id: self._beatjump(d, 4))
        dw.tempo_changed.connect(deck.set_tempo_percent)
        dw.pitch_range_clicked.connect(deck.cycle_pitch_range)
        dw.pitch_range_selected.connect(deck.set_pitch_range)
        dw.tap_clicked.connect(lambda d=deck_id, w=dw: self._on_tap(d, w))
        dw.jog_touched.connect(lambda touched, d=deck_id: self._on_jog_touched(d, touched))
        dw.jog_rotated.connect(lambda delta, d=deck_id: self._on_jog_rotated(d, delta))
        dw.track_row_dropped.connect(lambda row, d=deck_id: self._on_track_row_dropped(row, d))
        dw.drag_deck_id = deck_id      # its letter / title drags the loaded track onto a playlist

    def _on_controller_ui_action(self, action: str, deck_id: str, value: float):
        """Library browsing from a controller (browse knob / load buttons)."""
        if action == "BROWSE":
            self.library_widget.move_selection(int(round(value)))
        elif action == "ADD_TO_PLAYLIST":
            self._add_deck_track_to_playlist(deck_id)
        elif action in ("LOAD", "BROWSE_PRESS"):
            track = self.library_widget.selected_track()
            if track is None:
                # nothing browsed to yet: take the first row instead of ignoring the press
                self.library_widget.move_selection(1)
                track = self.library_widget.selected_track()
            if track is None:
                self.notify(tr("No track to load - the list is empty"), "warn")
                return
            self._on_load_to_deck(track, deck_id)

    def _on_track_row_dropped(self, row: int, deck_id: str):
        track = self.library_widget.dragged_track(row)     # the row as it was when the drag started
        if track is not None:
            self._on_load_to_deck(track, deck_id)

    def _on_jog_touched(self, deck_id: str, touched: bool):
        deck = self.audio_engine.mixer.decks[deck_id]
        if touched:
            # GRID mode: dragging slides the grid (nudge_grid), so don't scratch - a
            # scratch target that never moves would silence the deck
            if not deck.grid_edit:
                self._jog_scratching.add(deck_id)
                deck.scratch_start()
        elif deck_id in self._jog_scratching:
            self._jog_scratching.discard(deck_id)
            deck.scratch_stop()

    def _on_jog_rotated(self, deck_id: str, delta_turns: float):
        deck = self.audio_engine.mixer.decks[deck_id]
        from PySide6.QtWidgets import QApplication

        shift = bool(QApplication.keyboardModifiers() & Qt.ShiftModifier)
        if deck.grid_edit:
            # GRID mode: drag = slide the grid, Shift+drag = fine-tune its BPM
            if shift:
                deck.adjust_bpm(delta_turns * 0.2)
            else:
                deck.nudge_grid(delta_turns * 0.054)
        elif deck.scratching:
            deck.scratch_move(delta_turns * 1.8)   # one turn = 1.8 s, like a 33 rpm record
        else:
            deck.jog_bend(delta_turns * 1.8)

    def _set_loop_beats(self, deck_id: str, beats: float):
        self.audio_engine.mixer.decks[deck_id].set_loop_beats(beats)
        self._persist_deck_cues_and_loop(deck_id)

    def _loop_in(self, deck_id: str):
        self.audio_engine.mixer.decks[deck_id].loop_in()
        self._persist_deck_cues_and_loop(deck_id)

    def _loop_out(self, deck_id: str):
        self.audio_engine.mixer.decks[deck_id].loop_out()
        self._persist_deck_cues_and_loop(deck_id)

    def _beatjump(self, deck_id: str, beats: float):
        self.audio_engine.mixer.decks[deck_id].beatjump(beats)

    def _on_tap(self, deck_id: str, dw: DeckWidget):
        deck = self.audio_engine.mixer.decks[deck_id]
        deck.record_tap(time.monotonic())

    def _wire_channel_strip(self, deck_id: str):
        deck = self.audio_engine.mixer.decks[deck_id]
        channel = self.audio_engine.mixer.channels[deck_id]
        letter = theme.DECK_LETTERS[deck_id]
        strip = self.mixer_widget.channel_strips[letter]
        strip.gain_changed.connect(lambda v, d=deck: setattr(d, "trim_gain", v * 2.0))
        strip.eq_high_changed.connect(lambda v, dk=deck_id: self._set_eq(dk, "high_gain", v))
        strip.eq_mid_changed.connect(lambda v, dk=deck_id: self._set_eq(dk, "mid_gain", v))
        strip.eq_low_changed.connect(lambda v, dk=deck_id: self._set_eq(dk, "low_gain", v))
        strip.filter_changed.connect(lambda v, dk=deck_id: self._set_filter(dk, v))
        strip.volume_changed.connect(lambda v, ch=channel: setattr(ch, "volume", v))
        strip.pfl_toggled.connect(lambda checked, dk=deck_id: self._toggle_pfl(dk, checked))

    def _set_eq(self, deck_id: str, field: str, value: float):
        deck = self.audio_engine.mixer.decks[deck_id]
        setattr(deck.eq, field, value)
        deck.eq.update()

    def _set_filter(self, deck_id: str, value: float):
        deck = self.audio_engine.mixer.decks[deck_id]
        deck.filter.position = value
        deck.filter.update()

    def _set_crossfader_curve(self, curve_key: str):
        self.audio_engine.mixer.crossfader_curve = CrossfaderCurve(curve_key)

    def _set_crossfader(self, position: float):
        """The on-screen crossfader drives every deck pair (each controller's own
        hardware crossfader still only moves its own pair)."""
        mixer = self.audio_engine.mixer
        for channel in mixer.channels.values():
            mixer.crossfader_positions[channel.pair_id] = position

    def _cue_bus_id(self, slot_key: str) -> str:
        """The cue (headphone) bus the on-screen CUE buttons / PHONES knobs for this deck
        pair should drive: the bus of the controller on that pair - the same one its own
        hardware CUE buttons use and the one the audio engine actually outputs. These
        used to be keyed by "slot1"/"slot2", a bus the engine never routed anywhere, so
        the on-screen headphone controls did nothing. With no controller on the pair,
        fall back to the master-output controller's phones."""
        cid = self.controller_manager.controller_for_slot(slot_key)
        if cid:
            return cid
        master = next((c.controller_id for c in self.settings.controllers if c.is_master_output), None)
        return master or slot_key

    def _cue_bus(self, slot_key: str):
        bus_id = self._cue_bus_id(slot_key)
        bus = self.audio_engine.mixer.cue_buses.get(bus_id)
        if bus is None:
            bus = self.audio_engine.mixer.add_cue_bus(bus_id)
        return bus

    def _toggle_pfl(self, deck_id: str, checked: bool):
        slot_key = "slot1" if deck_id in DECK_PAIRS["slot1"] else "slot2"
        bus_id = self._cue_bus_id(slot_key)
        self._cue_bus(slot_key)
        cue_set = self.audio_engine.mixer.channels[deck_id].cue_controllers
        if checked:
            cue_set.add(bus_id)
        else:
            cue_set.discard(bus_id)

    def _set_headphone_volume(self, slot_key: str, value: float):
        self._cue_bus(slot_key).volume = value

    def _set_headphone_mix(self, slot_key: str, value: float):
        self._cue_bus(slot_key).mix = value

    def _sync_deck(self, deck_id: str):
        if deck_id in self._remote_decks:
            self._partner_sync_menu(deck_id)          # the partner's deck: choose which of ours lines up with it
            return
        self.audio_engine.mixer.toggle_sync(deck_id)

    # ---- hot cue editing with the mouse / on-screen buttons ------------------------------
    CUE_COLOR_NAMES = ["Orange", "Blue", "Yellow", "Red", "Green", "Purple", "Black", "Pink"]

    def _delete_hotcue(self, deck_id: str, idx: int):
        deck = self.audio_engine.mixer.decks[deck_id]
        if idx in deck.hot_cues:
            deck.delete_hot_cue(idx)
            self._persist_deck_cues_and_loop(deck_id)
            self.notify(tr("Hot cue {n} deleted", n=idx), "info")

    def _drag_hotcue(self, deck_id: str, idx: int, sec: float, snap: bool):
        deck = self.audio_engine.mixer.decks[deck_id]
        deck.move_hot_cue(idx, sec, snap=snap and deck.quantize)   # Shift-drag: free (no snap)

    def _add_hotcue_at(self, deck_id: str, sec: float, idx: int | None = None):
        deck = self.audio_engine.mixer.decks[deck_id]
        if deck.track is None:
            return
        idx = idx or deck.first_free_hot_cue()
        if idx is None:
            self.notify(tr("All 8 hot cues are in use - delete one first"), "warn")
            return
        if deck.set_hot_cue_at(idx, sec, snap=deck.quantize):
            self._persist_deck_cues_and_loop(deck_id)

    def _rename_hotcue(self, deck_id: str, idx: int):
        from PySide6.QtWidgets import QInputDialog
        deck = self.audio_engine.mixer.decks[deck_id]
        cue = deck.hot_cues.get(idx)
        if cue is None:
            return
        name, ok = QInputDialog.getText(self, tr("Rename hot cue"), tr("Name:"), text=cue.name)
        if ok and deck.rename_hot_cue(idx, name):
            self._persist_deck_cues_and_loop(deck_id)

    def _hotcue_menu(self, deck_id: str, idx: int | None, global_pos, at_sec: float | None = None):
        """Right-click on a pad or on the zoomed waveform. A set cue: jump / move / rename /
        colour / delete; an empty pad or blank waveform: set a cue (at the playhead or at the
        clicked time)."""
        from PySide6.QtGui import QIcon, QPixmap
        from PySide6.QtWidgets import QMenu
        deck = self.audio_engine.mixer.decks[deck_id]
        if deck.track is None:
            return
        cue = deck.hot_cues.get(idx) if idx else None
        menu = QMenu(self)
        if cue is not None:
            menu.addAction(tr("Jump to hot cue {n}", n=idx)).triggered.connect(
                lambda _c=False: deck._seek_sec(cue.position_sec))
            if at_sec is not None:
                menu.addAction(tr("Move here")).triggered.connect(
                    lambda _c=False: (deck.move_hot_cue(idx, at_sec, snap=deck.quantize),
                                      self._persist_deck_cues_and_loop(deck_id)))
            menu.addAction(tr("Move to playhead")).triggered.connect(
                lambda _c=False: (deck.move_hot_cue(idx, deck.position_sec, snap=deck.quantize),
                                  self._persist_deck_cues_and_loop(deck_id)))
            menu.addAction(tr("Rename…")).triggered.connect(lambda _c=False: self._rename_hotcue(deck_id, idx))
            colours = menu.addMenu(tr("Colour"))
            for name, col in zip(self.CUE_COLOR_NAMES, deck.HOTCUE_COLORS):
                swatch = QPixmap(12, 12)
                swatch.fill(QColor(theme.cue_color(col)))
                act = colours.addAction(QIcon(swatch), tr(name))
                act.setCheckable(True)
                act.setChecked(col.lower() == (cue.color or "").lower())
                act.triggered.connect(lambda _c=False, c=col: (deck.recolor_hot_cue(idx, c),
                                                               self._persist_deck_cues_and_loop(deck_id)))
            menu.addSeparator()
            menu.addAction(tr("Delete hot cue {n}", n=idx)).triggered.connect(
                lambda _c=False: self._delete_hotcue(deck_id, idx))
        elif idx:
            menu.addAction(tr("Set hot cue {n} at playhead", n=idx)).triggered.connect(
                lambda _c=False: self._add_hotcue_at(deck_id, deck.position_sec, idx))
        else:
            menu.addAction(tr("Add hot cue here")).triggered.connect(
                lambda _c=False: self._add_hotcue_at(deck_id, at_sec if at_sec is not None else deck.position_sec))
        menu.exec(global_pos)

    def _trigger_or_set_hotcue(self, deck_id: str, idx: int):
        deck = self.audio_engine.mixer.decks[deck_id]
        if idx in deck.hot_cues:
            deck.trigger_hot_cue(idx)   # nothing changed: no DB write
            return
        deck.set_hot_cue(idx)
        self._persist_deck_cues_and_loop(deck_id)

    # ---- controller / USB hotplug -----------------------------------------------------
    def _on_controller_status_change(self, slot_key: str, connected: bool, label: str):
        state = tr("{label} connected", label=label) if connected else tr("disconnected")
        logger.info("%s: %s", slot_key, state)
        # F-01/F-02 error handling: playback continues regardless; this is UI feedback only.
        self.notify(f"{slot_key}: {state}", "done" if connected else "warn")
        self._update_controller_indicators()

    def _update_controller_indicators(self):
        manager = self.controller_manager
        for slot_key, status in self.header.controller_status.items():
            letters = " ".join(theme.DECK_LETTERS[d] for d in DECK_PAIRS[slot_key])
            if not manager.slot_connected(slot_key):
                status.set_state("—", tr("Not connected · Decks {letters}", letters=letters), theme.GROOVE)
            else:
                name = manager.label_for_slot(slot_key)
                kind = "MIDI" if manager.kind_for_slot(slot_key) == "midi" else "HID"
                status.set_state(theme.short_controller_name(name), tr("{kind} · Decks {letters}", kind=kind, letters=letters),
                                 theme.controller_color(name, slot_key))
        for deck_id in DECK_IDS:
            color = self._accent_for_deck(deck_id)
            self.deck_widgets[deck_id].set_accent_color(color)
            self.zoom_waveforms[deck_id].accent_color = color
            self._lane_badges[deck_id].set_color(color)
            self.deck_strip.set_accent(deck_id, color)
            letter = theme.DECK_LETTERS[deck_id]
            if letter in self.mixer_widget.channel_strips:
                self.mixer_widget.channel_strips[letter].badge.set_color(color)
        for slot_key, bus in self.headphone_buses.items():
            if manager.slot_connected(slot_key):
                name = manager.label_for_slot(slot_key)
                letters = " ".join(theme.DECK_LETTERS[d] for d in DECK_PAIRS[slot_key])
                bus.set_identity(f"{theme.short_controller_name(name)} · {letters}",
                                 theme.controller_color(name, slot_key))
            else:
                bus.set_identity(tr("Not connected"), theme.GROOVE)

    def _init_local_library_sources(self):
        """The local library's source list (from settings, for a library from before sources were
        recorded) and the cursor for folders other apps register. Not for a temporary stand-in:
        it runs again once the real library is open."""
        store = self.library.stores["local"][0]
        if store.in_memory:
            return
        try:    # a library from before sources were recorded gets its source list once
            if library_sources.ensure_sources(store, self.settings.library_folders,
                                              self.settings.itunes_xml_path):
                self._sync_settings_sources()
        except Exception:  # noqa: BLE001 - the source list is informational; never block start-up
            logger.exception("could not derive the library sources")
        try:
            library_sources.init_source_cursor(store)
        except Exception:  # noqa: BLE001 - never block start-up
            logger.exception("could not initialise the library source cursor")

    def _try_reopen_local_library(self):
        """Every few seconds while the library file was locked at start-up: take the real one
        as soon as it is free. Stops for good once something was saved in the stand-in (it
        would be lost by the switch - the start-up warning said changes are not saved)."""
        if self._job_kind is not None:
            return                                   # a job is reading the stand-in: not now
        if not self.library.waiting_for_local():
            self._local_reopen_timer.stop()
            return
        if not self.library.reopen_local_if_free():
            return
        self._local_reopen_timer.stop()
        self._source_check_due = self._rescan_check_due = True
        self._init_local_library_sources()
        self._report_library_problems()
        self._refresh_library_view()
        self.notify(tr("The library is open now: changes are saved again."), "done")

    def _report_library_problems(self):
        """Tell the user about a library database that was damaged / unreadable (and what was
        done about it) or written by a newer moum deck - found when it was opened."""
        for kind, mount, detail in self.library.take_problems():
            if kind == "local":
                self._warn(tr("Library"), tr("The library database could not be used: {detail}", detail=detail))
            elif kind == "local_locked":
                self._warn(tr("Library"), tr(
                    "The library database is in use by another app (such as moum player), so a temporary "
                    "library is used for now. moum deck opens the real one by itself as soon as it is free. "
                    "Changes made until then are not saved; if you make any, restart moum deck to open the "
                    "real library."))
                logger.info("library locked at start-up: %s", detail)
            elif kind == "local_in_use":
                self._warn(tr("Library"), tr(
                    "The library database is damaged and could not be set aside, possibly because another app "
                    "such as moum player has it open. Quit that app and restart moum deck. Until then a temporary "
                    "library is used and changes are not saved.\n\n{detail}", detail=detail))
            elif kind == "newer" and mount:
                self._warn(tr("USB drive"), tr("{mount} was written by a newer moum deck. It can be read, but "
                                               "update this app to be safe.", mount=mount))
            elif kind == "newer":
                self._warn(tr("Library"), tr("The library was written by a newer moum deck. It can be read, "
                                             "but update this app to be safe."))

    def _on_usb_change(self, added: list[RemovableVolume], removed: list[RemovableVolume]):
        for vol in added:
            try:
                if not self.library.add_usb_store(vol.mountpoint):
                    continue                  # no moum deck library on it: the drive is left alone
            except Exception as exc:  # noqa: BLE001 - must not crash on unreadable media
                self._warn(tr("USB drive"), tr("Could not read {mount}: {exc}", mount=vol.mountpoint, exc=exc))
                continue
            self._report_library_problems()
            self._reattach_decks_of_store(vol.mountpoint)
        for vol in removed:
            self._detach_decks_of_store(vol.mountpoint)      # before the store's db is closed
            self.library.remove_usb_store(vol.mountpoint)
            self._warn_if_playing_from(vol.mountpoint)
        if added or removed:
            self._refresh_library_view()
        if added:
            self._start_retag_if_needed()

    def _detach_decks_of_store(self, mountpoint: str):
        """A removed USB drive's database is closed: decks playing from it (the audio is in
        memory) stop being tied to the library so no later cue / loop edit writes to it."""
        for deck_id, deck in self.audio_engine.mixer.decks.items():
            resolved = getattr(deck, "_resolved_track", None)
            if resolved is not None and resolved.store_key == mountpoint:
                self.__dict__.setdefault("_detached_decks", {})[deck_id] = resolved
                deck._resolved_track = None
                self._loaded_tracks.pop(deck_id, None)
                self._cue_signature.pop(deck_id, None)
        for deck_id, (key, _seq) in list(self._loading.items()):
            if key[0] == mountpoint:
                del self._loading[deck_id]

    def _reattach_decks_of_store(self, mountpoint: str):
        """The drive is back: decks that were detached from it get the same track in the new
        store, so cue / loop / grid edits are saved again (the next UI tick persists them)."""
        detached = self.__dict__.get("_detached_decks", {})
        for deck_id, old in list(detached.items()):
            if old.store_key != mountpoint:
                continue
            deck = self.audio_engine.mixer.decks[deck_id]
            if getattr(deck, "_resolved_track", None) is not None or deck.track is None:
                del detached[deck_id]          # something else was loaded meanwhile
                continue
            new = self.library.rebind(old)
            if new is not None:
                deck._resolved_track = new
                del detached[deck_id]

    def _warn_if_playing_from(self, mountpoint: str):
        for deck_id, deck in self.audio_engine.mixer.decks.items():
            if deck.track and str(deck.track.path).startswith(mountpoint) and deck.playing:
                self._warn(tr("USB drive removed"),
                    tr("The USB drive holding deck {deck}'s track was removed while playing.", deck=theme.DECK_LETTERS[deck_id]),
                )

    # ---- library -----------------------------------------------------
    def _refresh_library_view(self):
        self._refresh_library_list()
        self._refresh_library_sidebar()

    def _library_rows(self):
        """The ResolvedTracks the list should show now (before the widget's own arranging):
        the collection, a playlist (in its order) or the recent plays, narrowed by the search box."""
        from ..library.search import filter_items

        snapshot = self.library.browse()
        if self.library_widget.is_history_view():
            # recently played, newest first (each track once, at its latest play; USB plays too)
            seen: dict[tuple[str, int], None] = {}
            for key, tid, _played in self.library.history(limit=1000):
                seen.setdefault((key, tid), None)
            rows = [r for r in (snapshot.lookup(k, t) for k, t in seen) if r is not None]
        elif self._selected_playlist_id is not None:
            # Playlists are local-store only: keep the playlist's tracks of "local", in its order
            playlist = self.library.stores["local"][0].get_playlist(self._selected_playlist_id)
            rows = ([r for r in (snapshot.lookup("local", tid) for tid in playlist.track_ids) if r is not None]
                    if playlist else [])
        else:
            rows = snapshot.rows
        return snapshot, filter_items(rows, self.library_widget.search_box.text(), lambda r: r.track)

    def _refresh_library_list(self):
        """Re-fill the track list (search / sort / playlist / data changed). Works on the
        cached in-memory library; nothing here touches the database or the files."""
        from ..library.manager import LazyPaths

        snapshot, resolved = self._library_rows()
        pc = tr("PC")
        self.library_widget.set_tracks([r.track for r in resolved],
                                       [pc if r.store_key == "local" else "USB" for r in resolved],
                                       LazyPaths(resolved))
        # row numbers handed out by the list widget (controller LOAD etc.) refer to its own
        # arrangement, so mirror that order here
        self._browse_snapshot = snapshot
        by_row = [snapshot.for_track(t) for t in self.library_widget.model.tracks]
        self._resolved_by_row = [r for r in by_row if r is not None]

    def _sync_resolved_rows(self):
        """The list was only re-ordered on screen (header sort): mirror the new row order."""
        snapshot = getattr(self, "_browse_snapshot", None)
        if snapshot is None:
            return self._refresh_library_view_keep_scroll()
        by_row = [snapshot.for_track(t) for t in self.library_widget.model.tracks]
        self._resolved_by_row = [r for r in by_row if r is not None]

    def _refresh_library_sidebar(self):
        """Sources / playlists / recent counts. The widget rebuilds its rows only when the
        numbers or names changed."""
        snapshot = self.library.browse()
        sources = []
        for key in list(self.library.stores):
            name = tr("Collection") if key == "local" else tr("USB · {name}", name=Path(key).name or key)
            sources.append((name, str(snapshot.counts.get(key, 0))))
        playlists = self.library.stores["local"][0].list_playlists()
        history_count = len({(k, t) for k, t, _p in self.library.history(limit=1000)})
        history = [(tr("Recent"), str(history_count))] if history_count else []
        self.library_widget.set_sidebar(sources, playlists, history)

    # ---- background library jobs (scan / iTunes import / bulk analysis) ---------------
    def _begin_job(self, kind: str, text: str, source_id: int | None = None) -> bool:
        """Claim the single job slot and show the gauge. Returns False if one is running."""
        if self._job_kind is not None:
            self.notify(tr("Another library task is still running - wait or cancel it."), "warn")
            return False
        self._job_kind = kind
        self._job_source_id = source_id
        self._job_cancel.clear()
        self.library_widget.show_progress(text, 0, 0)
        self._push_job_state(text, 0, 0)
        if kind in ("scan", "import", "retag", "rescan"):
            self._job_refresh_timer.start()
        return True

    def _run_job(self, kind: str, work):
        """Run `work(progress, should_cancel)` on a low-priority daemon thread; everything it
        reports reaches the GUI thread through the relay's queued signals."""
        cancel = self._job_cancel
        last = [0.0]

        def progress(done: int, total: int, name: str):
            now = time.monotonic()
            if done == 0 or done >= total or now - last[0] >= 0.1:   # <= 10 UI updates / s
                last[0] = now
                self._relay.job_progress.emit(kind, done, total, name)

        def run():
            library_jobs.lower_current_thread_priority()
            try:
                result = work(progress, cancel.is_set)
            except Exception as exc:  # noqa: BLE001 - surfaced to the user, never crash the thread
                logger.exception("library job %s failed", kind)
                result = exc
            self._relay.job_finished.emit(kind, result)

        threading.Thread(target=run, name=f"library-{kind}", daemon=True).start()

    def _on_job_cancel(self):
        if self._job_kind is not None:
            self._job_cancel.set()
            self.library_widget.progress_label.setText(tr("Cancelling..."))
            self._push_job_state(tr("Cancelling..."), 0, 0)

    def _on_job_progress(self, kind: str, done: int, total: int, name: str):
        if kind != self._job_kind or self._job_cancel.is_set():
            return
        verb = {"scan": tr("Scanning"), "import": tr("Importing"), "analyze": tr("Analyzing"),
                "retag": tr("Reading tags"), "rescan": tr("Reading tags")}.get(kind, kind)
        text = f"{verb}  {done} / {total}" + (f"  ·  {name}" if name else "")
        self.library_widget.show_progress(text, done, total)
        self._push_job_state(text, done, total)

    def _on_job_item_done(self, payload):
        store_key, track_id, rel_path, fields = payload
        if store_key in self.library.stores:
            self.library_widget.update_track_fields(track_id, rel_path, **fields)

    def _on_job_finished(self, kind: str, result):
        self._job_refresh_timer.stop()
        if self.library.stores["local"][0].closed:
            return                          # the window is closing: nothing left to refresh
        self._job_kind = None
        scan_folder, scan_source = self._job_scan_folder, self._job_source_id
        self._job_source_id = None
        self._job_scan_folder = None
        self._source_check_due = True      # a folder registered by another app meanwhile: scanned when idle
        self._player_changes_due = True     # rows for tracks the scan / import just added
        self.library_widget.hide_progress()
        self._refresh_library_view_keep_scroll()
        self._job_state = None
        if self.settings_page is not None:
            self.settings_page.set_job_state(None)
            self.settings_page.refresh_library()     # counts / last scanned changed
        if isinstance(result, Exception):
            self._warn(tr("Library"), tr("The task stopped with an error:\n{err}", err=result))
            return
        cancelled = result.cancelled
        if kind == "scan":
            if result.failed:
                names = "\n".join(p.name for p, _ in result.failed[:10])
                self._warn(tr("Scan"), tr("Some files could not be read:\n{names}", names=names))
            n = len(result.added_or_updated)
            if result.deferred and not cancelled:
                self._on_scan_deferred(scan_folder, scan_source, n, len(result.deferred))
            else:
                if not cancelled and scan_source is not None:
                    self._deferred_scan_retried.discard(scan_source)   # done: a later lock gets a retry again
                message = (tr("Scan cancelled: {n} added/updated", n=n) if cancelled
                           else tr("Scan finished: {n} added/updated", n=n))
                skipped = len(getattr(result, "skipped_original", []) or [])
                if skipped:
                    # the user's own folder may be called _Original: say that it was left out
                    message += tr(" - skipped {k} _original folder(s) (moum player's spare copies)", k=skipped)
                self.notify(message, "done")
                if not cancelled:
                    self._offer_original_cleanup()
        elif kind in ("retag", "rescan"):
            n = result.updated
            self.notify(tr("Tag update cancelled: {n} tracks", n=n) if cancelled else tr("Tag update finished: {n} tracks", n=n), "info" if cancelled else "done")
            if kind == "rescan" and result.failed:
                self._schedule_rescan_retry()
        elif kind == "import":
            n = result.imported
            self.notify(tr("Import cancelled: {n} tracks", n=n) if cancelled else tr("Import finished: {n} tracks", n=n), "info" if cancelled else "done")
        elif kind == "analyze":
            n = result.analyzed
            msg = (tr("Analysis cancelled: {n} analysed", n=n) if cancelled else tr("Analysis finished: {n} analysed", n=n))
            if result.failed:
                msg += tr(", {k} failed", k=len(result.failed))
            self.notify(msg, "warn" if result.failed else "done")
            if result.failed:
                names = "\n".join(n for n, _ in result.failed[:10])
                self._warn(tr("Analysis"),
                                    tr("{k} track(s) could not be analysed:\n{names}", k=len(result.failed), names=names))

    # ---- changes made by another process (ui/library_watch.py) ------------------------
    def _library_idle(self) -> bool:
        """A reload of the library views would not cut into anything the user (or a
        background task of ours) is doing right now."""
        from PySide6.QtWidgets import QApplication
        from .library_watch import is_dragging

        if self._job_kind is not None or self._loading or self._reanalysing:
            return False                     # scan / import / analysis / track load running
        if is_dragging() or self.library_widget.model.drag_tracks:
            return False
        if QApplication.mouseButtons() != Qt.NoButton:
            return False                     # a press / drag / rubber-band in progress
        if QApplication.activePopupWidget() is not None or QApplication.activeModalWidget() is not None:
            return False                     # context menu, rename / confirm dialog
        if self.library_widget.genre_field.hasFocus():
            return False                     # typing a genre: its editingFinished needs the old track
        return True

    def _on_external_library_change(self):
        """Another process committed to the local library: drop the cached track list and
        refill the list, playlists and sidebar the same way a finished scan does."""
        self.library.reload_local_after_external_change()
        store = self.library.stores["local"][0]
        if self._selected_playlist_id is not None and store.get_playlist(self._selected_playlist_id) is None:
            self._selected_playlist_id = None      # the shown playlist was deleted elsewhere
        self._refresh_library_view_keep_scroll()
        if self.settings_page is not None:
            self.settings_page.refresh_library()   # sources / counts
        logger.info("local library changed by another process; views reloaded")
        self._rescan_check_due = True
        self._start_requested_rescans()
        self._source_check_due = True
        self._check_external_sources()
        self._player_changes_due = True
        self._start_player_changes()

    def _idle_source_check(self):
        """ExternalChangeWatcher's after_tick: a source check that had to wait (a job was
        running, or the window was busy) runs once the window is idle."""
        if self._rescan_check_due and self._library_idle():
            self._start_requested_rescans()
        if self._deferred_scan_due and self._library_idle():
            self._start_deferred_scans()
        if self._source_check_due and self._library_idle():
            self._check_external_sources()
        if self._player_changes_due:
            self._start_player_changes()
        if self._player_changes_refresh_due and self._library_idle():
            self._player_changes_refresh_due = False
            self._refresh_library_view_keep_scroll()

    def _start_player_changes(self):
        """Apply what moum player handed over in player_changes (ratings, plays, its playlists)
        on a worker thread with its own sqlite connection: waiting for moum player's write never
        stops this window or the store's other users. When the pass is over the cached tracks
        and the views are refreshed here (_on_player_changes_done). Not while a scan / import
        writes (tried again after it)."""
        from ..library import player_changes

        if not self._player_changes_due or self._player_changes_running or self._job_kind is not None:
            return
        self._player_changes_due = False
        store = self.library.stores["local"][0]
        try:
            if not player_changes.pending(store):
                return
        except Exception:  # noqa: BLE001 - a background check must never take the window down
            logger.exception("could not read player_changes")
            return
        self._player_changes_running = True
        self._player_changes_stop.clear()

        def work():
            total, retry = None, False
            try:
                total = player_changes.apply_all(store, should_stop=self._player_changes_stop.is_set,
                                                 refresh_cache=False)
            except sqlite3.OperationalError as exc:
                # moum player is writing (the library stays locked past the busy wait): the
                # rows are still there - tried again on the next check
                logger.info("player_changes not applied yet (%s); trying again later", exc)
                retry = True
            except Exception:  # noqa: BLE001 - a worker must never take the app down
                logger.exception("applying player_changes failed")
            self._relay.player_changes_done.emit((store, total, retry))
        self._player_changes_thread = threading.Thread(target=work, daemon=True, name="moum-player-changes")
        self._player_changes_thread.start()

    def _on_player_changes_done(self, payload):
        store, total, retry = payload
        self._player_changes_running = False
        self._player_changes_thread = None
        if retry:
            self._player_changes_due = True
        if total is None or store.closed:
            return
        if total.applied or total.invalid or total.expired:
            logger.info("moum player changes: %d applied, %d not usable, %d expired, %d kept",
                        total.applied, total.invalid, total.expired, total.kept)
        if total.rating_track_ids:
            store.refresh_cached_tracks(total.rating_track_ids)
        if total.changed:
            if self._library_idle():
                self._refresh_library_view_keep_scroll()
            else:
                self._player_changes_refresh_due = True

    def _start_requested_rescans(self):
        """Re-read the files another app (moum player) listed in rescan_requests after it
        rewrote their tags - only those, as a short background job (tag columns only)."""
        from ..library.scanner import apply_rescan_requests

        if not self._rescan_check_due or self._job_kind is not None:
            return                               # still due: tried again when the job is over
        self._rescan_check_due = False
        store = self.library.stores["local"][0]
        if store.in_memory or store.closed:
            return
        try:
            if not store.pending_rescan_requests():
                return
        except Exception:  # noqa: BLE001 - a background check must never take the window down
            logger.exception("could not read the re-read requests")
            return
        if not self._begin_job("rescan", tr("Reading tags  starting...")):
            self._rescan_check_due = True
            return

        def work(progress, should_cancel):
            return apply_rescan_requests(store, None, progress=progress, should_cancel=should_cancel,
                                         yield_sec=0.002)
        self._run_job("rescan", work)

    def _schedule_rescan_retry(self):
        """Requests whose file could not be read stay in the table: look again after a delay
        (never at once - a file that stays locked would keep the job looping)."""
        if getattr(self, "_rescan_retry_pending", False):
            return
        self._rescan_retry_pending = True
        QTimer.singleShot(RESCAN_RETRY_DELAY_MS, self, self._on_rescan_retry)

    def _on_rescan_retry(self):
        self._rescan_retry_pending = False
        self._rescan_check_due = True
        if self._library_idle():
            self._start_requested_rescans()      # else: the next idle tick picks it up

    def _on_scan_deferred(self, folder: str | None, source_id: int | None, n: int, left: int):
        """A scan stopped part way because another app kept the library locked too long. A folder
        that app registered is tried again once, after a while (nothing else would scan it again:
        the source check has moved past it); otherwise - or when the retry is cut short too - the
        user is told which folder and where to scan it again."""
        folder = folder or ""
        external = source_id is not None and source_id not in self._own_source_ids
        if folder and external and source_id not in self._deferred_scan_retried:
            self._deferred_scan_retried.add(source_id)
            logger.info("scan of %s (source %s) left %d file(s) for later: trying again in %d s",
                        folder, source_id, left, DEFERRED_SCAN_RETRY_DELAY_MS // 1000)
            QTimer.singleShot(DEFERRED_SCAN_RETRY_DELAY_MS, self,
                              lambda: self._on_deferred_scan_retry(folder, source_id, left))
            self.notify(tr(
                "Scan stopped part way ({k} file(s) left) because another app is using the library; "
                "moum deck tries again shortly: {path}", k=left, path=folder), "warn")
            return
        self.notify(tr("Scan stopped part way: {n} added/updated, {k} left for later", n=n, k=left), "warn")
        self._warn(tr("Scan"), tr(
            "Another app (such as moum player) kept the library busy for too long, so {n} file(s) in "
            "this folder were not read:\n{path}\n\nOnce that app has finished, open Settings > Library "
            "and press Rescan for this folder.", n=left, path=folder))

    def _on_deferred_scan_retry(self, folder: str, source_id: int, left: int):
        self._deferred_scan_due.append((folder, source_id, left))
        self._start_deferred_scans()             # else: the next idle tick picks it up

    def _start_deferred_scans(self):
        """The one automatic retry of a folder another app registered whose scan was cut short
        (only while the window is idle, and only if the folder is still a source and still there:
        a folder that is gone - a drive taken out meanwhile - would "scan" as empty and be marked
        scanned with its files never read)."""
        if not self._deferred_scan_due or not self._library_idle():
            return
        store = self.library.stores["local"][0]
        if store.in_memory or store.closed:
            return                               # still due: the real library is not open
        folder, source_id, left = self._deferred_scan_due[0]
        try:
            still_a_source = any(r["id"] == source_id for r in store.list_source_rows())
        except Exception:  # noqa: BLE001 - a background check must never take the window down
            logger.exception("could not read the library sources")
            return
        if not still_a_source:
            self._deferred_scan_due.pop(0)
            logger.info("not scanning %s again: its source was removed", folder)
            return
        if not Path(folder).is_dir():
            self._deferred_scan_due.pop(0)
            logger.info("not scanning %s again: the folder is not there now", folder)
            self.notify(tr("Scan stopped part way: {k} file(s) left", k=left), "warn")
            self._warn(tr("Scan"), tr(
                "{n} file(s) in this folder were not read because another app (such as moum player) kept "
                "the library busy, and the folder cannot be found now (a drive may have been removed):"
                "\n{path}\n\nOnce it is back, open Settings > Library and press Rescan for this folder.",
                n=left, path=folder))
            return
        if self._on_scan_folder(folder, source_id=source_id):
            self._deferred_scan_due.pop(0)
            logger.info("scanning %s (source %s) again after a long lock", folder, source_id)
            self.notify(tr("Scanning a folder again: {path}", path=folder), "info")

    def _check_external_sources(self):
        """Scan the next folder another app (moum player) added to library_sources - only that
        folder, through the ordinary scan job; the following one after this scan has finished."""
        if not self._source_check_due or self._job_kind is not None:
            return
        store = self.library.stores["local"][0]
        self._source_check_due = False
        if store.in_memory or store.closed:
            return
        try:
            check = library_sources.next_external_folder(store, self._own_source_ids)
        except Exception:  # noqa: BLE001 - a background check must never take the window down
            logger.exception("could not check the library sources for new folders")
            return
        for row in check.duplicates:
            logger.info("dropped source %s (%s): the same folder is already a source", row["id"], row["path"])
        if check.duplicates or check.skipped:
            self._sync_settings_sources()
            if self.settings_page is not None:
                self.settings_page.refresh_library()
        row = check.scan
        if row is None:
            return
        logger.info("scanning folder %s registered by another app (source %s)", row["path"], row["id"])
        self._source_check_due = True            # look for the next one after this scan
        if self._on_scan_folder(library_sources.canonical_folder(row["path"]), source_id=row["id"]):
            self.notify(tr("Scanning a folder another app added: {path}", path=row["path"]), "info")

    def _refresh_library_view_keep_scroll(self):
        bar = self.library_widget.table.verticalScrollBar()
        pos = bar.value()
        self._refresh_library_view()
        bar.setValue(pos)

    def _on_scan_folder(self, folder: str, source_id: int | None = None) -> bool:
        """Scan `folder` as a background job (False: another job is running). `source_id`: the
        source row it belongs to when that already exists (a folder another app registered);
        otherwise the folder is recorded as a source here."""
        from ..library.scanner import scan_folder

        store, _root = self.library.stores["local"]
        if not self._begin_job("scan", tr("Scanning  counting files...")):
            return False
        if source_id is None:
            source_id = library_sources.record_folder(store, folder)     # remembered: Settings > Library
            self._own_source_ids.add(source_id)
        self._job_source_id = source_id
        self._job_scan_folder = folder
        self._sync_settings_sources()
        self._push_job_state(tr("Scanning  counting files..."), 0, 0)

        def work(progress, should_cancel):
            result = scan_folder(store, Path(folder), store_root=None, progress=progress,
                                 should_cancel=should_cancel, yield_sec=0.002)
            if not result.cancelled and not result.deferred:   # a folder left half done is not "scanned"
                library_sources.finish_source(store, source_id)
            return result
        self._run_job("scan", work)
        return True

    def _on_itunes_import(self, xml_path: str):
        from ..library.itunes_import import parse_itunes_library

        store, _ = self.library.stores["local"]
        if not self._begin_job("import", tr("Importing  reading library file...")):
            return
        source_id = library_sources.record_itunes(store, xml_path)
        self._own_source_ids.add(source_id)
        self._job_source_id = source_id
        self.settings.itunes_xml_path = str(xml_path)
        self._sync_settings_sources()
        self._push_job_state(tr("Importing  reading library file..."), 0, 0)

        def work(progress, should_cancel):
            tracks = parse_itunes_library(Path(xml_path))   # ITunesLibraryError -> shown as error
            result = library_jobs.import_itunes_tracks(store, tracks, progress=progress,
                                                       should_cancel=should_cancel, yield_sec=0.002,
                                                       source_id=source_id)
            if not result.cancelled:
                library_sources.finish_source(store, source_id)
            return result
        self._run_job("import", work)

    # ---- library sources (Settings > Library) ---------------------------------------------
    def _sync_settings_sources(self):
        """Keep AppSettings.library_folders / itunes_xml_path in step with the recorded sources."""
        try:
            rows = self.library.stores["local"][0].list_source_rows()
        except Exception:  # noqa: BLE001
            return
        folders = [r["path"] for r in rows if r["kind"] == library_sources.KIND_FOLDER]
        itunes = [r["path"] for r in rows if r["kind"] == library_sources.KIND_ITUNES and r["path"]]
        changed = folders != self.settings.library_folders
        self.settings.library_folders = folders
        if self.settings.itunes_xml_path not in itunes:
            self.settings.itunes_xml_path = itunes[-1] if itunes else ""
            changed = True
        if changed:
            try:
                self.settings.save()
            except OSError:
                logger.exception("could not save the library sources")

    def _library_snapshot(self):
        return library_sources.snapshot(self.library.stores)

    def _push_job_state(self, text: str, done: int, total: int):
        self._job_state = {"kind": self._job_kind, "source_id": self._job_source_id,
                           "text": text, "done": done, "total": total}
        if self.settings_page is not None:
            self.settings_page.set_job_state(self._job_state)

    def _on_source_rescan(self, source_id: int):
        """Settings > Library > Rescan / Re-import: the same background job as adding it."""
        store, _ = self.library.stores["local"]
        src = next((s for s in library_sources.list_sources(store) if s.id == source_id), None)
        if src is None or not src.path:
            return
        if not src.available:
            self.notify(tr("{path} was not found - plug the drive in or remove this source.",
                                            path=src.path), "warn")
            return
        if src.kind == library_sources.KIND_FOLDER:
            # the row may hold moum player's lower-cased spelling; track paths need the real one
            self._on_scan_folder(library_sources.canonical_folder(src.path), source_id=src.id)
        else:
            self._on_itunes_import(src.path)

    @staticmethod
    def removal_message(plan) -> str:
        """The confirmation text for removing a source (states how many tracks go)."""
        lines = [trn("{n} track will be removed from the moum deck library.",
                     "{n} tracks will be removed from the moum deck library.", len(plan.remove_ids))]
        if plan.in_playlists:
            lines.append(trn("{n} of them is in a playlist and will be taken out of it too.",
                             "{n} of them are in playlists and will be taken out of them too.", plan.in_playlists))
        lines.append(tr("Cue points, loops, beat grids and play history saved for these tracks are deleted as well."))
        if plan.kept_shared:
            lines.append(trn("{n} track stays because another folder or library still includes it.",
                             "{n} tracks stay because another folder or library still includes them.", plan.kept_shared))
        lines.append(tr("Your music files on disk are not touched. Adding the source again brings the tracks "
                        "back, but not their playlists or saved cues."))
        return "\n\n".join(lines)

    def _confirm_remove_source(self, plan) -> bool:
        box = QMessageBox(QMessageBox.Warning, tr("Remove from library"),
                          tr("Stop loading \"{path}\"?", path=plan.source.path or tr("iTunes / Music library")),
                          QMessageBox.NoButton, self)
        box.setInformativeText(self.removal_message(plan))
        remove = box.addButton(tr("Remove"), QMessageBox.DestructiveRole)
        cancel = box.addButton(tr("Cancel"), QMessageBox.RejectRole)
        box.setDefaultButton(cancel)          # the safe answer is the default
        box.exec()
        return box.clickedButton() is remove

    def _on_source_remove(self, source_id: int):
        """Settings > Library > Remove: stop loading a source. Its tracks leave the library
        (and playlists / history / saved cues with them); the music files are not touched."""
        if self._job_kind is not None:
            self.notify(tr("Another library task is still running - wait or cancel it."), "warn")
            return
        store, _ = self.library.stores["local"]
        plan = library_sources.plan_removal(store, source_id)
        if plan is None:
            if self.settings_page is not None:
                self.settings_page.refresh_library()
            return
        if not self._confirm_remove_source(plan):
            return
        from PySide6.QtWidgets import QApplication
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            library_sources.remove_source(store, source_id)
        finally:
            QApplication.restoreOverrideCursor()
        self._detach_removed_tracks(set(plan.remove_ids))
        self._sync_settings_sources()
        self._refresh_library_view()
        if self.settings_page is not None:
            self.settings_page.refresh_library()
        self.notify(trn("Removed {n} track from the library", "Removed {n} tracks from the library", len(plan.remove_ids)), "done")

    def _detach_removed_tracks(self, removed_ids: set[int]):
        """Decks keep playing a track whose library row was just removed (the audio is in
        memory); they only stop being tied to the library, so no later cue / grid edit tries
        to write to a row that no longer exists. Loads still in flight for it are dropped."""
        for deck_id, deck in self.audio_engine.mixer.decks.items():
            resolved = getattr(deck, "_resolved_track", None)
            if resolved is not None and resolved.store_key == "local" and resolved.track.id in removed_ids:
                deck._resolved_track = None
                self._loaded_tracks.pop(deck_id, None)
                self._cue_signature.pop(deck_id, None)
        for deck_id, (key, _seq) in list(self._loading.items()):
            if key[0] == "local" and key[1] in removed_ids:
                del self._loading[deck_id]

    def _on_analyze_tracks(self, tracks: list):
        items = []
        for t in tracks:
            r = self._resolve_track(t)
            if r is not None:
                items.append(library_jobs.AnalysisItem(r.store_key, r.store, r.store_root, r.track))
        if items:
            self._start_analysis(lambda: items, force=True)

    def _on_analyze_all(self):
        if self._analysis_would_disturb_a_deck():
            return
        rows = list(self.library.browse().rows)   # what this machine can play (hidden m4a would only fail)

        def gather():
            items = [library_jobs.AnalysisItem(r.store_key, r.store, r.store_root, r.track) for r in rows]
            return library_jobs.collect_unanalysed(items)
        self._start_analysis(gather, force=False)

    def _analysis_would_disturb_a_deck(self) -> bool:
        """Analysing every track keeps the CPU busy for a long time. While a deck is playing
        (or being scratched), ask first; the safe answer (No) is the default. True = do not start."""
        if self._job_kind is not None:               # another task: _begin_job says so
            return False
        if not any(d.in_hand for d in self.audio_engine.mixer.decks.values()):
            return False
        answer = QMessageBox.question(
            self, tr("Analyze all"),
            tr("A deck is playing. Analysing every track not analysed yet keeps the computer busy "
               "for a while and can make the sound stutter.\n\nStart now?"),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        return answer != QMessageBox.Yes

    def _start_analysis(self, gather, force: bool):
        if not self._begin_job("analyze", "Analyzing  preparing..."):
            return

        def work(progress, should_cancel):
            items = gather()

            def item_done(it):
                t = it.track
                self._relay.job_item_done.emit(
                    (it.store_key, t.id, t.rel_path,
                     {"bpm": t.bpm, "musical_key": t.musical_key, "duration_sec": t.duration_sec}))
            return library_jobs.run_bulk_analysis(items, progress=progress, should_cancel=should_cancel,
                                                  on_item_done=item_done, force=force)
        self._run_job("analyze", work)

    def _on_library_sort_changed(self, key: str, descending: bool):
        self.settings.library_sort_key = key
        self.settings.library_sort_desc = descending
        self.settings.save()
        self._sync_resolved_rows()      # keep _resolved_by_row in the new row order

    def _on_playlist_order_changed(self, playlist_id, tracks: list):
        """Drag / Move up-down in a playlist view: persist the new order. Playlists live in
        the local store; the visible tracks are exactly the playlist's (reordering is only
        offered unfiltered)."""
        store, _ = self.library.stores["local"]
        playlist = store.get_playlist(playlist_id)
        if playlist is None or self._is_player_playlist(playlist_id):
            self._refresh_library_view_keep_scroll()   # put the dragged rows back
            return
        ids = [t.id for t in tracks if t.id in set(playlist.track_ids)]
        ids += [tid for tid in playlist.track_ids if tid not in set(ids)]   # never drop a track
        store.set_playlist_tracks(playlist_id, ids)
        self._refresh_library_view_keep_scroll()

    def _start_retag_if_needed(self):
        """Re-read the tags of stores scanned before the tag reader learnt album / artist
        for every format; one background job with the usual progress gauge."""
        from ..library.scanner import needs_retag, retag_store

        try:
            todo = [(key, store, root) for key, (store, root) in list(self.library.stores.items())
                    if needs_retag(store)]
        except Exception:  # noqa: BLE001 - a store closed meanwhile (window closing) / unreadable USB db
            logger.debug("retag check skipped", exc_info=True)
            return
        if not todo or self._job_kind is not None:
            return
        if not self._begin_job("retag", tr("Reading tags  starting...")):
            return

        def work(progress, should_cancel):
            total = None
            for _key, store, root in todo:
                total = retag_store(store, root, progress=progress, should_cancel=should_cancel,
                                    yield_sec=0.002)
                if total.cancelled:
                    break
            return total
        self._run_job("retag", work)

    def _on_remove_from_playlist(self, playlist_id, tracks: list):
        """Del / context menu in a playlist: take the tracks out of it (not the library)."""
        store, _ = self.library.stores["local"]
        playlist = store.get_playlist(playlist_id)
        if playlist is None or self._is_player_playlist(playlist_id):
            return
        gone = {t.id for t in tracks}
        store.set_playlist_tracks(playlist_id, [tid for tid in playlist.track_ids if tid not in gone])
        self._refresh_library_view_keep_scroll()
        self.notify(tr('Removed {n} track(s) from "{name}"', n=len(gone & set(playlist.track_ids)), name=playlist.name), "done")

    def _on_playlist_selected(self, playlist_id):
        self._selected_playlist_id = playlist_id
        self._refresh_library_view()

    def _resolve_track(self, track: Track):
        """Find the ResolvedTrack (store + resolved path) a bare Track from the library
        widget refers to. rel_path disambiguates since Track.id is only unique within
        its own store (see library/manager.py's ResolvedTrack docstring)."""
        snapshot = getattr(self, "_browse_snapshot", None)
        found = snapshot.for_track(track) if snapshot is not None else None
        if found is not None:
            return found
        return next((r for r in self._resolved_by_row
                     if r.track.id == track.id and r.track.rel_path == track.rel_path), None)

    def _on_genre_edited(self, track: Track, genre: str):
        resolved = self._resolve_track(track)
        if resolved is None:
            return
        resolved.store.update_track_fields(track.id, genre=genre)
        self._refresh_library_view()

    def _on_rating_changed(self, track: Track, rating: int):
        resolved = self._resolve_track(track)
        if resolved is None:
            return
        resolved.store.update_track_fields(track.id, rating=rating)
        self._refresh_library_view()

    def _on_preview_requested(self, track: Track):
        import sounddevice as sd

        if getattr(self, "_preview_active", False):
            sd.stop()
            self._preview_active = False
            self.library_widget.preview_button.setText(tr("Preview in phones"))
            return
        resolved = self._resolve_track(track)
        if resolved is None:
            return
        self._preview_active = True
        self.library_widget.preview_button.setText(tr("Stop preview"))
        threading.Thread(target=self._preview_worker, args=(resolved,), daemon=True).start()

    def _preview_worker(self, resolved: ResolvedTrack):
        import sounddevice as sd

        from ..audio.decode import DecodeError, UnsupportedFormatError, load_audio

        try:
            loaded = load_audio(resolved.abs_path)
        except (DecodeError, UnsupportedFormatError, FileNotFoundError) as exc:
            self._relay.preview_error.emit(str(exc))
            return
        # System default output device, entirely separate from the DJ mixer/decks - an
        # audition must never reach the master bus (F-15's "試聴がマスターに出ない").
        sd.play(loaded.samples, loaded.samplerate)
        sd.wait()
        self._relay.preview_finished.emit()

    def _on_preview_finished(self):
        self._preview_active = False
        self.library_widget.preview_button.setText(tr("Preview in phones"))

    def _on_preview_error(self, message: str):
        self._preview_active = False
        self.library_widget.preview_button.setText(tr("Preview in phones"))
        self._warn(tr("Preview"), tr("Could not preview this track:\n{msg}", msg=message))

    def _on_new_playlist_requested(self, name: str):
        store, _ = self.library.stores["local"]
        self._last_playlist_id = store.create_playlist(name)
        self._refresh_library_view()

    def _is_player_playlist(self, playlist_id) -> bool:
        """moum player's playlist (it sends the whole playlist again, so edits here would be
        lost): say so instead of editing it."""
        store, _ = self.library.stores["local"]
        playlist = store.get_playlist(playlist_id) if playlist_id is not None else None
        if playlist is None or playlist.origin != "player":
            return False
        self.notify(tr('"{name}" comes from moum player - edit it there, or duplicate it to edit a copy here.',
               name=playlist.name), "warn")
        return True

    def _offer_original_cleanup(self):
        """Tracks listed from moum player's "_original" folders by scans before they were left
        out: ask once whether to take them out of the library (default: keep them). Not while
        a deck is playing or being scratched (the question is modal): the next scan asks instead."""
        if self.settings.original_cleanup_asked:
            return
        if any(d.in_hand for d in self.audio_engine.mixer.decks.values()):
            return
        store = self.library.stores["local"][0]
        try:
            found = library_sources.tracks_in_skipped_original(store)
        except Exception:  # noqa: BLE001 - a closed / unreadable store: ask another time
            logger.debug("original-folder check skipped", exc_info=True)
            return
        if not found:
            return
        self.settings.original_cleanup_asked = True
        self._save_settings_safely()
        folders: list[str] = []
        for t in found:
            folder = str(Path(t.rel_path).parent)
            if folder not in folders:
                folders.append(folder)
        shown = "\n".join(f"  {f}" for f in folders[:3])
        if len(folders) > 3:
            shown += "\n  " + tr("... and {n} more folder(s)", n=len(folders) - 3)
        answer = QMessageBox.question(
            self, tr("Tracks in _original folders"),
            tr("{n} track(s) in the library are in \"_original\" folders - the spare copies moum player "
               "keeps next to your music. Scans now leave these folders out.\n\n"
               "Take them out of the library? Their hot cues, loops, beat grid and play history in "
               "moum deck go with them, and they leave your playlists. The music files are not touched.",
               n=len(found)) + "\n\n" + shown,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        ids = [t.id for t in found]
        store.delete_tracks(ids)
        self._detach_removed_tracks(set(ids))
        self._refresh_library_view_keep_scroll()
        self.notify(tr("Took {n} track(s) in _original folders out of the library", n=len(found)), "done")

    def _on_rename_playlist_requested(self, playlist_id, name: str):
        if self._is_player_playlist(playlist_id):
            return
        store, _ = self.library.stores["local"]
        store.rename_playlist(playlist_id, name)
        self._refresh_library_view()

    def _on_duplicate_playlist_requested(self, playlist_id):
        """A deck copy of a playlist (the way to edit one of moum player's)."""
        store, _ = self.library.stores["local"]
        playlist = store.get_playlist(playlist_id)
        if playlist is None:
            return None
        new_id = store.duplicate_playlist(playlist_id, tr("{name} (copy)", name=playlist.name))
        self._selected_playlist_id = new_id
        self._refresh_library_view()
        return new_id

    def _on_delete_playlist_requested(self, playlist_id):
        store, _ = self.library.stores["local"]
        store.delete_playlist(playlist_id)
        if self._selected_playlist_id == playlist_id:
            self._selected_playlist_id = None
        if self._last_playlist_id == playlist_id:
            self._last_playlist_id = None
        self._refresh_library_view()

    def _on_add_to_playlist_requested(self, track: Track, playlist_id):
        self._add_tracks_to_playlist([track], playlist_id)

    def _on_tracks_dropped_on_playlist(self, tracks: list, playlist_id):
        """Rows dragged from the track list (search results / multi-selection included)
        onto a playlist in the sidebar."""
        self._add_tracks_to_playlist(tracks, playlist_id)

    def _add_tracks_to_playlist(self, tracks: list, playlist_id) -> int:
        """Append `tracks` to a playlist (skipping ones already in it) and report in the
        status bar. Playlists live in the local store, so USB tracks are skipped. Returns
        how many tracks were added."""
        store, _ = self.library.stores["local"]
        playlist = next((p for p in store.list_playlists() if p.id == playlist_id), None)
        if playlist is None or not tracks or self._is_player_playlist(playlist_id):
            return 0
        local = []
        for t in tracks:
            r = self._resolve_track(t)
            if r is None or r.store_key == "local":
                local.append(t)
        have = set(playlist.track_ids)
        fresh: list = []
        for t in local:
            if t.id not in have and all(t.id != f.id for f in fresh):
                fresh.append(t)
        if fresh:
            store.set_playlist_tracks(playlist_id, [*playlist.track_ids, *(t.id for t in fresh)])
        self._last_playlist_id = playlist_id
        if len(tracks) == 1:
            t = tracks[0]
            if not local:
                msg = tr('"{title}" is on a USB drive - playlists only hold tracks from this computer', title=t.title)
            elif fresh:
                msg = tr('Added "{title}" to "{name}"', title=t.title, name=playlist.name)
            else:
                msg = tr('"{title}" is already in "{name}"', title=t.title, name=playlist.name)
        else:
            msg = tr('Added {a} of {b} tracks to "{name}"', a=len(fresh), b=len(tracks), name=playlist.name)
            if len(fresh) < len(tracks):
                msg += tr(" (the rest were already there or are on a USB drive)")
        if fresh:
            self._refresh_library_view_keep_scroll()
        self.notify(msg, "done" if fresh else "warn")
        return len(fresh)

    def _target_playlist_id(self):
        """Where the controller's ADD_TO_PLAYLIST goes: the playlist selected in the
        sidebar, else the most recently used / created one, else a new "Prepare" list."""
        store, _ = self.library.stores["local"]
        playlists = store.list_playlists()
        ids = {p.id for p in playlists}
        if self._selected_playlist_id in ids:
            return self._selected_playlist_id
        if self._last_playlist_id in ids:
            return self._last_playlist_id
        if playlists:
            return max(playlists, key=lambda p: (p.created_at, p.id)).id
        self._last_playlist_id = store.create_playlist(tr("Prepare"))
        return self._last_playlist_id

    def _add_deck_track_to_playlist(self, deck_id: str, playlist_id=None):
        """Controller ADD_TO_PLAYLIST (Traktor's "add to preparation list"): the track
        loaded on this deck goes into the target playlist. A deck dragged onto a playlist
        (deck_drag.py) passes that playlist."""
        deck = self.audio_engine.mixer.decks.get(deck_id)
        if deck is None:
            return
        resolved = getattr(deck, "_resolved_track", None)
        letter = theme.DECK_LETTERS[deck_id]
        if deck.track is None or resolved is None:
            self.notify(tr("Deck {letter} has no track loaded to add to a playlist", letter=letter), "warn")
            return
        if resolved.store_key != "local":
            self.notify(tr('"{title}" is on a USB drive - playlists only hold tracks from this computer',
                   title=resolved.track.title), "warn")
            return
        self._add_tracks_to_playlist([resolved.track],
                                     self._target_playlist_id() if playlist_id is None else playlist_id)

    def _on_load_to_deck(self, track: Track, deck_id: str):
        if deck_id in self._remote_decks:
            self.notify(tr("Deck {letter} is the partner's while it is connected", letter=theme.DECK_LETTERS[deck_id]),
                        "warn")
            return
        resolved = self._resolve_track(track)
        if resolved is None:
            # not in the visible list any more (search / playlist changed): look it up
            resolved = self.library.browse().find(track.id, track.rel_path)
        letter = theme.DECK_LETTERS[deck_id]
        if resolved is None:
            self.notify(tr('Could not find "{title}" in the library', title=track.title), "warn")
            return
        key = (resolved.store_key, track.id, track.rel_path)
        pending = self._loading.get(deck_id)
        if pending is not None and pending[0] == key:
            # the first request is still decoding / analysing: a second press must not start
            # a second (equally slow) job for the same file
            self.notify(tr('Still loading "{title}" to deck {letter}...', title=track.title, letter=letter), "info")
            return
        self._load_seq += 1
        self._loading[deck_id] = (key, self._load_seq)
        # instant feedback: the first load of a new track decodes + analyses it (seconds)
        self.notify(tr('Loading "{title}" to deck {letter}...', title=track.title, letter=letter), "info", 0)
        threading.Thread(target=self._load_track_worker, args=(resolved, deck_id, self._load_seq),
                         daemon=True).start()

    def _load_track_worker(self, resolved: ResolvedTrack, deck_id: str, token: int | None = None):
        """Runs off the UI/audio thread so decoding/analysis never blocks playback
        already happening on another deck (F-20)."""
        store = resolved.store
        track = resolved.track
        try:
            from ..audio.analysis import BeatGrid
            from ..audio.decode import load_audio

            loaded = load_audio(resolved.abs_path, target_samplerate=self.audio_engine.samplerate)

            grid_record = store.get_beatgrid(track.id)
            if needs_analysis(grid_record):   # never analysed, or by an older detector
                # Reuse the decode above instead of analyze_and_store() decoding the
                # same file a second time - first-ever loads of a new track otherwise
                # paid the full mp3/m4a ffmpeg-decode cost twice in a row.
                track = analyze_and_store(store, resolved.store_root, track, loaded=loaded)
                grid_record = store.get_beatgrid(track.id)

            beat_grid = BeatGrid(bpm=grid_record.bpm, first_beat_sec=grid_record.first_beat_sec,
                                  beat_period_sec=60.0 / grid_record.bpm if grid_record.bpm else 0.5)
            analysed_grid = beat_grid         # GRID RESET goes back to the grid as analysed
            if grid_record.analysed_bpm and grid_record.analysed_first_beat_sec is not None:
                analysed_grid = BeatGrid(bpm=grid_record.analysed_bpm,
                                         first_beat_sec=grid_record.analysed_first_beat_sec,
                                         beat_period_sec=60.0 / grid_record.analysed_bpm)

            cue_records = store.get_cue_points(track.id)
            hot_cues = {c.index: HotCue(index=c.index, position_sec=c.position_sec, color=c.color, name=c.name)
                        for c in cue_records}
            loop_records = store.get_loops(track.id)
            loop = LoopRegion(start_sec=loop_records[0].start_sec, end_sec=loop_records[0].end_sec) if loop_records else None

            waveform = store.get_waveform(track.id)
            try:   # display waveforms (overview + fine zoom data, one shared scale): rebuilt per load
                from ..audio.analysis import DETAIL_BUCKET, WAVEFORM_BUCKET, compute_display_waveform
                overview, fine = compute_display_waveform(loaded.samples, loaded.samplerate)
                detail = (fine, DETAIL_BUCKET / loaded.samplerate)
                waveform = (WAVEFORM_BUCKET, loaded.samplerate, overview.tobytes())
            except Exception:  # noqa: BLE001 - the lanes fall back to the stored peaks
                logger.exception("display waveform failed for %s", resolved.abs_path)
                detail = None

        except (AnalysisError, DecodeError, UnsupportedFormatError, FileNotFoundError) as exc:
            # Emit through the relay rather than calling _notify_load_error directly:
            # this method runs on the background worker thread, and QMessageBox (like any
            # QWidget) is not safe to construct off the GUI thread - doing so produced a
            # "QObject::setParent: Cannot set parent, new parent is in a different thread"
            # warning and a frozen, unresponsive dialog in practice.
            self._relay.track_load_error.emit(deck_id, str(exc), token or 0)
            return
        except Exception as exc:  # noqa: BLE001 - an unexpected failure must not leave the press silent
            logger.exception("loading %s failed", resolved.abs_path)
            self._relay.track_load_error.emit(deck_id, f"{type(exc).__name__}: {exc}", token or 0)
            return

        # Same reasoning as above: hand the widget-touching work to the GUI thread via
        # the relay instead of calling _apply_loaded_track directly from this thread.
        self._relay.track_loaded.emit(deck_id, (loaded, beat_grid, hot_cues, loop, track, resolved, waveform, detail,
                                                token or 0, analysed_grid))

    def _reanalyse_grid(self, deck_id: str):
        """Grid editor's RE-ANALYSE: run the analysis pipeline again for the loaded track in
        the background; the result replaces the grid (and the reset target) when it is done."""
        deck = self.audio_engine.mixer.decks[deck_id]
        resolved = getattr(deck, "_resolved_track", None)
        loaded = deck.track
        if loaded is None or resolved is None or deck_id in self._reanalysing:
            return
        self._reanalysing.add(deck_id)
        self.notify(tr("Re-analysing the beat grid..."), "info", 0)

        def work():
            grid = None
            try:
                from ..audio.analysis import BeatGrid

                analyze_and_store(resolved.store, resolved.store_root, resolved.track, loaded=loaded,
                                  keep_edited_grid=False)    # the user asked for a fresh grid
                rec = resolved.store.get_beatgrid(resolved.track.id)
                grid = BeatGrid(bpm=rec.bpm, first_beat_sec=rec.first_beat_sec, beat_period_sec=60.0 / rec.bpm)
            except Exception:  # noqa: BLE001 - reported on the GUI thread
                logger.exception("re-analysis failed")
            self._relay.grid_reanalysed.emit(deck_id, resolved, grid)
        threading.Thread(target=work, daemon=True).start()

    def _on_grid_reanalysed(self, deck_id: str, resolved, grid):
        self._reanalysing.discard(deck_id)
        deck = self.audio_engine.mixer.decks[deck_id]
        if grid is None:
            self.notify(tr("Could not re-analyse this track"), "error")
            return
        if getattr(deck, "_resolved_track", None) is not resolved:
            self.notify("", "info")                  # another track was loaded meanwhile
            return
        deck.apply_analysed_grid(grid)
        self.notify(tr("Beat grid re-analysed: {bpm} BPM", bpm=f"{grid.bpm:.2f}"), "done")

    def _on_track_loaded(self, deck_id: str, payload: tuple):
        loaded, beat_grid, hot_cues, loop, track, resolved, waveform, detail, token, analysed_grid = payload
        pending = self._loading.get(deck_id)
        if token:
            if pending is None or pending[1] != token:
                return          # superseded by a newer load request for this deck
            del self._loading[deck_id]
        self._apply_loaded_track(deck_id, loaded, beat_grid, hot_cues, loop, track, resolved, waveform, detail,
                                 analysed_grid)
        self.notify(tr('Loaded "{title}" to deck {letter}', title=track.title, letter=theme.DECK_LETTERS[deck_id]), "done")

    def _apply_loaded_track(self, deck_id, loaded, beat_grid, hot_cues, loop, track, resolved, waveform, detail=None,
                            analysed_grid=None):
        deck = self.audio_engine.mixer.decks[deck_id]
        was_synced = getattr(deck, "synced", False)
        try:
            self._persist_controller_edits(force=True)      # the outgoing track's grid edit may still be settling
        except Exception:  # noqa: BLE001
            logger.exception("could not save edits before loading")
        deck.load(loaded, beat_grid=beat_grid, hot_cues=hot_cues, loop=loop,
                  track_title=f"{track.artist} - {track.title}".strip(" -"), analysed_grid=analysed_grid)
        deck._resolved_track = resolved  # tag for persistence on cue/loop edits and history
        if was_synced:
            # SYNC was on: the new track follows the sync master straight away
            deck.synced = False
            self.audio_engine.mixer.sync_deck(deck_id)
        self._cue_signature[deck_id] = self._cues_signature(deck)   # as loaded = already saved
        resolved.store.record_play(track.id)
        # the HISTORY row (and the open HISTORY list) pick the play up at once; the rest of the
        # list is unchanged, so a live load does not rebuild it (hundreds of ms at 20k tracks)
        if self.library_widget.is_history_view():
            self._refresh_library_view_keep_scroll()
        else:
            self._refresh_library_sidebar()
            self.library_widget.update_track_fields(track.id, track.rel_path)   # BPM / key just analysed
        source_label = "USB" if resolved.store_key != "local" else "PC"
        self.library_widget.show_selected_track(track, source_label, str(resolved.abs_path))
        dw = self.deck_widgets[deck_id]
        shown_here = deck_id not in self._remote_decks        # (a partner connected while this was loading)
        if shown_here:
            dw.set_track_info(track.title or Path(track.rel_path).stem, track.artist, track.musical_key,
                              art_color_for(track), art_path=str(resolved.abs_path))
        if loop is not None and beat_grid is not None and beat_grid.beat_period_sec:
            dw.set_loop_info(round((loop.end_sec - loop.start_sec) / beat_grid.beat_period_sec, 2), False)
        self._loaded_tracks[deck_id] = (track.id, track.rel_path)
        self._loaded_info[deck_id] = DeckInfo(
            deck_id, theme.DECK_LETTERS[deck_id], True, False,
            track.title or Path(track.rel_path).stem, track.artist, 0.0, track.musical_key,
            (resolved.store_key, track.id), str(resolved.abs_path))

        wave_views = [dw.overview_waveform, dw.zoom_waveform, self.zoom_waveforms[deck_id]]
        if waveform:
            import numpy as np
            bucket_size, samplerate, peaks_bytes = waveform
            peaks = np.frombuffer(peaks_bytes, dtype=np.uint8).reshape(-1, 4)
            bucket_seconds = bucket_size / samplerate
            duration = track.duration_sec or loaded.duration_sec
            self._deck_wave[deck_id] = (peaks, bucket_seconds, duration, detail)
            for view in wave_views if shown_here else ():
                view.set_waveform(peaks, bucket_seconds, duration)
                if detail is not None and view.zoomed:
                    view.set_waveform_detail(*detail)
        else:
            self._deck_wave.pop(deck_id, None)
            for view in wave_views if shown_here else ():
                view.clear()

    def _notify_load_error(self, deck_id: str, message: str, token: int = 0):
        pending = self._loading.get(deck_id)
        if token and pending is not None and pending[1] == token:
            del self._loading[deck_id]
        elif token:
            return              # a stale request failed; the newer one decides
        self.notify("", "info")
        self._warn(tr("Load error"),
                            tr("Could not load a file into deck {letter}:\n{msg}", letter=theme.DECK_LETTERS[deck_id], msg=message))

    def _persist_deck_cues_and_loop(self, deck_id: str):
        deck = self.audio_engine.mixer.decks[deck_id]
        resolved: ResolvedTrack | None = getattr(deck, "_resolved_track", None)
        if resolved is None:
            return
        try:
            self._write_deck_state(deck, resolved)
        except Exception:  # noqa: BLE001 - a store closed meanwhile (USB drive pulled): keep playing
            logger.warning("could not save cues / loop of deck %s (library store unavailable)", deck_id, exc_info=True)

    def _write_deck_state(self, deck, resolved: ResolvedTrack):
        cues = [CuePointRecord(index=i, position_sec=c.position_sec, color=c.color, name=c.name)
                for i, c in dict(deck.hot_cues).items()]
        resolved.store.set_cue_points(resolved.track.id, cues)
        if deck.beat_grid:
            # grid edits (GRID mode) are kept as this track's grid
            from ..library.analysis_pipeline import ANALYSIS_VERSION

            edited = deck.grid_edited()      # keep the analysed grid next to the edited one (GRID RESET)
            analysed = deck.analysed_grid
            resolved.store.set_beatgrid(resolved.track.id, BeatGridRecord(
                bpm=deck.beat_grid.bpm, first_beat_sec=deck.beat_grid.first_beat_sec,
                analysis_version=ANALYSIS_VERSION,
                analysed_bpm=analysed.bpm if edited else None,
                analysed_first_beat_sec=analysed.first_beat_sec if edited else None))
            if abs((resolved.track.bpm or 0.0) - deck.beat_grid.bpm) > 0.004:
                resolved.track.bpm = round(deck.beat_grid.bpm, 2)       # the library list shows the corrected BPM
                resolved.store.update_track_fields(resolved.track.id, bpm=resolved.track.bpm)
                self.library_widget.update_track_fields(resolved.track.id, resolved.track.rel_path)
        if deck.loop:
            resolved.store.set_loops(resolved.track.id, [LoopRecord(start_sec=deck.loop.start_sec, end_sec=deck.loop.end_sec)])

    # ---- periodic UI refresh -----------------------------------------------------
    def _display_position(self, deck_id: str, snap, scratching: bool = False) -> float:
        """Playhead for drawing. The engine only advances position once per audio block
        (5-12 ms), so frames drawn between blocks would repeat a position and the
        scroll would stutter; extrapolate from the last change at the playing speed."""
        now = time.monotonic()
        last = self._pos_clock.get(deck_id)
        if last is None or snap.position_sec != last[0] or not snap.playing or scratching:
            # scratching: the position follows the hand (or stands still while the platter
            # is held) - extrapolating at 1x would run ahead and then snap back
            self._pos_clock[deck_id] = (snap.position_sec, now)
            return snap.position_sec
        pos, t = last
        elapsed = now - t
        if elapsed > 0.1:
            return pos   # stalled (underrun, track end): do not run ahead
        speed = 1.0 + snap.tempo_percent * snap.pitch_range
        return min(snap.duration_sec, pos + elapsed * speed)

    def _refresh_motion(self):
        """~60 fps: playheads, waveforms, jog platters, level meters."""
        if self._library_view:      # decks are hidden: nothing moves on screen (the deck strip ticks at 10 Hz)
            return
        if self.stack.currentWidget() is not self.main_page:
            return
        visible = DECK_IDS if self._four() else ["1", "2"]
        rows = self.settings.ui_layout == "rows"
        # 4 decks: the platters turn at 30 fps, alternating decks (a 3 deg/frame spin is
        # smooth either way and it halves the jog repaints); a platter being scratched,
        # or any 2-deck layout, keeps the full 60 fps
        stagger = len(visible) > 2
        for n, deck_id in enumerate(visible):
            dw = self.deck_widgets[deck_id]
            if deck_id in self._remote_decks:
                self._refresh_remote_deck_motion(deck_id, dw, n, stagger, rows)
                continue
            deck = self.audio_engine.mixer.decks[deck_id]
            snap = self.audio_engine.mixer.snapshot(deck_id)
            pos = self._display_position(deck_id, snap, deck.scratching)
            if not stagger or deck.scratching or (self._motion_frame + n) % 2 == 0:
                dw.refresh_motion(snap, pos)

            if deck.beat_grid and snap.duration_sec:
                key = (id(deck.beat_grid), deck.beat_grid.first_beat_sec, deck.beat_grid.beat_period_sec,
                       snap.duration_sec)
                cached = self._beat_cache.get(deck_id)
                if cached is None or cached[0] != key:
                    times, bar_offset = deck.beat_grid.display_beats(snap.duration_sec)
                    cached = (key, times.tolist(), bar_offset)
                    self._beat_cache[deck_id] = cached
                beat_times, bar_offset = cached[1], cached[2]
            else:
                beat_times, bar_offset = [], 0
            cue_markers = [(c.position_sec, c.color, i) for i, c in list(deck.hot_cues.items())]
            loop_region = (deck.loop.start_sec, deck.loop.end_sec) if deck.loop and deck.loop_active else None
            dw.overview_waveform.set_playback_state(pos, beat_times, cue_markers, loop_region, bar_offset)
            zoom = dw.zoom_waveform if rows else self.zoom_waveforms[deck_id]
            zoom.grid_edit = deck.grid_edit      # also follows the controller's GRID button
            zoom.set_playback_state(pos, beat_times, cue_markers, loop_region, bar_offset)

            strip = self.mixer_widget.channel_strips.get(theme.DECK_LETTERS[deck_id])
            if strip is not None:
                strip.set_meter_db(deck.meter.rms_db)
        self.mixer_widget.set_master_meter_db(self.audio_engine.mixer.master_meter.rms_db)
        for rid, ch in self.audio_engine.mixer.remote_channels.items():
            strip = self.mixer_widget.channel_strips.get(rid)
            if strip is not None:
                strip.set_meter_db(ch.deck.meter.rms_db)

        self._motion_frame += 1
        if self._motion_frame % 15 == 0 and self._partner_decks_on:
            self._sync_remote_channels()
        if self._motion_frame % 2 == 0:
            self._sync_mixer_from_engine(visible)

    def _sync_mixer_from_engine(self, visible: list[str]):
        """Controller moves -> on-screen mixer moves (~30 Hz)."""
        mixer = self.audio_engine.mixer
        letters = {d: theme.DECK_LETTERS[d] for d in visible}
        slot_of = lambda d: "slot1" if d in DECK_PAIRS["slot1"] or d.startswith("P") else "slot2"  # noqa: E731
        xfader_pair = mixer.channels["1"].pair_id if "1" in mixer.channels else None
        self.mixer_widget.sync_from_engine(mixer, letters, lambda d: self._cue_bus_id(slot_of(d)), xfader_pair)
        for slot_key, bus_widget in self.headphone_buses.items():
            if bus_widget.isVisible():
                bus_widget.sync_from_bus(mixer.cue_buses.get(self._cue_bus_id(slot_key)))

    @staticmethod
    def _cues_signature(deck) -> tuple:
        cues = tuple(sorted((i, round(c.position_sec, 4), c.color, c.name) for i, c in dict(deck.hot_cues).items()))
        loop = (round(deck.loop.start_sec, 4), round(deck.loop.end_sec, 4)) if deck.loop else None
        grid = (round(deck.beat_grid.bpm, 3), round(deck.beat_grid.first_beat_sec, 4)) if deck.beat_grid else None
        return cues, loop, grid

    GRID_SAVE_SETTLE_SEC = 0.5     # a grid edit is saved once it has stood still this long

    def _persist_controller_edits(self, force: bool = False):
        """Hot cues / loops set or deleted from a controller change the deck directly (on
        the driver thread) and were never written to the library - only on-screen edits
        were. Persist any change since the last save, whatever made it. Grid edits (jog /
        waveform drag / grid bar) come in bursts, so they wait until the grid stops moving
        (`force`: save now - before another track replaces the deck's, and on close)."""
        now = time.monotonic()
        for deck_id, deck in self.audio_engine.mixer.decks.items():
            if getattr(deck, "_resolved_track", None) is None:
                continue
            sig = self._cues_signature(deck)
            saved = self._cue_signature.get(deck_id)
            if saved != sig:
                if not force and saved is not None and saved[:2] == sig[:2]:     # grid-only change: debounce
                    seen = self._grid_seen.get(deck_id)
                    if seen is None or seen[0] != sig[2]:
                        self._grid_seen[deck_id] = (sig[2], now)
                        continue
                    if now - seen[1] < self.GRID_SAVE_SETTLE_SEC:
                        continue
                self._grid_seen.pop(deck_id, None)
                self._cue_signature[deck_id] = sig
                try:
                    self._persist_deck_cues_and_loop(deck_id)
                except Exception:  # noqa: BLE001 - never break the UI tick over a DB write
                    logger.exception("could not save cues for deck %s", deck_id)

    def _refresh_deck_ui(self):
        """~10 Hz: text, toggles, pads, controller lines, library markers."""
        self._persist_controller_edits()
        self._publish_partner_state()
        if self.stack.currentWidget() is not self.main_page:
            self._refresh_recording_status()
            return
        visible = DECK_IDS if self._four() else ["1", "2"]
        loaded_map = {}
        for deck_id in visible:
            if deck_id in self._remote_decks:
                self._refresh_remote_deck_ui(deck_id)
                continue
            dw = self.deck_widgets[deck_id]
            deck = self.audio_engine.mixer.decks[deck_id]
            snap = self.audio_engine.mixer.snapshot(deck_id)
            dw.refresh(snap, motion=False)
            warning = 0 < snap.remaining_sec < 30 and snap.playing
            slot_key = theme.DECK_SLOT_KEY[deck_id]
            owner = (theme.short_controller_name(self.controller_manager.label_for_slot(slot_key))
                     if self.controller_manager.slot_connected(slot_key) else tr("No controller"))
            status = tr("TRACK ENDING") if warning else (tr("PLAYING") if snap.playing else tr("CUED"))
            dw.set_controller_line(f"{owner} · {status}", warning)
            self._lane_bpm[deck_id].setText(f"{snap.effective_bpm:.2f}" if snap.effective_bpm else "--")
            if deck_id in self._loaded_tracks and snap.loaded:
                loaded_map[self._loaded_tracks[deck_id]] = (theme.DECK_LETTERS[deck_id],
                                                            self._accent_for_deck(deck_id))
            strip = self.mixer_widget.channel_strips.get(theme.DECK_LETTERS[deck_id])
            if strip is not None:
                auto_db = 20 * math.log10(max(1e-6, deck.auto_gain))
                if abs(auto_db - self._shown_auto_db.get(deck_id, 99.0)) > 0.05:
                    self._shown_auto_db[deck_id] = auto_db
                    strip.set_gain_readout(auto_db)
        self.library_widget.set_loaded_tracks(loaded_map)
        if self._library_view:
            self._refresh_deck_strip()
        self._refresh_recording_status()

    # ---- settings -----------------------------------------------------
    def _open_settings_dialog(self):
        """Settings is a full page (v4); Done applies, saves and returns."""
        if self.settings_page is None:
            self.settings_page = SettingsPage(self.settings, self.controller_manager)
            self.settings_page.done.connect(self._on_settings_done)
            self.settings_page.calibrate_requested.connect(self._open_controller_setup_dialog)
            self.settings_page.deck_count_changed.connect(self._set_deck_count)
            self.settings_page.layout_changed.connect(self._set_ui_layout)
            self.settings_page.theme_chosen.connect(self._set_ui_theme)
            self.settings_page.check_updates_changed.connect(self._on_check_updates_changed)
            self.settings_page.deck_out_changed.connect(self._on_deck_out_changed)
            self.settings_page.check_updates_now_requested.connect(self.check_for_updates_now)
            self.settings_page.language_chosen.connect(self._set_ui_language)
            self.settings_page.source_rescan_requested.connect(self._on_source_rescan)
            self.settings_page.source_remove_requested.connect(self._on_source_remove)
            self.settings_page.job_cancel_requested.connect(self._on_job_cancel)
            self.settings_page.library_provider = self._library_snapshot
            self.settings_page.set_job_state(self._job_state)
            self.settings_page.scan_folder_requested.connect(self._prompt_scan_folder)
            self.settings_page.itunes_import_requested.connect(self._prompt_itunes_import)
            self.stack.addWidget(self.settings_page)
        else:
            self.settings_page.load(self.settings)
            self.settings_page.set_job_state(self._job_state)
        self.stack.setCurrentWidget(self.settings_page)

    def _on_settings_done(self):
        self.settings = self.settings_page.apply_to_settings()
        self.settings.save()
        self._show_main()
        self._update_controller_indicators()
        self._apply_output_settings()

    def _auto_buffer_sizes(self) -> dict[str, int]:
        """Auto mode: the starting block size per controller (the size learned for its
        device last time, else chosen from its host API / reported latency)."""
        from ..audio import auto_buffer
        from ..audio.engine import resolve_device
        rate = self.audio_engine.samplerate
        sizes = {}
        for c in self.settings.controllers:
            name = c.audio_device_name or None
            key = auto_buffer.device_key(name, c.audio_hostapi_name)
            learned = self.settings.auto_buffer_frames.get(key)
            sizes[c.controller_id] = (auto_buffer.snap_up(learned) if learned else
                                      auto_buffer.device_start_size(resolve_device(name, c.audio_hostapi_name), rate))
        return sizes

    def _auto_buffer_tick(self):
        """1 s timer (GUI thread): feed new dropouts to the Auto policy and, if it says
        so, reopen the streams one step larger. Never runs from the audio callback."""
        policy = getattr(self, "_auto_policy", None)
        if policy is None or not self.settings.buffer_auto:
            return
        count = self.audio_engine.dropout_count
        policy.record(count - self._auto_dropouts_seen)
        self._auto_dropouts_seen = count
        previous = policy.current
        new_size = policy.decide()
        if new_size is None:
            return
        from ..audio import auto_buffer
        if not self._apply_output_settings(auto_step=True):
            # the streams were closed for the reopen and the bigger size would not open:
            # go back to the size that worked, and do not remember the failed one
            policy.reset(previous)
            self._apply_output_settings(auto_step=True)
            self.notify(tr("Audio buffer auto-adjust failed: {exc}", exc=new_size), "error")
            return
        for c in self.settings.controllers:
            key = auto_buffer.device_key(c.audio_device_name or None, c.audio_hostapi_name)
            self.settings.auto_buffer_frames[key] = max(new_size, self.settings.auto_buffer_frames.get(key, 0))
        try:
            self.settings.save()
        except OSError:
            logger.exception("could not save the auto-adjusted buffer size")

    def _apply_output_settings(self, auto_step: bool = False) -> bool:
        """(Re)open the output streams; False when the main output could not be opened."""
        from ..audio import auto_buffer
        auto = self.settings.buffer_auto
        if auto:
            if auto_step:
                # one shared size for all streams, as chosen by the policy
                auto_sizes = {c.controller_id: self._auto_policy.current for c in self.settings.controllers}
            else:
                auto_sizes = self._auto_buffer_sizes()
                start = max(auto_sizes.values(), default=auto_buffer.DEFAULT_START)
                auto_sizes = {cid: start for cid in auto_sizes}
                self._auto_policy = auto_buffer.AutoBufferPolicy(start)
                self._auto_dropouts_seen = self.audio_engine.dropout_count
            if getattr(self, "_auto_timer", None) is None:
                self._auto_timer = QTimer(self)
                self._auto_timer.setInterval(1000)
                self._auto_timer.timeout.connect(self._auto_buffer_tick)
                self._auto_timer.start()
        configs = []
        default_used = False
        for controller in self.settings.controllers:
            frames = auto_sizes[controller.controller_id] if auto else controller.buffer_frames
            device = controller.audio_device_name
            if not device:
                if not controller.is_master_output:
                    continue
                # no output device chosen for the master: play through the system default
                # output instead of leaving the app silent (playback also stalls without
                # an output stream, since the audio callback drives it)
                device, default_used = None, True
            configs.append(OutputDeviceConfig(
                controller_id=controller.controller_id,
                device_name_or_index=device,
                hostapi_name=controller.audio_hostapi_name,
                is_master_output=controller.is_master_output,
                buffer_frames=frames,
                monitor_device_name_or_index=controller.monitor_device_name or None,
                monitor_hostapi_name=controller.monitor_hostapi_name,
                monitor_channels={"1/2": (0, 1), "3/4": (2, 3)}.get(controller.monitor_channels),
            ))
            if controller.is_master_output:
                ms = frames / self.audio_engine.samplerate * 1000
                self.settings.active_buffer_frames = frames
                owner = next((lbl for cid, _k, lbl in self.controller_manager.connected_controllers()
                              if cid == controller.controller_id), controller.controller_id.split(":", 1)[-1])
                self._master_info = (theme.short_controller_name(owner), auto, frames, ms)
                self._show_master_info()
        if configs:
            try:
                self.audio_engine.configure_outputs(configs)
            except Exception as exc:  # noqa: BLE001 - F-14 error handling: notify, don't crash
                if auto_step:    # automatic adjustment: no dialog, just say so
                    self.notify(tr("Audio buffer auto-adjust failed: {exc}", exc=exc), "error")
                    return False
                self._warn(tr("Audio output"), tr("Could not open the output device:\n{exc}", exc=exc))
                return False
            self._apply_deck_outputs(only_if_changed=True)    # (a new master buffer needs a new cushion)
            if auto:
                self._auto_dropouts_seen = self.audio_engine.dropout_count
                self._auto_policy.reset()
            if auto_step:
                size = self._auto_policy.current
                self.notify(tr("Audio buffer auto-adjusted to {size} ({ms} ms)", size=size,
                       ms=f"{size / self.audio_engine.samplerate * 1000:.1f}"), "done")
                return True
            if self.audio_engine.monitor_errors:
                # Kept separate from the main-output error above: a broken monitor/cue
                # device must not read as "nothing works" when the master output (just
                # confirmed above) is actually fine.
                details = "\n".join(f"- {cid}: {msg}" for cid, msg in self.audio_engine.monitor_errors.items())
                self._warn(tr("Monitor/cue output"),
                    tr("Master output is working, but the monitor/cue device could not be opened:\n{details}",
                       details=details) + "\n\n"
                    + tr("Playback continues normally through the main output; pick a different "
                         "monitor device in Preferences (some host APIs, e.g. WDM-KS, don't support "
                         "this kind of stream - try the same device under WASAPI or MME/DirectSound instead).")
                )
            if default_used:
                self.notify(tr("No output device selected for the master controller - playing through the "
                       "system default output. Pick the device in Preferences."), "warn")
            notes = getattr(self.audio_engine, "monitor_notes", {})
            if notes:
                # the saved host API failed but the same device opened through another one:
                # nothing to fix, just say which one is in use
                self.notify(tr("Monitor/cue output: {notes}", notes="; ".join(notes.values())), "warn")
        return True

    def closeEvent(self, event):  # noqa: N802 - Qt override
        self._external_watch.stop()
        self._job_cancel.set()
        self._player_changes_stop.set()
        if self._player_changes_thread is not None:
            self._player_changes_thread.join(timeout=2)   # it hears the stop within one busy-wait slice
        try:
            self._persist_controller_edits(force=True)     # a grid edit still settling is not lost
        except Exception:  # noqa: BLE001 - closing must go on
            logger.exception("could not save edits on close")
        self.controller_manager.stop()
        self.usb_watcher.stop()
        self._partner_stop()
        if self.audio_engine.recorder.is_recording:
            self._stop_recording(announce=False)          # the video of a running recording is finished, not abandoned
        for video in self._finishing_videos:
            if video.worker is not None:
                video.worker.join(timeout=180)
        self.audio_engine.close()
        self.library.close_all()
        super().closeEvent(event)
