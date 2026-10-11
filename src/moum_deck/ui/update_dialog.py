"""Update announcement and installer download (updater.py does the work; this is the face).

`UpdateChecker` runs the GitHub check on a worker thread and reports on the GUI thread, so
start-up is never slowed and the app works offline (a failure is simply a result).
`UpdateDialog` is a non-modal window: the release notes with "Update now / Later / Skip this
version / View on GitHub", then a download with progress + Cancel (worker thread, the GUI and the
audio are untouched), then "Close moum deck and install".
"""
from __future__ import annotations

import logging
import queue
import sys
import threading
import webbrowser
from typing import Callable

from PySide6.QtCore import QObject, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QPainter, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QDialog, QMessageBox, QStackedWidget, QTextBrowser, QVBoxLayout, QWidget,
)

from .. import updater
from . import theme
from .i18n import tr
from .widgets import Pill, Tile, TwoLineHeading, hbox, label, small_label, _qc

logger = logging.getLogger(__name__)


# ---- background check ------------------------------------------------------------------------
class UpdateChecker(QObject):
    """`start()` runs `updater.check_for_update` off the GUI thread; `finished(result)` is
    delivered on the GUI thread. `check` is replaceable (tests)."""
    finished = Signal(object)

    def __init__(self, parent=None, check: Callable | None = None):
        super().__init__(parent)
        self._check = check or self._default_check
        self.running = False
        self.last_thread_id: int | None = None

    @staticmethod
    def _default_check(repo: str, version: str):
        from ..library.paths import update_check_cache_path
        return updater.check_for_update(repo, version, cache_path=update_check_cache_path())

    def start(self, repo: str, current_version: str) -> bool:
        if self.running:
            return False
        self.running = True
        threading.Thread(target=self._work, args=(repo, current_version), daemon=True,
                         name="moum-update-check").start()
        return True

    def _work(self, repo: str, version: str):
        self.last_thread_id = threading.get_ident()
        try:
            result = self._check(repo, version)
        except Exception as exc:  # noqa: BLE001 - never let a worker die silently
            logger.info("update check crashed: %s", exc)
            result = updater.CheckResult("error", message=type(exc).__name__)
        try:
            self.running = False
            self.finished.emit(result)
        except RuntimeError:   # the window is already gone (app quitting)
            pass


