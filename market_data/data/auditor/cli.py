from __future__ import annotations

import argparse
import datetime
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from alpaca.data.enums import Adjustment, DataFeed
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.timeframe import TimeFrame
from loguru import logger

from config import (
    ALPACA_CONFIG,
    DATA_AUDIT_CONFIG,
    MARKET_DATA_CONFIG,
    POSTGRES_CONFIG,
)
from market_data.asset.repository import AssetRepository
from market_data.data.auditor.core import BarDataAuditor
from market_data.data.auditor.helpers import _UNSET, parse_asof
from market_data.data.repository import BarIndexRepository, SymbolAuditStateRepository
from market_data.db import DatabasePool, init_schema
from market_data.schemas import DataAuditSummary


def launch_audit_process(
    extra_args: Sequence[str] = (),
    log_path: Path = Path("logs/audit_data.log"),
) -> subprocess.Popen[bytes]:
    """Spawn `python -m market_data.data.auditor` detached and return its Popen handle.

    Long-lived callers (such as the / GUI) should retain the handle and call
    ``poll()`` so exited child processes are reaped instead of becoming zombies.
    """
    log_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "market_data.data.auditor", *extra_args]
    with open(log_path, "a", encoding="utf-8") as log_file:
        proc = subprocess.Popen(
            cmd,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    logger.info(
        "Launched background data audit (pid={}, log={}, args={})",
        proc.pid,
        log_path,
        list(extra_args),
    )
    return proc


def launch_audit_background(
    extra_args: Sequence[str] = (),
    log_path: Path = Path("logs/audit_data.log"),
) -> int:
    """Spawn `python -m market_data.data.auditor` detached in the background."""
    return launch_audit_process(extra_args=extra_args, log_path=log_path).pid


def run_data_audit(
    *,
    db: DatabasePool | None = None,
    symbols: Sequence[str] | None = None,
    exchanges: Sequence[str] | None = None,
    statuses: Sequence[str] | None = None,
    timeframe: str | TimeFrame | None = None,
    feed: str | DataFeed | None = None,
    adjustment: str | Adjustment | None = None,
    asof: str | None = _UNSET,
    start_date: datetime.date | None = None,
    audit_every_n: int | None = None,
    requests_per_minute: int | None = None,
    max_workers: int | None = None,
    freshness_hours: float | None = None,
    force: bool = False,
    full_audit: bool = False,
    limit: int | None = None,
) -> DataAuditSummary:
    """Initialize bar_index schema and run BarDataAuditor."""
    owns_pool = db is None
    pool = db if db is not None else DatabasePool(POSTGRES_CONFIG)
    if owns_pool:
        pool.open()
    try:
        init_schema(pool)
        client = StockHistoricalDataClient(
            api_key=ALPACA_CONFIG.api_key,
            secret_key=ALPACA_CONFIG.secret_key,
        )
        updates: dict[str, Any] = {}
        if requests_per_minute is not None:
            updates["requests_per_minute"] = requests_per_minute
        if max_workers is not None:
            updates["max_workers"] = max_workers
        if freshness_hours is not None:
            updates["freshness_hours"] = freshness_hours
        if asof is not _UNSET:
            updates["asof"] = parse_asof(asof)
        cfg = DATA_AUDIT_CONFIG.model_copy(update=updates) if updates else DATA_AUDIT_CONFIG
        auditor = BarDataAuditor(
            client=client,
            root_directory=MARKET_DATA_CONFIG.root_directory,
            asset_repository=AssetRepository(pool),
            bar_index_repository=BarIndexRepository(pool),
            symbol_state_repository=SymbolAuditStateRepository(pool),
            audit_config=cfg,
        )
        return auditor.run(
            symbols=symbols,
            exchanges=exchanges,
            statuses=statuses,
            timeframe=timeframe,
            feed=feed,
            adjustment=adjustment,
            asof=asof,
            start_date=start_date,
            audit_every_n=audit_every_n,
            max_workers=max_workers,
            freshness_hours=freshness_hours,
            force=force,
            full_audit=full_audit,
            limit=limit,
        )
    finally:
        if owns_pool:
            pool.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Audit and update local monthly parquet bar files against Alpaca and Postgres bar_index."
    )
    parser.add_argument("--symbols", nargs="+", help="Explicit list of symbols to audit.")
    parser.add_argument(
        "--exchanges",
        nargs="+",
        help="Override exchanges filter (e.g. AMEX NASDAQ NYSE).",
    )
    parser.add_argument(
        "--statuses",
        nargs="+",
        help="Override statuses filter (e.g. active inactive).",
    )
    parser.add_argument("--timeframe", help="Target bar size (e.g. 1Min, 5Min, 1Day).")
    parser.add_argument("--feed", help="Alpaca feed source (e.g. sip, iex).")
    parser.add_argument("--adjustment", help="Alpaca adjustment (e.g. raw, split, all).")
    parser.add_argument(
        "--asof",
        default=_UNSET,
        help=(
            "Alpaca asof ticker-resolution parameter: '-' (literal ticker, no remap), "
            "'YYYY-MM-DD' (resolve as of date), or 'none' (Alpaca default). "
            "Defaults to env/config.toml [market-data.audit].asof."
        ),
    )
    parser.add_argument(
        "--start-date",
        help="Earliest date to query in YYYY-MM-DD format (default from config).",
    )
    parser.add_argument(
        "--audit-every-n",
        type=int,
        help="Audit every Nth checked file (default from config).",
    )
    parser.add_argument(
        "--rpm",
        "--requests-per-minute",
        dest="requests_per_minute",
        type=int,
        help="Override Alpaca pacing limit in requests/min (e.g. 190 for Basic, 9500 for Algo Trader Plus).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        help="Concurrent worker threads (default from config).",
    )
    parser.add_argument(
        "--freshness-hours",
        type=float,
        help="Skip symbols already checked within this many hours (0 to disable).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Ignore freshness and inactive-complete state and re-check all target symbols.",
    )
    parser.add_argument(
        "--full-audit",
        action="store_true",
        help="Audit EVERY month of every target symbol (ignores freshness, inactive-complete, and prior is_audited=True).",
    )
    parser.add_argument(
        "--background",
        "--bg",
        dest="background",
        action="store_true",
        help="Run detached in the background and log output to --log-file.",
    )
    parser.add_argument(
        "--log-file",
        default="logs/audit_data.log",
        help="Log file path when running with --background (default: logs/audit_data.log).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        help="Limit number of symbols processed (useful for smoke testing).",
    )
    args = parser.parse_args(argv)

    if args.background:
        raw_argv = list(sys.argv[1:] if argv is None else argv)
        forwarded: list[str] = []
        skip_next = False
        for token in raw_argv:
            if skip_next:
                skip_next = False
                continue
            if token in ("--background", "--bg"):
                continue
            if token == "--log-file":
                skip_next = True
                continue
            if token.startswith("--log-file="):
                continue
            forwarded.append(token)
        pid = launch_audit_background(
            extra_args=forwarded,
            log_path=Path(args.log_file),
        )
        print(f"Background audit started (pid={pid}, log={args.log_file})")
        return 0

    start_d = (
        datetime.date.fromisoformat(args.start_date) if args.start_date else None
    )
    summary = run_data_audit(
        symbols=args.symbols,
        exchanges=args.exchanges,
        statuses=args.statuses,
        timeframe=args.timeframe,
        feed=args.feed,
        adjustment=args.adjustment,
        asof=args.asof,
        start_date=start_d,
        audit_every_n=args.audit_every_n,
        requests_per_minute=args.requests_per_minute,
        max_workers=args.workers,
        freshness_hours=args.freshness_hours,
        force=args.force,
        full_audit=args.full_audit,
        limit=args.limit,
    )
    print(summary.model_dump_json(indent=2))
    return 0
