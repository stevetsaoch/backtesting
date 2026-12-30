"""State and launch guards for triggering background error repair from /data."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from market_data.repair import launch_repair_process

DEFAULT_REPAIR_LOG_PATH = Path("logs/repair_errors.log")

LaunchRepairFn = Callable[[Sequence[str], Path], int]
LaunchRepairProcessFn = Callable[[Sequence[str], Path], subprocess.Popen[bytes]]
PidAliveFn = Callable[[int], bool]


def _is_zombie_pid(pid: int) -> bool:
    """Return True if ``pid`` is a POSIX zombie (defunct) process."""
    if os.name == "nt":
        return False
    try:
        out = subprocess.check_output(
            ["ps", "-o", "stat=", "-p", str(pid)],
            stderr=subprocess.DEVNULL,
            timeout=1.0,
            text=True,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    stat = out.strip()
    return not stat or stat.startswith("Z")


def is_process_running(pid: int | None) -> bool:
    """Return True if a local non-zombie OS process with ``pid`` appears to be running."""
    if pid is None or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return not _is_zombie_pid(pid)
    except OSError:
        return False
    return not _is_zombie_pid(pid)


def build_repair_args(*, timeframe: str | None = None) -> list[str]:
    """Build CLI arguments for launching background error repair."""
    tf = timeframe.strip() if timeframe is not None else ""
    if tf:
        return ["--timeframe", tf]
    return []


class RepairJobState:
    """Tracks the currently launched background repair process and prevents duplicate runs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self.pid: int | None = None
        self.log_path: str | None = None
        self.timeframe: str | None = None
        self.started_at: float | None = None

    def _clear_if_exited_locked(self, pid_alive_fn: PidAliveFn) -> bool:
        if self._proc is not None:
            # poll() both detects exit accurately and reaps zombie children.
            if self._proc.poll() is None:
                return True
            self._proc = None
            self.pid = None
            return False
        if self.pid is None:
            return False
        if pid_alive_fn(self.pid):
            return True
        self.pid = None
        return False

    def is_running(self, *, pid_alive_fn: PidAliveFn = is_process_running) -> bool:
        with self._lock:
            return self._clear_if_exited_locked(pid_alive_fn)

    def can_launch(
        self,
        *,
        error_count: int,
        db_live: bool,
        pid_alive_fn: PidAliveFn = is_process_running,
    ) -> bool:
        with self._lock:
            running = self._clear_if_exited_locked(pid_alive_fn)
            return db_live and error_count > 0 and not running

    def status_message(self, *, pid_alive_fn: PidAliveFn = is_process_running) -> str | None:
        with self._lock:
            running = self._clear_if_exited_locked(pid_alive_fn)
            if running and self.pid is not None:
                tf_note = f" ({self.timeframe})" if self.timeframe else ""
                return (
                    f"Repair running{tf_note} (pid={self.pid}, log={self.log_path}). "
                    "Click Refresh after completion."
                )
            if self.log_path is not None and self.started_at is not None:
                return (
                    f"Repair process finished (log={self.log_path}). "
                    "Click Refresh to reload /data counts."
                )
            return None

    def launch(
        self,
        *,
        error_count: int,
        db_live: bool,
        timeframe: str | None = None,
        log_path: Path = DEFAULT_REPAIR_LOG_PATH,
        launch_fn: LaunchRepairFn | None = None,
        popen_fn: LaunchRepairProcessFn = launch_repair_process,
        pid_alive_fn: PidAliveFn = is_process_running,
        now_fn: Callable[[], float] = time.time,
    ) -> tuple[bool, str]:
        """Attempt to start a detached background repair job with duplicate-launch protection."""
        with self._lock:
            if self._clear_if_exited_locked(pid_alive_fn):
                return (
                    False,
                    f"Repair is already running (pid={self.pid}, log={self.log_path}).",
                )
            if not db_live:
                return (
                    False,
                    "Load a live Postgres snapshot before running error repair.",
                )
            if error_count <= 0:
                return (
                    False,
                    "No failed or missing_raw files to repair.",
                )

            extra_args = build_repair_args(timeframe=timeframe)
            if launch_fn is not None:
                self._proc = None
                pid = launch_fn(extra_args, log_path)
            else:
                proc = popen_fn(extra_args, log_path)
                self._proc = proc
                pid = proc.pid
            self.pid = pid
            self.log_path = str(log_path)
            self.timeframe = timeframe.strip() if timeframe else None
            self.started_at = now_fn()
            tf_note = f" for {self.timeframe}" if self.timeframe else ""
            return (
                True,
                f"Started repair{tf_note} (pid={pid}, log={log_path}). "
                "Refresh /data when complete.",
            )


ACTIVE_REPAIR_JOB = RepairJobState()
