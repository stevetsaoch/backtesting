from __future__ import annotations

import concurrent.futures
import datetime
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path

import pandas as pd
from alpaca.data.enums import Adjustment, DataFeed
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.timeframe import TimeFrame
from loguru import logger

from config import DATA_AUDIT_CONFIG
from market_data.asset.repository import AssetRepository
from market_data.data.auditor.fetcher import (
    discover_active_months as _discover_active_months,
    discover_active_months_batch as _discover_active_months_batch,
    fetch_bars as _fetch_bars_impl,
)
from market_data.data.auditor.helpers import (
    _UNSET,
    _to_naive_utc,
    _write_parquet_atomic,
    bars_match_first_and_last,
    canonical_filename,
    filter_bars_to_window,
    month_bounds_utc,
    parse_adjustment,
    parse_asof,
    parse_feed,
    parse_timeframe,
    scan_existing_month_files,
)
from market_data.data.repository import BarIndexRepository, SymbolAuditStateRepository
from market_data.rate_limiter import AlpacaRateLimiter
from market_data.schemas import DataAuditSummary, SymbolAuditResult, SymbolAuditState
from schemas import DataAuditConfig


class BarDataAuditor:
    """Audits and updates monthly parquet bar files against Alpaca and Postgres bar_index."""

    def __init__(
        self,
        *,
        client: StockHistoricalDataClient,
        root_directory: Path,
        asset_repository: AssetRepository,
        bar_index_repository: BarIndexRepository,
        symbol_state_repository: SymbolAuditStateRepository | None = None,
        audit_config: DataAuditConfig = DATA_AUDIT_CONFIG,
        rate_limiter: AlpacaRateLimiter | None = None,
        now_fn: Callable[[], datetime.datetime] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        max_retries: int = 4,
    ) -> None:
        self._client = client
        self._root_directory = Path(root_directory)
        self._asset_repo = asset_repository
        self._bar_index_repo = bar_index_repository
        self._state_repo = symbol_state_repository
        self._cfg = audit_config
        self._now_fn = now_fn or (lambda: datetime.datetime.now(datetime.timezone.utc))
        self._local_now_fn: Callable[[], datetime.datetime] = (
            (lambda: now_fn().replace(tzinfo=None))
            if now_fn is not None
            else datetime.datetime.now
        )
        self._sleep_fn = sleep_fn
        self._max_retries = max_retries
        self._rate_limiter = rate_limiter or AlpacaRateLimiter(
            requests_per_minute=audit_config.requests_per_minute,
            burst=audit_config.rate_limit_burst,
            safety_buffer=audit_config.rate_limit_safety_buffer,
            sleep_fn=sleep_fn,
        )
        session = getattr(client, "_session", None)
        if session is not None:
            self._rate_limiter.attach_to_session(session)

    def _fetch_bars(
        self,
        *,
        symbol: str | Sequence[str],
        start: datetime.datetime,
        end: datetime.datetime | None,
        timeframe: TimeFrame,
        feed: DataFeed,
        adjustment: Adjustment,
        asof: str | None = _UNSET,
        limit: int | None = None,
    ) -> pd.DataFrame:
        return _fetch_bars_impl(
            client=self._client,
            rate_limiter=self._rate_limiter,
            default_asof=self._cfg.asof,
            max_retries=self._max_retries,
            sleep_fn=self._sleep_fn,
            symbol=symbol,
            start=start,
            end=end,
            timeframe=timeframe,
            feed=feed,
            adjustment=adjustment,
            asof=asof,
            limit=limit,
        )

    def discover_active_months_batch(
        self,
        *,
        symbols: Sequence[str],
        start_date: datetime.date,
        end_utc: datetime.datetime,
        feed: DataFeed,
        adjustment: Adjustment,
        asof: str | None = _UNSET,
        batch_size: int | None = None,
    ) -> dict[str, list[tuple[int, int]]]:
        """Discover active (year, month) pairs for many symbols using batched Month queries."""
        size = batch_size if batch_size is not None else self._cfg.discovery_batch_size
        return _discover_active_months_batch(
            fetch_fn=self._fetch_bars,
            symbols=symbols,
            start_date=start_date,
            end_utc=end_utc,
            feed=feed,
            adjustment=adjustment,
            asof=asof,
            batch_size=size,
        )

    def discover_active_months(
        self,
        *,
        symbol: str,
        start_date: datetime.date,
        end_utc: datetime.datetime,
        feed: DataFeed,
        adjustment: Adjustment,
        asof: str | None = _UNSET,
    ) -> list[tuple[int, int]]:
        """Discover all (year, month) pairs with data since start_date in 1 API call."""
        return _discover_active_months(
            fetch_fn=self._fetch_bars,
            symbol=symbol,
            start_date=start_date,
            end_utc=end_utc,
            feed=feed,
            adjustment=adjustment,
            asof=asof,
        )

    def _fetch_month_bars(
        self,
        *,
        symbol: str,
        month_start: datetime.datetime,
        month_end: datetime.datetime,
        fetch_end: datetime.datetime,
        timeframe: TimeFrame,
        feed_enum: DataFeed,
        adj_enum: Adjustment,
        effective_asof: str | None,
    ) -> pd.DataFrame:
        """Fetch a month's bars enforcing half-open ``[month_start, month_end)`` semantics.

        Alpaca's ``StockBarsRequest`` treats ``end`` as inclusive, so when fetching through
        ``month_end`` we request ``month_end - 1µs`` and filter the returned DataFrame to
        ``[month_start, month_end)`` so exact boundary bars never leak across adjacent months.
        """
        request_end = (
            month_end - datetime.timedelta(microseconds=1)
            if fetch_end >= month_end
            else fetch_end
        )
        remote_df = self._fetch_bars(
            symbol=symbol,
            start=month_start,
            end=request_end,
            timeframe=timeframe,
            feed=feed_enum,
            adjustment=adj_enum,
            asof=effective_asof,
        )
        return filter_bars_to_window(remote_df, month_start, month_end)

    def _download_and_index_month(
        self,
        *,
        symbol: str,
        tf: TimeFrame,
        tf_str: str,
        year: int,
        month: int,
        month_start: datetime.datetime,
        month_end: datetime.datetime,
        fetch_end: datetime.datetime,
        canonical_path: Path,
        existing_files: list[Path],
        feed_enum: DataFeed,
        adj_enum: Adjustment,
        effective_asof: str | None,
    ) -> bool:
        """Fetch a month's bars, atomically persist parquet, remove stale copies, and upsert bar_index."""
        remote_df = self._fetch_month_bars(
            symbol=symbol,
            month_start=month_start,
            month_end=month_end,
            fetch_end=fetch_end,
            timeframe=tf,
            feed_enum=feed_enum,
            adj_enum=adj_enum,
            effective_asof=effective_asof,
        )
        if remote_df.empty:
            return False
        _write_parquet_atomic(remote_df, canonical_path)
        for old_path in existing_files:
            if old_path != canonical_path:
                old_path.unlink(missing_ok=True)
        ts_now = self._local_now_fn()
        self._bar_index_repo.upsert_audited(
            symbol=symbol,
            timeframe=tf_str,
            year=year,
            month=month,
            started_at=_to_naive_utc(month_start),
            ended_at=_to_naive_utc(month_end),
            file_path=str(canonical_path),
            checked_at=ts_now,
            audited_at=ts_now,
        )
        return True

    def audit_symbol(
        self,
        symbol: str,
        *,
        timeframe: str | TimeFrame | None = None,
        feed: str | DataFeed | None = None,
        adjustment: str | Adjustment | None = None,
        asof: str | None = _UNSET,
        start_date: datetime.date | None = None,
        audit_every_n: int | None = None,
        full_audit: bool = False,
        precomputed_active_months: list[tuple[int, int]] | None = None,
        symbol_status: str | None = None,
    ) -> SymbolAuditResult:
        tf = parse_timeframe(timeframe if timeframe is not None else self._cfg.timeframe)
        tf_str = str(tf)
        feed_enum = parse_feed(feed if feed is not None else self._cfg.feed)
        adj_enum = parse_adjustment(
            adjustment if adjustment is not None else self._cfg.adjustment
        )
        effective_asof = self._cfg.asof if asof is _UNSET else parse_asof(asof)
        start_d = start_date if start_date is not None else self._cfg.start_date
        every_n = audit_every_n if audit_every_n is not None else self._cfg.audit_every_n

        now_utc = self._now_fn()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=datetime.timezone.utc)
        end_cap_utc = now_utc - datetime.timedelta(minutes=self._cfg.sip_delay_minutes)
        current_ym = (now_utc.year, now_utc.month)

        result = SymbolAuditResult(symbol=symbol, timeframe=tf_str)

        # 4.1 Ensure symbol/timeframe directory exists
        symbol_tf_dir = self._root_directory / symbol / tf_str
        symbol_tf_dir.mkdir(parents=True, exist_ok=True)

        # Scan existing parquet files and preload bar_index records
        existing_by_ym = scan_existing_month_files(symbol_tf_dir)
        last_existing_ym = max(existing_by_ym.keys()) if existing_by_ym else None
        indexed = self._bar_index_repo.get_by_symbol(symbol, tf_str)

        # 4.2 Discover oldest month & all active months
        if precomputed_active_months is not None and (
            len(precomputed_active_months) > 0 or symbol_status == "inactive"
        ):
            active_months = list(precomputed_active_months)
        else:
            active_months = self.discover_active_months(
                symbol=symbol,
                start_date=start_d,
                end_utc=end_cap_utc,
                feed=feed_enum,
                adjustment=adj_enum,
                asof=effective_asof,
            )
        if not active_months:
            logger.info("No Alpaca bars found for {} since {}; skipping", symbol, start_d)
            result.skipped_no_data = True
            if self._state_repo is not None:
                ts_now = self._local_now_fn()
                self._state_repo.upsert(
                    symbol=symbol,
                    timeframe=tf_str,
                    last_checked_at=ts_now,
                    has_no_data=True,
                    is_inactive_complete=(symbol_status == "inactive"),
                )
            return result

        oldest_ym = active_months[0]
        check_counter = 0
        audit_next_unaudited = False
        skipped_empty_remote = 0

        for year, month in active_months:
            month_start, month_end = month_bounds_utc(year, month)
            fetch_end = min(month_end, end_cap_utc)
            if fetch_end <= month_start:
                continue

            canonical_path = symbol_tf_dir / canonical_filename(year, month)
            existing_files = existing_by_ym.get((year, month), [])
            is_current_month = (year, month) == current_ym
            is_last_existing = (
                last_existing_ym is not None
                and (year, month) == last_existing_ym
                and not is_current_month
            )

            # 4.6 Current month OR 4.5 Last existing file in folder -> re-download & replace
            # 4.3 Canonical file missing locally -> download & save
            if is_current_month or is_last_existing or not canonical_path.is_file():
                downloaded = self._download_and_index_month(
                    symbol=symbol,
                    tf=tf,
                    tf_str=tf_str,
                    year=year,
                    month=month,
                    month_start=month_start,
                    month_end=month_end,
                    fetch_end=fetch_end,
                    canonical_path=canonical_path,
                    existing_files=existing_files,
                    feed_enum=feed_enum,
                    adj_enum=adj_enum,
                    effective_asof=effective_asof,
                )
                if not downloaded:
                    skipped_empty_remote += 1
                    continue
                result.downloaded += 1
                continue

            # 4.4 Canonical file exists locally -> full audit OR progressive 4-count rule
            rec = indexed.get((year, month))
            if not full_audit and rec is not None and rec.is_audited:
                check_counter += 1
                if every_n > 0 and check_counter % every_n == 0:
                    audit_next_unaudited = True
                result.skipped_already_audited += 1
                continue

            check_counter += 1
            hit_interval = every_n > 0 and (check_counter % every_n == 0)
            should_audit = (
                full_audit
                or (year, month) == oldest_ym
                or audit_next_unaudited
                or hit_interval
            )

            if should_audit:
                remote_df = self._fetch_month_bars(
                    symbol=symbol,
                    month_start=month_start,
                    month_end=month_end,
                    fetch_end=fetch_end,
                    timeframe=tf,
                    feed_enum=feed_enum,
                    adj_enum=adj_enum,
                    effective_asof=effective_asof,
                )
                if remote_df.empty:
                    skipped_empty_remote += 1
                    continue
                local_df = pd.read_parquet(canonical_path)
                is_match, reason = bars_match_first_and_last(local_df, remote_df)
                if not is_match:
                    logger.warning(
                        "Audit mismatch for {} {} {:04d}-{:02d} ({}); replacing local file",
                        symbol,
                        tf_str,
                        year,
                        month,
                        reason,
                    )
                    _write_parquet_atomic(remote_df, canonical_path)
                    result.replaced_on_mismatch += 1
                ts_now = self._local_now_fn()
                self._bar_index_repo.upsert_audited(
                    symbol=symbol,
                    timeframe=tf_str,
                    year=year,
                    month=month,
                    started_at=_to_naive_utc(month_start),
                    ended_at=_to_naive_utc(month_end),
                    file_path=str(canonical_path),
                    checked_at=ts_now,
                    audited_at=ts_now,
                )
                result.audited += 1
                audit_next_unaudited = False
            else:
                ts_now = self._local_now_fn()
                self._bar_index_repo.upsert_checked(
                    symbol=symbol,
                    timeframe=tf_str,
                    year=year,
                    month=month,
                    started_at=_to_naive_utc(month_start),
                    ended_at=_to_naive_utc(month_end),
                    file_path=str(canonical_path),
                    checked_at=ts_now,
                )
                result.checked += 1

        if self._state_repo is not None:
            ts_now = self._local_now_fn()
            all_months_audited = result.checked == 0 and skipped_empty_remote == 0
            inactive_done = (
                symbol_status == "inactive"
                and all_months_audited
                and current_ym not in active_months
            )
            self._state_repo.upsert(
                symbol=symbol,
                timeframe=tf_str,
                last_checked_at=ts_now,
                last_audited_at=ts_now if (result.audited > 0 or result.downloaded > 0) else None,
                has_no_data=False,
                is_inactive_complete=inactive_done,
            )

        return result

    def _resolve_target_symbols(
        self,
        *,
        symbols: Sequence[str] | None,
        exchanges: Sequence[str] | None,
        statuses: Sequence[str] | None,
        limit: int | None,
    ) -> tuple[list[str], dict[str, str]]:
        symbol_statuses: dict[str, str] = {}
        if symbols is not None:
            target_symbols = list(symbols)
        else:
            ex = list(exchanges) if exchanges is not None else self._cfg.exchanges
            st = list(statuses) if statuses is not None else self._cfg.statuses
            if hasattr(self._asset_repo, "get_symbol_statuses"):
                symbol_statuses = self._asset_repo.get_symbol_statuses(
                    exchanges=ex,
                    statuses=st,
                )
                target_symbols = list(symbol_statuses.keys())
            else:
                target_symbols = self._asset_repo.get_symbols(
                    exchanges=ex,
                    statuses=st,
                )
        if limit is not None:
            target_symbols = target_symbols[:limit]
        return target_symbols, symbol_statuses

    def run(
        self,
        *,
        symbols: Sequence[str] | None = None,
        exchanges: Sequence[str] | None = None,
        statuses: Sequence[str] | None = None,
        timeframe: str | TimeFrame | None = None,
        feed: str | DataFeed | None = None,
        adjustment: str | Adjustment | None = None,
        asof: str | None = _UNSET,
        start_date: datetime.date | None = None,
        audit_every_n: int | None = None,
        max_workers: int | None = None,
        freshness_hours: float | None = None,
        force: bool = False,
        full_audit: bool = False,
        limit: int | None = None,
    ) -> DataAuditSummary:
        effective_force = force or full_audit
        tf = parse_timeframe(timeframe if timeframe is not None else self._cfg.timeframe)
        tf_str = str(tf)
        feed_enum = parse_feed(feed if feed is not None else self._cfg.feed)
        adj_enum = parse_adjustment(
            adjustment if adjustment is not None else self._cfg.adjustment
        )
        effective_asof = self._cfg.asof if asof is _UNSET else parse_asof(asof)
        start_d = start_date if start_date is not None else self._cfg.start_date
        workers = max(1, max_workers if max_workers is not None else self._cfg.max_workers)
        fresh_h = freshness_hours if freshness_hours is not None else self._cfg.freshness_hours

        target_symbols, symbol_statuses = self._resolve_target_symbols(
            symbols=symbols,
            exchanges=exchanges,
            statuses=statuses,
            limit=limit,
        )

        summary = DataAuditSummary(
            timeframe=tf_str,
            symbols_total=len(target_symbols),
        )

        # Short-circuit inactive-complete and recently-checked symbols (0 API calls)
        states: dict[str, SymbolAuditState] = (
            self._state_repo.get_all(tf_str) if self._state_repo is not None else {}
        )
        now_naive = self._local_now_fn()
        fresh_cutoff = (
            now_naive - datetime.timedelta(hours=fresh_h) if fresh_h > 0 else None
        )

        pending_symbols: list[str] = []
        for sym in target_symbols:
            state = states.get(sym)
            if not effective_force and state is not None:
                if state.is_inactive_complete:
                    summary.symbols_skipped_inactive_complete += 1
                    continue
                if (
                    fresh_cutoff is not None
                    and state.last_checked_at is not None
                    and state.last_checked_at >= fresh_cutoff
                ):
                    summary.symbols_skipped_fresh += 1
                    continue
            pending_symbols.append(sym)

        logger.info(
            "Starting data audit/update (full_audit={}): total={}, pending={}, skipped_fresh={}, skipped_inactive_complete={} (timeframe={}, workers={})",
            full_audit,
            len(target_symbols),
            len(pending_symbols),
            summary.symbols_skipped_fresh,
            summary.symbols_skipped_inactive_complete,
            tf_str,
            workers,
        )
        if not pending_symbols:
            return summary

        # Batched discovery (100 symbols per API call instead of 1 per symbol)
        now_utc = self._now_fn()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=datetime.timezone.utc)
        end_cap_utc = now_utc - datetime.timedelta(minutes=self._cfg.sip_delay_minutes)

        precomputed_months: dict[str, list[tuple[int, int]]] = {}
        try:
            precomputed_months = self.discover_active_months_batch(
                symbols=pending_symbols,
                start_date=start_d,
                end_utc=end_cap_utc,
                feed=feed_enum,
                adjustment=adj_enum,
                asof=effective_asof,
            )
        except Exception as exc:
            logger.warning(
                "Batched monthly discovery failed ({}); falling back to per-symbol discovery",
                exc,
            )

        def _process_one(sym: str) -> SymbolAuditResult:
            return self.audit_symbol(
                sym,
                timeframe=tf,
                feed=feed_enum,
                adjustment=adj_enum,
                asof=effective_asof,
                start_date=start_d,
                audit_every_n=audit_every_n,
                full_audit=full_audit,
                precomputed_active_months=precomputed_months.get(sym),
                symbol_status=symbol_statuses.get(sym),
            )

        def _record_result(idx: int, sym: str, sym_res: SymbolAuditResult) -> None:
            if sym_res.skipped_no_data:
                summary.symbols_skipped_no_data += 1
            else:
                summary.symbols_processed += 1
            summary.files_checked += sym_res.checked
            summary.files_audited += sym_res.audited
            summary.files_skipped_already_audited += sym_res.skipped_already_audited
            summary.files_downloaded += sym_res.downloaded
            summary.files_replaced_on_mismatch += sym_res.replaced_on_mismatch
            logger.info(
                "[{}/{}] {} done: downloaded={}, audited={}, checked={}, skipped_audited={}, replaced={}",
                idx,
                len(pending_symbols),
                sym,
                sym_res.downloaded,
                sym_res.audited,
                sym_res.checked,
                sym_res.skipped_already_audited,
                sym_res.replaced_on_mismatch,
            )

        if workers == 1 or len(pending_symbols) <= 1:
            for idx, sym in enumerate(pending_symbols, start=1):
                try:
                    _record_result(idx, sym, _process_one(sym))
                except Exception as exc:
                    logger.error(
                        "[{}/{}] Failed auditing {}: {}",
                        idx,
                        len(pending_symbols),
                        sym,
                        exc,
                    )
                    summary.symbols_failed += 1
                    summary.failed_symbols.append(sym)
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool_exec:
                future_to_sym = {
                    pool_exec.submit(_process_one, sym): sym for sym in pending_symbols
                }
                completed = 0
                for fut in concurrent.futures.as_completed(future_to_sym):
                    completed += 1
                    sym = future_to_sym[fut]
                    try:
                        _record_result(completed, sym, fut.result())
                    except Exception as exc:
                        logger.error(
                            "[{}/{}] Failed auditing {}: {}",
                            completed,
                            len(pending_symbols),
                            sym,
                            exc,
                        )
                        summary.symbols_failed += 1
                        summary.failed_symbols.append(sym)

        return summary

    def audit_target_months(
        self,
        target_months: Mapping[str, Collection[tuple[int, int]]],
        *,
        timeframe: str | TimeFrame | None = None,
        feed: str | DataFeed | None = None,
        adjustment: str | Adjustment | None = None,
        asof: str | None = _UNSET,
        max_workers: int | None = None,
    ) -> DataAuditSummary:
        """Audit/re-download only the exact targeted (symbol, year, month) pairs.

        Bypasses symbol-level freshness_hours and is_inactive_complete checks, as well as
        month-level is_audited and audit_every_n skips, while preserving half-open
        ``[month_start, month_end)`` boundary semantics and leaving unrelated healthy
        months and ``symbol_audit_state`` untouched.
        """
        tf = parse_timeframe(timeframe if timeframe is not None else self._cfg.timeframe)
        tf_str = str(tf)
        feed_enum = parse_feed(feed if feed is not None else self._cfg.feed)
        adj_enum = parse_adjustment(
            adjustment if adjustment is not None else self._cfg.adjustment
        )
        effective_asof = self._cfg.asof if asof is _UNSET else parse_asof(asof)
        workers = max(1, max_workers if max_workers is not None else self._cfg.max_workers)

        normalized: dict[str, list[tuple[int, int]]] = {}
        for sym, yms in target_months.items():
            unique_yms = sorted(set(yms))
            if unique_yms:
                normalized[sym] = unique_yms

        target_symbols = sorted(normalized.keys())
        summary = DataAuditSummary(
            timeframe=tf_str,
            symbols_total=len(target_symbols),
        )
        if not target_symbols:
            return summary

        now_utc = self._now_fn()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=datetime.timezone.utc)
        end_cap_utc = now_utc - datetime.timedelta(minutes=self._cfg.sip_delay_minutes)

        total_months = sum(len(v) for v in normalized.values())
        logger.info(
            "Starting targeted month audit: timeframe={}, symbols={}, months={}, workers={}",
            tf_str,
            len(target_symbols),
            total_months,
            workers,
        )

        def _audit_symbol_months(sym: str) -> SymbolAuditResult:
            sym_res = SymbolAuditResult(symbol=sym, timeframe=tf_str)
            symbol_tf_dir = self._root_directory / sym / tf_str
            symbol_tf_dir.mkdir(parents=True, exist_ok=True)
            existing_by_ym = scan_existing_month_files(symbol_tf_dir)

            for year, month in normalized[sym]:
                month_start, month_end = month_bounds_utc(year, month)
                fetch_end = min(month_end, end_cap_utc)
                if fetch_end <= month_start:
                    continue

                canonical_path = symbol_tf_dir / canonical_filename(year, month)
                existing_files = existing_by_ym.get((year, month), [])
                if not canonical_path.is_file():
                    downloaded = self._download_and_index_month(
                        symbol=sym,
                        tf=tf,
                        tf_str=tf_str,
                        year=year,
                        month=month,
                        month_start=month_start,
                        month_end=month_end,
                        fetch_end=fetch_end,
                        canonical_path=canonical_path,
                        existing_files=existing_files,
                        feed_enum=feed_enum,
                        adj_enum=adj_enum,
                        effective_asof=effective_asof,
                    )
                    if downloaded:
                        sym_res.downloaded += 1
                    else:
                        logger.warning(
                            "Targeted audit returned empty bars for missing raw {} {} {:04d}-{:02d}",
                            sym,
                            tf_str,
                            year,
                            month,
                        )
                    continue

                remote_df = self._fetch_month_bars(
                    symbol=sym,
                    month_start=month_start,
                    month_end=month_end,
                    fetch_end=fetch_end,
                    timeframe=tf,
                    feed_enum=feed_enum,
                    adj_enum=adj_enum,
                    effective_asof=effective_asof,
                )
                if remote_df.empty:
                    logger.warning(
                        "Targeted audit returned empty bars for {} {} {:04d}-{:02d}; keeping existing local file",
                        sym,
                        tf_str,
                        year,
                        month,
                    )
                    continue

                local_df = pd.read_parquet(canonical_path)
                is_match, reason = bars_match_first_and_last(local_df, remote_df)
                if not is_match:
                    logger.warning(
                        "Targeted audit mismatch for {} {} {:04d}-{:02d} ({}); replacing local file",
                        sym,
                        tf_str,
                        year,
                        month,
                        reason,
                    )
                    _write_parquet_atomic(remote_df, canonical_path)
                    sym_res.replaced_on_mismatch += 1

                ts_now = self._local_now_fn()
                self._bar_index_repo.upsert_audited(
                    symbol=sym,
                    timeframe=tf_str,
                    year=year,
                    month=month,
                    started_at=_to_naive_utc(month_start),
                    ended_at=_to_naive_utc(month_end),
                    file_path=str(canonical_path),
                    checked_at=ts_now,
                    audited_at=ts_now,
                )
                sym_res.audited += 1

            return sym_res

        def _record(idx: int, sym: str, sym_res: SymbolAuditResult) -> None:
            summary.symbols_processed += 1
            summary.files_audited += sym_res.audited
            summary.files_downloaded += sym_res.downloaded
            summary.files_replaced_on_mismatch += sym_res.replaced_on_mismatch
            logger.info(
                "[{}/{}] {} targeted audit done: downloaded={}, audited={}, replaced={}",
                idx,
                len(target_symbols),
                sym,
                sym_res.downloaded,
                sym_res.audited,
                sym_res.replaced_on_mismatch,
            )

        if workers == 1 or len(target_symbols) <= 1:
            for idx, sym in enumerate(target_symbols, start=1):
                try:
                    _record(idx, sym, _audit_symbol_months(sym))
                except Exception as exc:
                    logger.error(
                        "[{}/{}] Failed targeted audit for {}: {}",
                        idx,
                        len(target_symbols),
                        sym,
                        exc,
                    )
                    summary.symbols_failed += 1
                    summary.failed_symbols.append(sym)
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool_exec:
                future_to_sym = {
                    pool_exec.submit(_audit_symbol_months, sym): sym
                    for sym in target_symbols
                }
                completed = 0
                for fut in concurrent.futures.as_completed(future_to_sym):
                    completed += 1
                    sym = future_to_sym[fut]
                    try:
                        _record(completed, sym, fut.result())
                    except Exception as exc:
                        logger.error(
                            "[{}/{}] Failed targeted audit for {}: {}",
                            completed,
                            len(target_symbols),
                            sym,
                            exc,
                        )
                        summary.symbols_failed += 1
                        summary.failed_symbols.append(sym)

        return summary
