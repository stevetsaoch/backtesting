from __future__ import annotations

import sys
from pathlib import Path

from loguru import logger

DEFAULT_LOG_DIR = Path("logs")


def configure_logging(
    log_dir: Path | str | None = None,
    *,
    enable_file_logging: bool = True,
    level: str = "DEBUG",
    colorize: bool = True,
) -> None:
    """Configure loguru stderr logging and optional rotating/structured file sinks."""
    logger.remove()
    logger.add(sys.stderr, level=level, colorize=colorize)

    if not enable_file_logging:
        return

    target_dir = DEFAULT_LOG_DIR if log_dir is None else Path(log_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    logger.add(
        target_dir / "app_{time:YYYY-MM-DD}.log",
        rotation="10 MB",
        retention="30 days",
        encoding="utf8",
        level=level,
    )
    logger.add(
        target_dir / "structured_{time:YYYY-MM-DD}.jsonl",
        rotation="10 MB",
        retention="30 days",
        encoding="utf8",
        level=level,
        serialize=True,
        filter=lambda r: "payload" in r["extra"],
    )


__all__ = ["DEFAULT_LOG_DIR", "configure_logging", "logger"]
