"""State and launch guards for triggering background data audit from the Data page."""

from __future__ import annotations

import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from gui.data_status.repair_trigger import PidAliveFn, is_process_running
from market_data.data.auditor import launch_audit_process

DEFAULT_AUDIT_LOG_PATH = Path("logs/audit_data.log")

LaunchAuditFn = Callable[[Sequence[str], Path], int]
LaunchAuditProcessFn = Callable[[Sequence[str], Path], subprocess.Popen[bytes]]


def build_audit_args(*, timeframe: str | None = None) -> list[str]:
    """Build CLI arguments for launching background data download and audit."""
    tf = timeframe.strip() if timeframe is not None else ""
    if tf:
        return ["--timeframe", tf]
    return []


class AuditJobState:
    """Tracks the currently launched background audit process and prevents duplicate runs."""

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
        db_live: bool,
        pid_alive_fn: PidAliveFn = is_process_running,
    ) -> bool:
        with self._lock:
            running = self._clear_if_exited_locked(pid_alive_fn)
            return db_live and not running

    def status_message(self, *, pid_alive_fn: PidAliveFn = is_process_running) -> str | None:
        with self._lock:
            running = self._clear_if_exited_locked(pid_alive_fn)
            if running and self.pid is not None:
                tf_note = f" ({self.timeframe})" if self.timeframe else ""
                return (
                    f"Audit running{tf_note} (pid={self.pid}, log={self.log_path}). "
                    "Click Refresh after completion."
                )
            if self.log_path is not None and self.started_at is not None:
                return (
                    f"Audit process finished (log={self.log_path}). "
                    "Click Refresh to reload Data counts."
                )
            return None

    def launch(
        self,
        *,
        db_live: bool,
        timeframe: str | None = None,
        log_path: Path = DEFAULT_AUDIT_LOG_PATH,
        launch_fn: LaunchAuditFn | None = None,
        popen_fn: LaunchAuditProcessFn = launch_audit_process,
        pid_alive_fn: PidAliveFn = is_process_running,
        now_fn: Callable[[], float] = time.time,
    ) -> tuple[bool, str]:
        """Attempt to start a detached background data audit with duplicate-launch protection."""
        with self._lock:
            if self._clear_if_exited_locked(pid_alive_fn):
                return (
                    False,
                    f"Audit is already running (pid={self.pid}, log={self.log_path}).",
                )
            if not db_live:
                return (
                    False,
                    "Load a live Postgres snapshot before running data audit.",
                )

            extra_args = build_audit_args(timeframe=timeframe)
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
                f"Started data audit{tf_note} (pid={pid}, log={log_path}). "
                "Refresh Data when complete.",
            )


ACTIVE_AUDIT_JOB = AuditJobState()
