"""main.setup_logging: the log goes to a file in the app data folder, and a missing folder never stops the start."""
import logging

from moum_deck import main as app_main
from moum_deck.library import paths


def _reset_root():
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
        h.close()


def test_log_file_is_written_in_app_data(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "app_data_dir", lambda: tmp_path)
    root = logging.getLogger()
    saved_handlers, saved_level = list(root.handlers), root.level
    _reset_root()
    try:
        handler = app_main.setup_logging()
        assert handler is not None
        logging.getLogger("moum_deck.test").info("hello log")
        handler.flush()
        text = (tmp_path / "logs" / app_main.LOG_FILE_NAME).read_text(encoding="utf-8")
        assert "hello log" in text
    finally:
        _reset_root()
        for h in saved_handlers:
            root.addHandler(h)
        root.setLevel(saved_level)


def test_file_handler_works_after_an_implicit_basic_config_and_twice(tmp_path, monkeypatch):
    from logging.handlers import RotatingFileHandler
    monkeypatch.setattr(paths, "app_data_dir", lambda: tmp_path)
    root = logging.getLogger()
    saved_handlers, saved_level = list(root.handlers), root.level
    _reset_root()
    try:
        logging.warning("early")                       # runs logging.basicConfig by itself: root has a handler now
        first = app_main.setup_logging()
        second = app_main.setup_logging()
        assert first is not None and first is second
        assert len([h for h in root.handlers if isinstance(h, RotatingFileHandler)]) == 1
        logging.getLogger("moum_deck.test").warning("after setup")
        first.flush()
        assert "after setup" in (tmp_path / "logs" / app_main.LOG_FILE_NAME).read_text(encoding="utf-8")
    finally:
        _reset_root()
        for h in saved_handlers:
            root.addHandler(h)
        root.setLevel(saved_level)


def test_unwritable_log_folder_falls_back_to_stderr(tmp_path, monkeypatch):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setattr(paths, "app_data_dir", lambda: blocker)    # a file where the folder should be
    root = logging.getLogger()
    saved_handlers, saved_level = list(root.handlers), root.level
    _reset_root()
    try:
        assert app_main.setup_logging() is None
    finally:
        _reset_root()
        for h in saved_handlers:
            root.addHandler(h)
        root.setLevel(saved_level)
