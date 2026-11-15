"""Bounded trusted local processes on Linux/macOS, not an execution sandbox.

Descendants must remain in their inherited process group. Deliberate setsid or
setpgid escapes and external SIGCHLD reapers are outside this contract. Windows
is rejected: taskkill alone does not provide reliable descendant containment.
"""
from __future__ import annotations

import errno
import math
import os
from pathlib import Path
import re
import select
import selectors
import signal
import subprocess
import sys
import threading
import time

from .planning_validation import PlanError


def _darwin_group_has_no_live_members(pgid):
    # XNU killpg1 excludes zombies, then returns EPERM for an existing group
    # with no signalable members. Do not confuse that with a live permission
    # failure: require a complete, bounded system process-state snapshot.
    from .collect import _run

    try:
        result = _run("/bin/ps", ["-axo", "pgid=,stat="], 2)
        if result.returncode or result.stderr.strip() or not result.stdout.strip():
            return False
        for line in result.stdout.splitlines():
            fields = line.split()
            if len(fields) != 2 or not fields[0].isdigit():
                return False
            if int(fields[0]) == pgid and not fields[1].startswith("Z"):
                return False
        return True
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


class ProcessRunner:
    """Launch once; drain in a worker so bounds apply even before wait().

    The first stop/cancel/bound wins. Stored byte counts describe the capped
    files, not discarded output. Calls after completion cannot change a result.
    wait() is repeatable and returns a fresh result dictionary. stop()/cancel()
    request asynchronous termination; wait() is the cleanup barrier. ``finish()``
    ends a server-style process that has done its work: SIGTERM without a stop
    reason, so its own exit status decides ``succeeded``/``failed``. ``stdin_path``
    (a regular file, never followed through a symlink) replaces /dev/null as stdin;
    ``log_prefix`` names the logs ``<prefix>stdout.log``/``<prefix>stderr.log``.
    ``process_cwd`` optionally separates the child's cwd from the writable log
    directory; callers are responsible for their stronger cwd policy checks.
    """

    _GRACE_SECONDS = 0.25
    _DRAIN_SECONDS = 0.25
    _POLL_SECONDS = 0.02

    def __init__(self, argv, cwd, env, *, timeout_seconds, log_limit_bytes, stdin_path=None, log_prefix="",
                 process_cwd=None):
        if (isinstance(timeout_seconds, bool)
                or not isinstance(timeout_seconds, (int, float))
                or not math.isfinite(timeout_seconds) or timeout_seconds <= 0
                or type(log_limit_bytes) is not int or log_limit_bytes < 0):
            raise PlanError("invalid_process_limits")
        if (not isinstance(argv, (list, tuple)) or not argv
                or any(not isinstance(arg, str) or "\0" in arg for arg in argv)):
            raise PlanError("invalid_process_arguments")
        self._argv = list(argv)
        self._cwd = Path(cwd)
        self._process_cwd = self._cwd if process_cwd is None else Path(process_cwd)
        self._env = dict(env) if env is not None else None
        self._timeout = timeout_seconds
        self._limit = log_limit_bytes
        if not isinstance(log_prefix, str) or not re.fullmatch(r"[a-z0-9-]{0,32}", log_prefix):
            raise PlanError("invalid_process_arguments")
        self._stdin = None if stdin_path is None else Path(stdin_path)
        self._paths = {name: self._cwd / (log_prefix + name + ".log") for name in ("stdout", "stderr")}
        self._counts = {"stdout": 0, "stderr": 0}
        self._lock = threading.RLock()
        self._thread = None
        self._process = None
        self._result = None
        self._error = None
        self._reason = None
        self._exited = False
        self._finish_grace = None

    def logs(self):
        """Paths are reserved at start(), exclusively and with mode 0600."""
        return dict(self._paths)

    def start(self):
        with self._lock:
            if self._error is not None:
                raise PlanError(self._error) from None
            if self._thread is not None or self._result is not None:
                return self
            if os.name != "posix" or sys.platform not in {"linux", "darwin"}:
                raise PlanError("unsupported_process_platform")
            if signal.getsignal(signal.SIGCHLD) == signal.SIG_IGN:
                raise PlanError("unsupported_process_environment")
            if (sys.platform == "linux" and not hasattr(os, "waitid")) or (
                    sys.platform == "darwin" and not hasattr(select, "kqueue")):
                raise PlanError("unsupported_process_platform")
            files = {}
            stdin = None
            try:
                for name, path in self._paths.items():
                    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                 | os.O_NOFOLLOW, 0o600)
                    files[name] = os.fdopen(fd, "wb", buffering=0)
                if self._stdin is not None:
                    stdin = os.open(self._stdin, os.O_RDONLY | os.O_NOFOLLOW)
                self._process = subprocess.Popen(
                    self._argv, cwd=self._process_cwd, env=self._env,
                    stdin=subprocess.DEVNULL if stdin is None else stdin, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, shell=False, close_fds=True,
                    start_new_session=True,
                )
                self._started = time.monotonic()
                self._thread = threading.Thread(target=self._run, args=(files,), daemon=True)
                self._thread.start()
            except (OSError, ValueError, RuntimeError):
                if self._process is not None:
                    try:
                        self._signal_group(signal.SIGKILL)
                        self._process.wait(timeout=1)
                    except (OSError, subprocess.SubprocessError):
                        self._error = "process_cleanup_failed"
                    self._process.stdout.close()
                    self._process.stderr.close()
                for file in files.values():
                    file.close()
                self._error = self._error or "process_start_failed"
                raise PlanError(self._error) from None
            finally:
                if stdin is not None:
                    os.close(stdin)
        return self

    def stop(self):
        self._request("stopped")

    def cancel(self):
        self._request("cancelled")

    def finish(self, grace_seconds):
        """SIGTERM the group, then SIGKILL after ``grace_seconds``; the exit status decides the state."""
        if (isinstance(grace_seconds, bool) or not isinstance(grace_seconds, (int, float))
                or not math.isfinite(grace_seconds) or grace_seconds <= 0):
            raise PlanError("invalid_process_limits")
        with self._lock:
            if self._result is None and self._error is None and not self._exited and self._finish_grace is None:
                self._finish_grace = float(grace_seconds)

    def finished(self):
        """True once the process has exited (or can no longer run); wait() then returns promptly."""
        with self._lock:
            return self._exited or self._result is not None or self._error is not None

    def _request(self, reason):
        with self._lock:
            if self._result is not None or self._error is not None or self._exited:
                return
            if self._reason is None:
                self._reason = reason
            if self._process is None:
                self._result = self._make_result(None)

    def wait(self):
        with self._lock:
            if self._error is not None:
                raise PlanError(self._error) from None
            thread = self._thread
            if thread is None and self._result is None and self._error is None:
                raise PlanError("process_not_started")
        if thread is not None:
            thread.join()
        with self._lock:
            if self._error is not None:
                raise PlanError(self._error) from None
            return dict(self._result)

    def _make_result(self, returncode):
        return dict(state=self._reason or ("succeeded" if returncode == 0 else "failed"),
                    returncode=returncode, stdout_bytes=self._counts["stdout"],
                    stderr_bytes=self._counts["stderr"])

    def _signal_group(self, signum):
        # Never poll()/wait() before the FINAL group signal. The unreaped leader
        # reserves its PID/PGID even if it exited before its descendants did.
        try:
            os.killpg(self._process.pid, signum)
        except ProcessLookupError:
            pass
        except PermissionError:
            if sys.platform != "darwin" or not _darwin_group_has_no_live_members(self._process.pid):
                raise

    def _observe_exit(self, queue):
        if queue is not None:
            return bool(queue.control(None, 1, 0))
        return os.waitid(os.P_PID, self._process.pid,
                         os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None

    def _drain(self, selector, files, timeout):
        for key, _ in selector.select(timeout):
            try:
                data = os.read(key.fd, 65536)
            except BlockingIOError:
                continue
            if not data:
                selector.unregister(key.fileobj)
                key.fileobj.close()
                continue
            name = key.data
            remaining = self._limit - sum(self._counts.values())
            kept = data[:remaining]
            if kept:
                # FileIO.write may be short; account only bytes actually stored.
                view = memoryview(kept)
                while view:
                    written = files[name].write(view)
                    if not written:
                        raise OSError("short log write")
                    self._counts[name] += written
                    view = view[written:]
            if len(data) > remaining:
                with self._lock:
                    if self._reason is None:
                        self._reason = "output_limit"

    def _run(self, files):
        selector = None
        queue = None
        reaped = False
        own_child = True
        failure = None
        try:
            selector = selectors.DefaultSelector()
            for name in ("stdout", "stderr"):
                pipe = getattr(self._process, name)
                os.set_blocking(pipe.fileno(), False)
                selector.register(pipe, selectors.EVENT_READ, name)
            if sys.platform == "darwin":
                queue = select.kqueue()
                event = select.kevent(self._process.pid, filter=select.KQ_FILTER_PROC,
                                      flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                                      fflags=select.KQ_NOTE_EXIT)
                try:
                    queue.control([event], 0, 0)
                except OSError as exc:
                    if exc.errno != errno.ESRCH:
                        raise
                    # An already-exited unreaped child may not be registrable.
                    self._exited = True
            terminate_at = None
            drain_until = None
            while True:
                now = time.monotonic()
                if not self._exited:
                    try:
                        exited = self._observe_exit(queue)
                    except ChildProcessError:
                        # An external reaper violated ownership; do not risk
                        # signalling a PID that may now belong to someone else.
                        own_child = False
                        raise
                    if exited:
                        with self._lock:
                            self._exited = True
                with self._lock:
                    if (self._reason is None and not self._exited
                            and now - self._started >= self._timeout):
                        self._reason = "timed_out"
                    terminate = self._reason is not None or self._exited or self._finish_grace is not None
                    finishing = self._reason is None and self._finish_grace is not None
                    grace = self._finish_grace if finishing else self._GRACE_SECONDS
                if terminate and terminate_at is None:
                    self._signal_group(signal.SIGTERM)
                    terminate_at = now + grace
                # A finished server's long grace ends as soon as it has exited (its status is kept);
                # the group KILL then only reaches leftover descendants.
                if (terminate_at is not None and drain_until is None
                        and (now >= terminate_at or (finishing and self._exited))):
                    self._signal_group(signal.SIGKILL)
                    drain_until = now + self._DRAIN_SECONDS
                # The post-KILL deadline also bounds pipes inherited by a child
                # which escaped the group (unsupported, but must not hang wait).
                if drain_until is not None and (not selector.get_map() or now >= drain_until):
                    break
                self._drain(selector, files, self._POLL_SECONDS)
            self._process.wait(timeout=1)
            reaped = True
        except (OSError, ValueError, subprocess.SubprocessError):
            failure = "process_execution_failed"
        finally:
            if not reaped and own_child:
                try:
                    self._signal_group(signal.SIGKILL)
                    self._process.wait(timeout=1)
                except (OSError, subprocess.SubprocessError):
                    failure = "process_cleanup_failed"
            if selector is not None:
                selector.close()
            if queue is not None:
                queue.close()
            for name, file in files.items():
                getattr(self._process, name).close()
                file.close()
            with self._lock:
                self._error = failure
                self._result = self._make_result(self._process.returncode)
