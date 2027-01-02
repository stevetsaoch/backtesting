"""Zombie-safe subprocess queue manager for ``backtest run`` jobs."""

from __future__ import annotations

import datetime
import subprocess
import sys
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict

JobStatus = Literal["running", "completed", "failed", "canceled"]


class RunJobRecord(BaseModel):
    """Immutable snapshot of a managed backtest subprocess job."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: str
    run_id: str
    preset_name: str
    mode: str
    pid: int | None = None
    log_path: str
    started_at: datetime.datetime
    finished_at: datetime.datetime | None = None
    exit_code: int | None = None
    status: JobStatus = "running"


def list_disk_runs(runs_root: Path) -> list[dict[str, str]]:
    """Scan local run output directories off the event loop (Postgres-free)."""
    if not runs_root.is_dir():
        return []
    entries: list[dict[str, str]] = []
    for child in sorted(runs_root.iterdir(), reverse=True):
        if not child.is_dir():
            continue
        has_summary = (child / "oos_summary.json").is_file()
        has_evals = (child / "preset_evaluations.parquet").is_file()
        if has_summary or has_evals or (child / "events").is_dir():
            entries.append(
                {
                    "run_id": child.name,
                    "run_dir": str(child),
                    "has_summary": "yes" if has_summary else "no",
                }
            )
    return entries


class RunJobManager:
    """Thread-safe subprocess registry preventing duplicate concurrent ``run_id`` writes."""

    def __init__(self, logs_dir: Path) -> None:
        self._logs_dir = logs_dir
        self._logs_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._jobs: dict[str, RunJobRecord] = {}
        self._procs: dict[str, subprocess.Popen[bytes]] = {}
        self._log_handles: dict[str, object] = {}

    def _reap_locked(self) -> None:
        for job_id, proc in list(self._procs.items()):
            rc = proc.poll()
            if rc is None:
                continue
            handle = self._log_handles.pop(job_id, None)
            if handle is not None and hasattr(handle, "close"):
                handle.close()  # type: ignore[union-attr]
            self._procs.pop(job_id, None)
            rec = self._jobs[job_id]
            if rec.status == "running":
                new_status: JobStatus = "completed" if rc == 0 else "failed"
            else:
                new_status = rec.status
            self._jobs[job_id] = rec.model_copy(
                update={
                    "status": new_status,
                    "exit_code": rc,
                    "finished_at": datetime.datetime.now(datetime.timezone.utc),
                }
            )

    def start_job(
        self,
        *,
        preset_name: str,
        mode: str = "full",
        run_id: str | None = None,
        command: Sequence[str] | None = None,
    ) -> RunJobRecord:
        """Spawn an isolated subprocess unless ``run_id`` already has an active writer."""
        resolved_run_id = run_id or str(uuid4())
        with self._lock:
            self._reap_locked()
            for existing in self._jobs.values():
                if existing.run_id == resolved_run_id and existing.status == "running":
                    raise ValueError(
                        f"Conflicting active job already writing to run_id '{resolved_run_id}'."
                    )

            job_id = uuid4().hex[:12]
            log_path = self._logs_dir / f"{resolved_run_id}_{job_id}.log"
            cmd = (
                list(command)
                if command is not None
                else [
                    sys.executable,
                    "-m",
                    "cli.main",
                    "run",
                    "--preset",
                    preset_name,
                    "--mode",
                    mode,
                    "--new-run" if run_id is None else "--resume",
                    *([] if run_id is None else [resolved_run_id]),
                ]
            )
            log_file = log_path.open("ab")
            proc = subprocess.Popen(
                cmd,
                stdout=log_file,
                stderr=subprocess.STDOUT,
            )
            record = RunJobRecord(
                job_id=job_id,
                run_id=resolved_run_id,
                preset_name=preset_name,
                mode=mode,
                pid=proc.pid,
                log_path=str(log_path),
                started_at=datetime.datetime.now(datetime.timezone.utc),
                status="running",
            )
            self._jobs[job_id] = record
            self._procs[job_id] = proc
            self._log_handles[job_id] = log_file
            return record

    def cancel(self, job_id: str) -> bool:
        """Send graceful ``SIGTERM`` to a running job subprocess."""
        with self._lock:
            self._reap_locked()
            proc = self._procs.get(job_id)
            rec = self._jobs.get(job_id)
            if proc is None or rec is None:
                return False
            proc.terminate()
            self._jobs[job_id] = rec.model_copy(update={"status": "canceled"})
            return True

    def poll_all(self) -> tuple[RunJobRecord, ...]:
        """Reap exited subprocesses and return immutable job snapshots."""
        with self._lock:
            self._reap_locked()
            return tuple(self._jobs.values())

    def tail_log(self, job_id: str, *, max_lines: int = 80) -> str:
        with self._lock:
            rec = self._jobs.get(job_id)
        if rec is None:
            return ""
        path = Path(rec.log_path)
        if not path.is_file():
            return ""
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(lines[-max_lines:])


__all__ = [
    "JobStatus",
    "RunJobManager",
    "RunJobRecord",
    "list_disk_runs",
]
