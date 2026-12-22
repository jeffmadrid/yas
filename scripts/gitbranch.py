"""Asynchronous git branch lookup for the yas sidebar.

Branch lookups are kept off the curses UI thread: a daemon worker polls the
requested directories and publishes results into a cache that the UI reads
without blocking. Only HEAD is inspected (no working-tree status scan), and
each subprocess is bounded by a timeout.
"""

from __future__ import annotations

import os
import subprocess
import threading
import time
from typing import Callable, Iterable, Optional, Sequence, Tuple

GitResult = Optional[Tuple[int, str, str]]
GitRunner = Callable[[Sequence[str], float, threading.Event], GitResult]
Lookup = Callable[[str], tuple[bool, str]]


def run_git(
    args: Sequence[str],
    timeout: float,
    cancel: threading.Event | None = None,
) -> GitResult:
    """Run git with args, returning (rc, stdout, stderr), or None on timeout.

    The subprocess is terminated when the timeout expires or cancel is set.
    """
    try:
        proc = subprocess.Popen(
            ["git", *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
    except (FileNotFoundError, OSError):
        return (127, "", "")
    deadline = time.monotonic() + timeout
    while True:
        try:
            out, err = proc.communicate(timeout=0.05)
            return proc.returncode, out, err
        except subprocess.TimeoutExpired:
            if (cancel is not None and cancel.is_set()) or time.monotonic() >= deadline:
                try:
                    proc.terminate()
                except OSError:
                    pass
                try:
                    proc.communicate(timeout=0.2)
                except subprocess.TimeoutExpired:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                    try:
                        proc.communicate()
                    except (OSError, ValueError):
                        pass
                return None


def lookup_branch(
    directory: str,
    timeout: float = 2.0,
    cancel: threading.Event | None = None,
    runner: GitRunner | None = None,
) -> tuple[bool, str]:
    """Return (completed, branch) for directory.

    A completed lookup returns branch="" when the directory is not a git
    repository. An incomplete lookup (timeout/cancellation) returns
    (False, "") so callers can keep the previous cached value.
    """
    if not directory:
        return True, ""
    run = runner or run_git

    result = run(
        ["-C", directory, "symbolic-ref", "--short", "-q", "HEAD"],
        timeout,
        cancel or threading.Event(),
    )
    if result is None:
        return False, ""
    returncode, stdout, _ = result
    if returncode == 0:
        branch = stdout.strip().splitlines()[0].strip() if stdout.strip() else ""
        if branch:
            return True, branch

    result = run(
        ["-C", directory, "rev-parse", "--short", "HEAD"],
        timeout,
        cancel or threading.Event(),
    )
    if result is None:
        return False, ""
    returncode, stdout, _ = result
    if returncode == 0 and stdout.strip():
        return True, stdout.strip().splitlines()[0].strip()
    return True, ""


class BranchPoller:
    """Background poller that maps directory paths to git branch names."""

    def __init__(
        self,
        refresh: float = 5.0,
        timeout: float = 2.0,
        lookup: Lookup | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.refresh = max(0.01, refresh)
        self.timeout = timeout
        self._lookup = lookup or self._default_lookup
        self._clock = clock
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._targets: set[str] = set()
        self._cache: dict[str, str] = {}
        self._checked: dict[str, float] = {}
        self._closed = False
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None

    def _default_lookup(self, path: str) -> tuple[bool, str]:
        return lookup_branch(path, self.timeout, self._cancel)

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._run, name="yas-branch", daemon=True
        )
        self._thread.start()

    def close(self) -> None:
        with self._cond:
            if self._closed:
                return
            self._closed = True
            self._cancel.set()
            self._cond.notify_all()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)

    def set_targets(self, paths: Iterable[str]) -> None:
        """Replace the set of directories to poll."""
        normalized = {os.fspath(path) for path in paths if path}
        with self._cond:
            if normalized == self._targets:
                return
            self._targets = normalized
            for key in list(self._cache):
                if key not in normalized:
                    del self._cache[key]
            for key in list(self._checked):
                if key not in normalized:
                    del self._checked[key]
            self._cond.notify_all()

    def branch_for(self, path: str) -> str:
        """Return the cached branch for path (empty if unknown)."""
        with self._lock:
            return self._cache.get(path, "")

    def _next_target_locked(self) -> tuple[str | None, float | None]:
        now = self._clock()
        due: list[str] = []
        next_due: float | None = None
        for path in self._targets:
            checked = self._checked.get(path)
            if checked is None:
                due.append(path)
                continue
            at = checked + self.refresh
            if at <= now:
                due.append(path)
            elif next_due is None or at < next_due:
                next_due = at
        if due:
            path = sorted(due)[0]
            self._checked[path] = now
            return path, None
        return None, next_due

    def _run(self) -> None:
        while True:
            with self._cond:
                path: str | None = None
                while not self._closed:
                    path, next_due = self._next_target_locked()
                    if path is not None:
                        break
                    if next_due is None:
                        self._cond.wait()
                    else:
                        wait = next_due - self._clock()
                        if wait <= 0:
                            continue
                        self._cond.wait(timeout=wait)
                if self._closed:
                    return
            assert path is not None
            ok, branch = self._lookup(path)
            with self._cond:
                if self._closed:
                    return
                if path not in self._targets:
                    continue
                if ok:
                    if branch:
                        self._cache[path] = branch
                    else:
                        self._cache.pop(path, None)