class _Bar(QWidget):
    """Flat progress bar in the app's look (groove + ink fill); total 0 = indeterminate."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.done, self.total = 0, 0
        self.setFixedHeight(10)

    def set_progress(self, done: int, total: int):
        self.done, self.total = done, total
        self.update()

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        p.setPen(Qt.NoPen)
        p.setBrush(_qc(theme.WELL))
        p.drawRoundedRect(r, 5, 5)
        p.setBrush(_qc(theme.INK))
        if self.total > 0:
            p.drawRoundedRect(QRectF(0, 0, max(10.0, r.width() * min(1.0, self.done / self.total)), r.height()), 5, 5)
        else:
            p.drawRoundedRect(QRectF(0, 0, r.width() * 0.25, r.height()), 5, 5)
        p.end()


def _named(version: str) -> str:
    return f"moum deck {version}"


def _mb(n: int) -> str:
    return f"{n / 1_048_576:.1f} MB"


def _wrapped(text: str, px: int = 15, color: str | None = None, weight: int = 500):
    lbl = label(text, px, weight, color or theme.MUTE)
    lbl.setWordWrap(True)
    return lbl


_PICK = object()      # asset=_PICK: choose the installer for this OS; asset=None: there is none


# ---- the window ------------------------------------------------------------------------------
class UpdateDialog(QDialog):
    """Show with `show()` (non-modal). Hooks: `live_check()` -> a short reason text while a deck
    plays / a recording runs (else None); `on_install(path)` -> True once the installer started
    (the caller then quits the app); `on_skip(version)`; `downloader` replaces updater.download."""
    PAGE_ANNOUNCE, PAGE_DOWNLOAD, PAGE_READY, PAGE_ERROR = range(4)

    def __init__(self, release: updater.Release, current_version: str, parent=None, *,
                 asset: updater.Asset | None = _PICK, live_check: Callable[[], str | None] | None = None,
                 on_install: Callable[[object], bool] | None = None,
                 on_skip: Callable[[str], None] | None = None, downloader: Callable | None = None,
                 auto_install: bool = False):
        super().__init__(parent)
        # True (the app's dialog): once the download is verified, an installer that can update
        # silently (Windows + Inno Setup) is started at once - moum deck closes, updates and
        # starts again by itself. Otherwise / while live the "Ready to install" page waits.
        self.auto_install = auto_install
        self.silent = False
        self.release = release
        self.current_version = current_version
        self.asset = updater.pick_installer_asset(release) if asset is _PICK else asset
        self._live_check = live_check
        self._on_install = on_install
        self._on_skip = on_skip
        self._downloader = downloader or updater.download
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self.installer_path = None
        self.setObjectName("updateDialog")
        self.setWindowTitle(tr("Update available"))
        self.setStyleSheet(f"QDialog#updateDialog{{background:{theme.GROUND};}}")
        self.setMinimumSize(640, 560)
        self.resize(680, 600)
        self.setModal(False)

        # the worker never touches Qt: it queues events, a GUI-thread timer applies them
        # (no cross-thread signal can race a dialog that is being closed / destroyed)
        self._events: queue.SimpleQueue = queue.SimpleQueue()
        self._poll = QTimer(self)
        self._poll.setInterval(50)
        self._poll.timeout.connect(self._drain_events)

        self.pages = QStackedWidget()
        self.pages.addWidget(self._build_announce())
        self.pages.addWidget(self._build_download())
        self.pages.addWidget(self._build_ready())
        self.pages.addWidget(self._build_error())
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 24)
        root.addWidget(self.pages)

    # ---- pages ----
    def _heading(self, line1: str, line2: str = "") -> QWidget:
        return TwoLineHeading(line1, line2, 28, spacing_em=-0.02)

    def _build_announce(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)
        lay.addWidget(self._heading(tr("Update available"), _named(self.release.version)))
        self.summary = _wrapped(tr("moum deck {new} is available — you have {old}. Update now?",
                                   new=self.release.version, old=self.current_version), 15, theme.INK, 600)
        lay.addWidget(self.summary)
        notes_tile = Tile(theme.PAPER, 18)
        nl = QVBoxLayout(notes_tile)
        nl.setContentsMargins(18, 14, 10, 14)
        nl.setSpacing(6)
        nl.addWidget(small_label(tr("What's new")))
        self.notes = QTextBrowser()
        self.notes.setOpenLinks(False)
        self.notes.setFrameShape(QTextBrowser.NoFrame)
        self.notes.setStyleSheet(f"QTextBrowser{{background:transparent; color:{theme.INK};}}")
        self.notes.setFont(theme.font(14, 500))
        self.notes.anchorClicked.connect(self._open_link)
        self.notes.document().setDocumentMargin(2)
        body = updater.strip_hidden_notes(self.release.notes)
        self.notes.setMarkdown(body if body else tr("No release notes were provided."))
        self._color_links()
        nl.addWidget(self.notes, 1)
        lay.addWidget(notes_tile, 1)
        self.no_installer_note = _wrapped(
            tr("There is no installer for this computer attached to the release. "
               "\"Update now\" opens the release page so you can download it yourself."), 13)
        self.no_installer_note.setVisible(not self.can_auto_install())
        if self.asset is not None and not self.can_auto_install():
            self.no_installer_note.setText(
                tr("The installer for this computer has no published checksum, so moum deck will not install "
                   "it automatically. \"Update now\" opens the release page instead."))
        lay.addWidget(self.no_installer_note)
        self.view_button = Pill(tr("View on GitHub"), height=36, px=14, variant="secondary", pad=18)
        self.view_button.clicked.connect(self.open_release_page)
        self.skip_button = Pill(tr("Skip this version"), height=36, px=14, variant="secondary", pad=18)
        self.skip_button.clicked.connect(self.skip_version)
        self.later_button = Pill(tr("Later"), height=36, px=14, variant="secondary", pad=18)
        self.later_button.clicked.connect(self.close)
        self.update_button = Pill(tr("Update now"), height=36, px=14, variant="primary", pad=20)
        self.update_button.clicked.connect(self.start_update)
        lay.addLayout(hbox(self.view_button, None, self.skip_button, self.later_button, self.update_button,
                           spacing=10))
        return page

    def _build_download(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(16)
        lay.addWidget(self._heading(tr("Downloading"), _named(self.release.version)))
        lay.addWidget(_wrapped(tr("The installer is downloading in the background. You can keep using moum deck; "
                                  "the audio is not affected.")))
        self.bar = _Bar()
        lay.addWidget(self.bar)
        self.progress_label = label("", 13, 600, theme.MUTE)
        lay.addWidget(self.progress_label)
        lay.addStretch(1)
        self.cancel_button = Pill(tr("Cancel"), height=36, px=14, variant="secondary", pad=20)
        self.cancel_button.clicked.connect(self.cancel_download)
        lay.addLayout(hbox(None, self.cancel_button))
        return page

    def _build_ready(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(16)
        lay.addWidget(self._heading(tr("Ready to install"), _named(self.release.version)))
        self.ready_label = _wrapped(tr("The installer has been downloaded and checked. moum deck will close, then the "
                                       "installer starts. Start moum deck again when it has finished."))
        lay.addWidget(self.ready_label)
        lay.addStretch(1)
        self.ready_later_button = Pill(tr("Later"), height=36, px=14, variant="secondary", pad=20)
        self.ready_later_button.clicked.connect(self.close)
        self.install_button = Pill(tr("Close moum deck and install"), height=36, px=14, variant="primary", pad=20)
        self.install_button.clicked.connect(self.install_now)
        lay.addLayout(hbox(None, self.ready_later_button, self.install_button, spacing=10))
        return page

    def _build_error(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(16)
        lay.addWidget(self._heading(tr("Update failed"), _named(self.release.version)))
        self.error_label = _wrapped("")
        lay.addWidget(self.error_label)
        lay.addStretch(1)
        self.error_view_button = Pill(tr("View on GitHub"), height=36, px=14, variant="secondary", pad=18)
        self.error_view_button.clicked.connect(self.open_release_page)
        self.error_close_button = Pill(tr("Close"), height=36, px=14, variant="primary", pad=20)
        self.error_close_button.clicked.connect(self.close)
        lay.addLayout(hbox(self.error_view_button, None, self.error_close_button, spacing=10))
        return page

    def _color_links(self):
        """Markdown links come out in Qt's default dark blue, unreadable on the dark theme."""
        doc = self.notes.document()
        block = doc.begin()
        while block.isValid():
            it = block.begin()
            while not it.atEnd():
                frag = it.fragment()
                if frag.isValid() and frag.charFormat().isAnchor():
                    cur = QTextCursor(doc)
                    cur.setPosition(frag.position())
                    cur.setPosition(frag.position() + frag.length(), QTextCursor.KeepAnchor)
                    fmt = QTextCharFormat()
                    fmt.setForeground(QColor(theme.DDJ))
                    cur.mergeCharFormat(fmt)
                it += 1
            block = block.next()

    def can_auto_install(self) -> bool:
        """Only an installer whose sha256 GitHub publishes is downloaded and run."""
        return self.asset is not None and bool(updater.expected_sha256(self.asset))

    def busy(self) -> bool:
        """Downloading or holding a verified installer: this dialog must not be replaced."""
        return self.current_page() in (self.PAGE_DOWNLOAD, self.PAGE_READY)

    # ---- actions ----
    def current_page(self) -> int:
        return self.pages.currentIndex()

    def _open_link(self, url: QUrl):
        if url.scheme() in ("http", "https"):
            self._open_browser(url.toString())

    @staticmethod
    def _open_browser(url: str):
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001 - no browser: nothing to do
            logger.info("could not open the browser")

    def open_release_page(self):
        if self.release.html_url:
            self._open_browser(self.release.html_url)

    def skip_version(self):
        if self._on_skip:
            self._on_skip(self.release.version)
        self.close()

    def _confirm_live(self, reason: str) -> bool:
        """Asked before downloading / installing while a set is running."""
        box = QMessageBox.question(
            self, tr("Update available"),
            tr("{reason}\n\nInstalling the update closes moum deck and would cut the music. "
               "Continue anyway?", reason=reason))
        return box == QMessageBox.Yes

    def start_update(self):
        """"Update now": confirm when live, then download (or open the release page)."""
        if self.current_page() != self.PAGE_ANNOUNCE:
            return
        if not self.can_auto_install():
            self.open_release_page()
            return
        reason = self._live_check() if self._live_check else None
        if reason and not self._confirm_live(reason):
            return
        if self._thread is not None and self._thread.is_alive():
            return      # a cancelled download is still winding down
        self._cancel.clear()
        self.bar.set_progress(0, self.asset.size)
        self.progress_label.setText(tr("Starting download..."))
        self.pages.setCurrentIndex(self.PAGE_DOWNLOAD)
        self._thread = threading.Thread(target=self._download_work, daemon=True, name="moum-update-download")
        self._thread.start()
        self._poll.start()

    def _download_work(self):
        q = self._events
        try:
            path = self._downloader(self.asset, None, lambda d, t: q.put(("progress", d, t)), self._cancel.is_set)
        except updater.DownloadCancelled:
            q.put(("cancelled",))
        except updater.UpdateError as exc:
            logger.info("update download failed: %s", exc)
            q.put(("failed", str(exc)))
        except Exception as exc:  # noqa: BLE001
            logger.info("update download crashed: %s", exc)
            q.put(("failed", str(exc) or type(exc).__name__))
        else:
            q.put(("done", path))

    def _drain_events(self):
        last_progress = None
        while True:
            try:
                ev = self._events.get_nowait()
            except queue.Empty:
                break
            if ev[0] == "progress":
                last_progress = ev
                continue
            if last_progress:
                self._on_progress(last_progress[1], last_progress[2])
                last_progress = None
            self._poll.stop()
            {"done": self._on_downloaded, "failed": self._on_failed, "cancelled": self._on_cancelled}[ev[0]](*ev[1:])
        if last_progress:
            self._on_progress(last_progress[1], last_progress[2])

    def _on_progress(self, done: int, total: int):
        self.bar.set_progress(done, total)
        self.progress_label.setText(f"{_mb(done)} / {_mb(total)}" if total else _mb(done))

    def _on_downloaded(self, path):
        if self._cancel.is_set():      # cancelled / closed just as it finished: do not offer it
            updater._remove(path)
            self._on_cancelled()
            return
        self.installer_path = path
        self.silent = sys.platform.startswith("win") and updater.is_inno_setup(path)
        if self.silent:
            self.ready_label.setText(tr("The update has been downloaded and checked. moum deck will close, install "
                                        "it and start again by itself. This takes about a minute."))
            self.install_button.setText(tr("Restart and update"))
            self.install_button.updateGeometry()
        self.pages.setCurrentIndex(self.PAGE_READY)
        if self.auto_install and self.silent and not (self._live_check and self._live_check()):
            QTimer.singleShot(800, self._auto_install)

    def _auto_install(self):
        """The verified installer goes straight in (nothing playing / recording)."""
        if (self.current_page() == self.PAGE_READY and self.installer_path is not None
                and not (self._live_check and self._live_check())):
            self.install_now()

    def _on_failed(self, message: str):
        if self._cancel.is_set():
            self._on_cancelled()
            return
        self.error_label.setText(tr("The update could not be downloaded or did not pass the check ({reason}). "
                                    "Nothing was installed. Please try again later or download it from the "
                                    "release page.", reason=message))
        self.pages.setCurrentIndex(self.PAGE_ERROR)

    def _on_cancelled(self):
        self.cancel_button.setEnabled(True)
        self.update_button.setEnabled(True)
        self.pages.setCurrentIndex(self.PAGE_ANNOUNCE)

    def cancel_download(self):
        self._cancel.set()
        self.cancel_button.setEnabled(False)

    def install_now(self):
        """"Close moum deck and install" (the caller launches the installer and quits)."""
        if self.installer_path is None:
            return
        reason = self._live_check() if self._live_check else None
        if reason and not self._confirm_live(reason):
            return
        # the file sat in a temp folder since the download: check it again right before it runs
        ok = updater.verify_file(self.installer_path, self.asset.digest) if self.asset is not None else False
        ok = ok and (self._on_install(self.installer_path) if self._on_install else False)
        if not ok:
            self.error_label.setText(tr("The installer could not be started. Please run the downloaded installer "
                                        "yourself or download it from the release page."))
            self.pages.setCurrentIndex(self.PAGE_ERROR)

    def _stop_download(self):
        """Closing (X, Later, Esc) mid-download cancels it; the partial file is deleted by the worker.
        "Update now" stays disabled until the worker has really stopped."""
        if self.current_page() == self.PAGE_DOWNLOAD:
            self._cancel.set()
            self.pages.setCurrentIndex(self.PAGE_ANNOUNCE)
            self.cancel_button.setEnabled(True)
            if self._thread is not None and self._thread.is_alive():
                self.update_button.setEnabled(False)

    def reject(self):
        self._stop_download()
        super().reject()

    def closeEvent(self, event):  # noqa: N802
        self._stop_download()
        super().closeEvent(event)

    def reset(self):
        """Show the announcement again (the header badge reopens a dismissed dialog)."""
        if self.current_page() in (self.PAGE_ERROR,):
            self.pages.setCurrentIndex(self.PAGE_ANNOUNCE)
