"""The note shown when a recording has been saved: where the files are, and a button that opens the
folder with the file selected. Not modal (show(), never exec()): it must not stop a DJ mid-set."""
from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .i18n import tr

logger = logging.getLogger(__name__)


def reveal_command(path: Path, platform: str | None = None) -> list[str] | None:
    """The command that shows `path` selected in the file manager; None where there is no such command."""
    platform = platform or sys.platform
    path = Path(path).absolute()
    if platform == "win32":
        # "/select," and the path as two arguments: list2cmdline gives  explorer /select, "D:\my recs\x.mp4"
        return ["explorer", "/select,", str(path)]
    if platform == "darwin":
        return ["open", "-R", str(path)]
    return None


def reveal_in_file_manager(path: Path, platform: str | None = None) -> None:
    path = Path(path).absolute()
    try:
        if path.exists():
            cmd = reveal_command(path, platform)
            if cmd is not None:
                subprocess.Popen(cmd)
                return
            folder = path.parent
        else:                                   # deleted or moved since: open the folder it was in
            folder = path.parent
            if not folder.is_dir():
                logger.warning("cannot show %s: neither the file nor its folder exists", path)
                return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
    except OSError:
        logger.exception("could not open the folder of %s", path)


class RecordingSavedDialog(QDialog):
    closed = Signal(object)                 # this dialog, once it has been closed

    def closeEvent(self, event):  # noqa: N802 - Qt override
        super().closeEvent(event)
        self.closed.emit(self)

    def __init__(self, wav_path: Path | str | None, mp4_path: Path | str | None = None, error: str | None = None,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.wav_path = Path(wav_path) if wav_path else None
        self.mp4_path = Path(mp4_path) if mp4_path else None
        self.error = error
        self.setWindowTitle(tr("Recording saved"))
        self.setModal(False)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 16)
        layout.setSpacing(10)
        lines = [tr("Recording saved")]
        if self.wav_path is not None:
            lines.append(tr("Audio: {path}", path=self.wav_path))
        if self.mp4_path is not None:
            lines.append(tr("Video: {path}", path=self.mp4_path))
        if error:
            lines.append(tr("The video could not be made (the audio recording is fine):\n{exc}", exc=error))
        self.message = QLabel("\n".join(lines))
        self.message.setWordWrap(True)
        self.message.setMinimumWidth(420)
        layout.addWidget(self.message)
        row = QHBoxLayout()
        row.addStretch(1)
        self.open_button = QPushButton(tr("Show in Finder") if sys.platform == "darwin"
                                       else tr("Show in Explorer"))
        self.open_button.clicked.connect(self.reveal)
        close = QPushButton(tr("Close"))
        close.clicked.connect(self.close)
        self.close_button = close
        self.open_button.setAutoDefault(False)        # Enter must not open Explorer by accident
        self.open_button.setDefault(False)
        close.setAutoDefault(True)
        close.setDefault(True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)   # never take the focus mid-set
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        row.addWidget(self.open_button)
        row.addWidget(close)
        layout.addLayout(row)

    @property
    def target(self) -> Path | None:
        """The file the button selects: the video when there is one, else the audio."""
        return self.mp4_path or self.wav_path

    def reveal(self):
        if self.target is not None:
            reveal_in_file_manager(self.target)
