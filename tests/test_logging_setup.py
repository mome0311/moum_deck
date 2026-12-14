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


def _restore_hooks(monkeypatch):
    import sys
    import threading
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)


def _no_faulthandler(monkeypatch, calls):
    import faulthandler
    monkeypatch.setattr(faulthandler, "enable", lambda **kw: calls.append(kw))
    monkeypatch.setattr(app_main, "_crash_log_file", None)


def _close_crash_file():
    if app_main._crash_log_file is not None:
        app_main._crash_log_file.close()


def test_uncaught_errors_on_any_thread_reach_the_log(tmp_path, monkeypatch, caplog):
    import sys
    import threading
    _restore_hooks(monkeypatch)
    calls = []
    _no_faulthandler(monkeypatch, calls)
    seen = []
    monkeypatch.setattr(sys, "excepthook", lambda *a: seen.append("gui"))
    monkeypatch.setattr(threading, "excepthook", lambda args: seen.append("thread"))
    try:
        app_main.install_crash_logging(folder=tmp_path)
        app_main.install_crash_logging(folder=tmp_path)   # twice: still one hook each
        with caplog.at_level(logging.CRITICAL, logger="moum_deck.crash"):
            try:
                raise ValueError("boom on the gui thread")
            except ValueError:
                sys.excepthook(*sys.exc_info())

            def worker():
                raise RuntimeError("boom on a worker")
            t = threading.Thread(target=worker, name="poll")
            t.start()
            t.join()
        text = caplog.text
        assert "boom on the gui thread" in text
        assert "boom on a worker" in text and "poll" in text
        assert seen == ["gui", "thread"]          # the previous hooks still run, once
        assert len(calls) == 1 and calls[0]["all_threads"]
        assert (tmp_path / app_main.CRASH_LOG_NAME).exists()
    finally:
        _close_crash_file()


def test_ctrl_c_is_not_logged_as_a_crash(tmp_path, monkeypatch, caplog):
    import sys
    _restore_hooks(monkeypatch)
    _no_faulthandler(monkeypatch, [])
    monkeypatch.setattr(sys, "excepthook", lambda *a: None)
    try:
        app_main.install_crash_logging(folder=tmp_path)
        with caplog.at_level(logging.CRITICAL, logger="moum_deck.crash"):
            sys.excepthook(KeyboardInterrupt, KeyboardInterrupt(), None)
        assert "uncaught" not in caplog.text
    finally:
        _close_crash_file()


def test_a_crash_log_that_cannot_be_opened_never_stops_the_start(tmp_path, monkeypatch):
    _restore_hooks(monkeypatch)
    _no_faulthandler(monkeypatch, [])
    blocker = tmp_path / "not_a_folder"
    blocker.write_text("x")
    app_main.install_crash_logging(folder=blocker)   # no exception
    assert app_main._crash_log_file is None
