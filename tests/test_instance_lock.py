"""R1 (moum player interop): `<app data>/moum_deck.lock` is held while moum deck runs, released
at the end, and a lock left by a crashed moum deck is taken over. Other processes are real
subprocesses: QLockFile's answer depends on whether the owning process is alive."""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import time

import pytest

from moum_deck import instance_lock
from moum_deck.instance_lock import InstanceLock, is_running


def _child_env() -> dict:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)
    env["QT_QPA_PLATFORM"] = "offscreen"
    return env


def _spawn_holder(path, exit_mode: str) -> subprocess.Popen:
    """A process that takes the lock, prints READY, then waits for a line on stdin and either
    releases it ("clean") or dies without releasing it ("crash")."""
    code = textwrap.dedent(f"""
        import os, sys
        from PySide6.QtCore import QCoreApplication
        app = QCoreApplication([])
        app.setApplicationName("moum deck")      # as main.py does before the lock is taken
        from moum_deck.instance_lock import InstanceLock
        lock = InstanceLock({str(path)!r})
        assert lock.acquire(0), "child could not take the lock"
        print("READY", flush=True)
        sys.stdin.readline()
        if {exit_mode!r} == "crash":
            os._exit(3)          # no unlock, no cleanup: what a crash leaves behind
        lock.release()
        print("RELEASED", flush=True)
    """)
    proc = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, env=_child_env())
    line = proc.stdout.readline().strip()
    if line != "READY":
        proc.kill()
        pytest.fail(f"lock holder did not start: {line!r} {proc.stderr.read()}")
    return proc


def test_lock_path_is_in_app_data(tmp_path):
    from moum_deck.library.paths import app_data_dir
    assert instance_lock.lock_path() == app_data_dir() / "moum_deck.lock"


def test_acquire_and_release_in_process(qapp, tmp_path):
    path = tmp_path / "moum_deck.lock"
    lock = InstanceLock(path)
    assert lock.acquire(0)
    assert lock.held and path.exists()
    lock.release()
    assert not lock.held
    assert not path.exists()


def test_running_deck_is_seen_and_release_clears_it(qapp, tmp_path):
    path = tmp_path / "moum_deck.lock"
    assert not is_running(path)
    holder = _spawn_holder(path, "clean")
    try:
        assert is_running(path)
        # an old lock file (a deck that has been running for an hour) is still a live lock
        old = time.time() - 3600
        os.utime(path, (old, old))
        assert is_running(path)
        assert path.exists()              # the probe never deletes the holder's lock file
        mine =InstanceLock(path)
        assert not mine.acquire(200)      # a second deck does not get it either
        mine.release()
    finally:
        holder.stdin.write("\n")
        holder.stdin.flush()
        assert holder.stdout.readline().strip() == "RELEASED"
        holder.wait(10)
    assert not is_running(path)


def test_lock_left_by_a_crash_is_taken_over(qapp, tmp_path):
    path = tmp_path / "moum_deck.lock"
    holder = _spawn_holder(path, "crash")
    holder.stdin.write("\n")
    holder.stdin.flush()
    assert holder.wait(10) == 3
    assert path.exists()                  # the crash left the file behind
    assert not is_running(path)           # ... but nobody owns it
    lock = InstanceLock(path)
    assert lock.acquire(0)
    lock.release()


def test_busy_lock_is_retried_in_the_background(qapp, qtbot, tmp_path):
    path = tmp_path / "moum_deck.lock"
    holder = _spawn_holder(path, "clean")
    lock = InstanceLock(path, retry_interval_ms=50)
    try:
        assert not lock.acquire(0)
    finally:
        holder.stdin.write("\n")
        holder.stdin.flush()
        holder.wait(10)
    qtbot.waitUntil(lambda: lock.held, timeout=3000)
    lock.release()
