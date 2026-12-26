from __future__ import annotations

import argparse
import datetime
import math
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pandas as pd
from alpaca.data.enums import Adjustment, DataFeed
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
from loguru import logger

from config import (
    ALPACA_CONFIG,
    DATA_AUDIT_CONFIG,
    MARKET_DATA_CONFIG,
    POSTGRES_CONFIG,
)
from market_data.asset.repository import AssetRepository
from market_data.data.repository import BarIndexRepository
from market_data.db import DatabasePool, init_schema
from market_data.schemas import DataAuditSummary, SymbolAuditResult
from schemas import DataAuditConfig

_FILENAME_YM_RE = re.compile(r"^(\d{4})-(\d{2})-\d{2}_\d{2}:\d{2}:\d{2}\|.*\.parquet$")
_TIMEFRAME_RE = re.compile(r"^(\d+)\s*([a-zA-Z]+)$")
_UNIT_MAP: dict[str, Any] = {
    "min": TimeFrameUnit.Minute,
    "minute": TimeFrameUnit.Minute,
    "minutes": TimeFrameUnit.Minute,
    "hour": TimeFrameUnit.Hour,
    "hours": TimeFrameUnit.Hour,
    "hr": TimeFrameUnit.Hour,
    "day": TimeFrameUnit.Day,
    "days": TimeFrameUnit.Day,
    "week": TimeFrameUnit.Week,
    "weeks": TimeFrameUnit.Week,
    "month": TimeFrameUnit.Month,
    "months": TimeFrameUnit.Month,
}


def parse_timeframe(value: str | TimeFrame) -> TimeFrame:
    if isinstance(value, TimeFrame):
        return value
    m = _TIMEFRAME_RE.match(value.strip())
    if not m:
        raise ValueError(f"Unsupported timeframe string: {value!r}")
    amount = int(m.group(1))
    unit_key = m.group(2).lower()
    unit = _UNIT_MAP.get(unit_key)
    if unit is None:
        raise ValueError(f"Unsupported timeframe unit: {m.group(2)!r}")
    return TimeFrame(amount, unit)


def parse_feed(value: str | DataFeed) -> DataFeed:
    if isinstance(value, DataFeed):
        return value
    return DataFeed(value.lower())


def parse_adjustment(value: str | Adjustment) -> Adjustment:
    if isinstance(value, Adjustment):
        return value
    return Adjustment(value.lower())


def month_bounds_utc(year: int, month: int) -> tuple[datetime.datetime, datetime.datetime]:
    start = datetime.datetime(year, month, 1, tzinfo=datetime.timezone.utc)
    if month == 12:
        end = datetime.datetime(year + 1, 1, 1, tzinfo=datetime.timezone.utc)
    else:
        end = datetime.datetime(year, month + 1, 1, tzinfo=datetime.timezone.utc)
    return start, end


def canonical_filename(year: int, month: int) -> str:
    start, end = month_bounds_utc(year, month)
    s_str = start.replace(tzinfo=None).isoformat(sep="_", timespec="seconds")
    e_str = end.replace(tzinfo=None).isoformat(sep="_", timespec="seconds")
    return f"{s_str}|{e_str}.parquet"


def scan_existing_month_files(symbol_tf_dir: Path) -> dict[tuple[int, int], list[Path]]:
    """Scan a symbol/timeframe directory and group parquet files by (year, month)."""
    by_ym: dict[tuple[int, int], list[Path]] = {}
    if not symbol_tf_dir.is_dir():
        return by_ym
    for entry in symbol_tf_dir.iterdir():
        if not entry.is_file():
            continue
        m = _FILENAME_YM_RE.match(entry.name)
        if not m:
            continue
        ym = (int(m.group(1)), int(m.group(2)))
        by_ym.setdefault(ym, []).append(entry)
    return by_ym


def normalize_bars_df(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    out = df.reset_index() if "timestamp" not in df.columns else df.copy()
    ts = pd.to_datetime(out["timestamp"])
    if ts.dt.tz is not None:
        ts = ts.dt.tz_convert("UTC").dt.tz_localize(None)
    out["timestamp"] = ts
    return out.sort_values("timestamp").reset_index(drop=True)


def _values_equal(a: Any, b: Any) -> bool:
    if pd.isna(a) and pd.isna(b):
        return True
    if pd.isna(a) or pd.isna(b):
        return False
    if isinstance(a, (pd.Timestamp, datetime.datetime)) or isinstance(
        b, (pd.Timestamp, datetime.datetime)
    ):
        return pd.Timestamp(a) == pd.Timestamp(b)
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-9)
    return bool(a == b)


def bars_match_first_and_last(
    local_df: pd.DataFrame,
    remote_df: pd.DataFrame,
) -> tuple[bool, str]:
    """Compare row count and all fields of the first and last bars."""
    local = normalize_bars_df(local_df)
    remote = normalize_bars_df(remote_df)

    if local.empty and remote.empty:
        return True, ""
    if local.empty or remote.empty:
        return False, f"empty mismatch: local={len(local)}, remote={len(remote)}"
    if len(local) != len(remote):
        return False, f"row count mismatch: local={len(local)}, remote={len(remote)}"

    common_cols = [c for c in remote.columns if c in local.columns]
    if "timestamp" not in common_cols:
        return False, "missing 'timestamp' column in local or remote data"

    for label, idx in (("first", 0), ("last", -1)):
        local_row = local.iloc[idx]
        remote_row = remote.iloc[idx]
        for col in common_cols:
            lv = local_row[col]
            rv = remote_row[col]
            if not _values_equal(lv, rv):
                return (
                    False,
                    f"{label} bar '{col}' mismatch: local={lv!r} vs remote={rv!r}",
                )

    return True, ""


def _write_parquet_atomic(df: pd.DataFrame, target_path: Path) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".bar_",
        suffix=".parquet.tmp",
        dir=str(target_path.parent),
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        df.to_parquet(
            path=tmp_path,
            engine="pyarrow",
            compression="snappy",
            index=False,
        )
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


class AlpacaRateLimiter:
    """Adaptive token-bucket + Alpaca X-RateLimit-* header pacer.

    - Token bucket eliminates wasted sleep when HTTP round-trip latency already
      consumes the refill interval, achieving ~95% of plan throughput smoothly.
    - Response hook inspects live ``X-RateLimit-Remaining`` and ``X-RateLimit-Reset``
      headers on every HTTP call (including internal alpaca-py pagination pages)
      and sleeps until reset when remaining quota drops to ``safety_buffer``.
    """

    def __init__(
        self,
        *,
        requests_per_minute: int = 190,
        burst: int = 10,
        safety_buffer: int = 5,
        monotonic_fn: Callable[[], float] = time.monotonic,
        wall_time_fn: Callable[[], float] = time.time,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._rate = max(requests_per_minute, 1) / 60.0  # tokens per second
        self._capacity = float(max(burst, 1))
        self._tokens = self._capacity
        self._safety_buffer = max(safety_buffer, 0)
        self._monotonic = monotonic_fn
        self._wall_time = wall_time_fn
        self._sleep = sleep_fn
        self._last_refill = self._monotonic()
        self._lock = threading.Lock()
        self._detected_limit: int | None = None

    def acquire(self, tokens: float = 1.0) -> float:
        """Acquire token(s), sleeping only the exact time needed if bucket is empty."""
        total_slept = 0.0
        while True:
            with self._lock:
                now = self._monotonic()
                elapsed = max(0.0, now - self._last_refill)
                self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)
                self._last_refill = now

                if self._tokens >= tokens:
                    self._tokens -= tokens
                    return total_slept

                wait_seconds = (tokens - self._tokens) / self._rate

            self._sleep(wait_seconds)
            total_slept += wait_seconds

    def on_response(self, response: Any, *_args: Any, **_kwargs: Any) -> Any:
        """requests.Session response hook for Alpaca X-RateLimit-* headers."""
        headers = getattr(response, "headers", None)
        if not headers:
            return response

        limit_raw = headers.get("X-RateLimit-Limit") or headers.get("x-ratelimit-limit")
        rem_raw = headers.get("X-RateLimit-Remaining") or headers.get(
            "x-ratelimit-remaining"
        )
        reset_raw = headers.get("X-RateLimit-Reset") or headers.get("x-ratelimit-reset")

        if limit_raw is not None:
            try:
                limit_val = int(limit_raw)
                if self._detected_limit != limit_val:
                    self._detected_limit = limit_val
                    logger.info("Detected Alpaca X-RateLimit-Limit={}/min", limit_val)
            except ValueError:
                pass

        if rem_raw is None:
            return response

        try:
            remaining = int(rem_raw)
        except ValueError:
            return response

        if remaining <= self._safety_buffer:
            wait_s = 1.0
            if reset_raw is not None:
                try:
                    reset_ts = float(reset_raw)
                    wait_s = max(0.1, reset_ts - self._wall_time() + 0.15)
                except ValueError:
                    pass
            logger.warning(
                "Alpaca X-RateLimit-Remaining={} (<= buffer {}); sleeping {:.2f}s until reset",
                remaining,
                self._safety_buffer,
                wait_s,
            )
            self._sleep(wait_s)
            with self._lock:
                self._tokens = self._capacity
                self._last_refill = self._monotonic()

        return response

    def attach_to_session(self, session: Any) -> None:
        """Attach the X-RateLimit-* response hook to an alpaca-py requests.Session."""
        hooks = getattr(session, "hooks", None)
        if not isinstance(hooks, dict):
            return
        resp_hooks = hooks.setdefault("response", [])
        if self.on_response not in resp_hooks:
            resp_hooks.append(self.on_response)


def _to_naive_utc(dt: datetime.datetime) -> datetime.datetime:
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        return dt
    return dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)


class BarDataAuditor:
    """Audits and updates monthly parquet bar files against Alpaca and Postgres bar_index."""

    def __init__(
        self,
        *,
        client: StockHistoricalDataClient,
        root_directory: Path,
        asset_repository: AssetRepository,
        bar_index_repository: BarIndexRepository,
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
        self._cfg = audit_config
        self._now_fn = now_fn or (lambda: datetime.datetime.now(datetime.timezone.utc))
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
        symbol: str,
        start: datetime.datetime,
        end: datetime.datetime | None,
        timeframe: TimeFrame,
        feed: DataFeed,
        adjustment: Adjustment,
        limit: int | None = None,
    ) -> pd.DataFrame:
        last_exc: Exception | None = None
        for attempt in range(1, self._max_retries + 1):
            self._rate_limiter.acquire()
            try:
                req = StockBarsRequest(
                    symbol_or_symbols=symbol,
                    timeframe=timeframe,
                    start=start,
                    end=end,
                    feed=feed,
                    adjustment=adjustment,
                    limit=limit,
                )
                bar_set = self._client.get_stock_bars(req)
                raw_df = getattr(bar_set, "df", None)
                df = raw_df if isinstance(raw_df, pd.DataFrame) else pd.DataFrame()
                if df.empty:
                    return df
                return normalize_bars_df(df)
            except Exception as exc:
                last_exc = exc
                if attempt < self._max_retries:
                    status_code = getattr(exc, "status_code", None)
                    is_429 = status_code == 429 or "429" in str(exc)
                    backoff = (
                        min(5.0 * attempt, 60.0)
                        if is_429
                        else min(2.0 ** attempt, 10.0)
                    )
                    logger.warning(
                        "Alpaca fetch failed for {} (attempt {}/{}, status={}): {}. Retrying in {:.1f}s",
                        symbol,
                        attempt,
                        self._max_retries,
                        status_code,
                        exc,
                        backoff,
                    )
                    self._sleep_fn(backoff)
        assert last_exc is not None
        raise last_exc

    def discover_active_months(
        self,
        *,
        symbol: str,
        start_date: datetime.date,
        end_utc: datetime.datetime,
        feed: DataFeed,
        adjustment: Adjustment,
    ) -> list[tuple[int, int]]:
        """Discover all (year, month) pairs with data since start_date in 1 API call."""
        start_dt = datetime.datetime(
            start_date.year, start_date.month, start_date.day, tzinfo=datetime.timezone.utc
        )
        monthly_df = self._fetch_bars(
            symbol=symbol,
            start=start_dt,
            end=end_utc,
            timeframe=TimeFrame(1, TimeFrameUnit.Month),  # type: ignore[arg-type]
            feed=feed,
            adjustment=adjustment,
        )
        if not monthly_df.empty:
            months = sorted(
                {(int(ts.year), int(ts.month)) for ts in monthly_df["timestamp"]}
            )
            return months

        # Fallback: check if any daily bar exists (e.g., brand-new IPO in current month)
        day_df = self._fetch_bars(
            symbol=symbol,
            start=start_dt,
            end=end_utc,
            timeframe=TimeFrame(1, TimeFrameUnit.Day),  # type: ignore[arg-type]
            feed=feed,
            adjustment=adjustment,
            limit=1,
        )
        if day_df.empty:
            return []
        first_ts = pd.Timestamp(day_df.iloc[0]["timestamp"])
        return [(int(first_ts.year), int(first_ts.month))]

    def audit_symbol(
        self,
        symbol: str,
        *,
        timeframe: str | TimeFrame | None = None,
        feed: str | DataFeed | None = None,
        adjustment: str | Adjustment | None = None,
        start_date: datetime.date | None = None,
        audit_every_n: int | None = None,
    ) -> SymbolAuditResult:
        tf = parse_timeframe(timeframe if timeframe is not None else self._cfg.timeframe)
        tf_str = str(tf)
        feed_enum = parse_feed(feed if feed is not None else self._cfg.feed)
        adj_enum = parse_adjustment(
            adjustment if adjustment is not None else self._cfg.adjustment
        )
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
        active_months = self.discover_active_months(
            symbol=symbol,
            start_date=start_d,
            end_utc=end_cap_utc,
            feed=feed_enum,
            adjustment=adj_enum,
        )
        if not active_months:
            logger.info("No Alpaca bars found for {} since {}; skipping", symbol, start_d)
            result.skipped_no_data = True
            return result

        oldest_ym = active_months[0]
        check_counter = 0
        audit_next_unaudited = False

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
            if is_current_month or is_last_existing:
                remote_df = self._fetch_bars(
                    symbol=symbol,
                    start=month_start,
                    end=fetch_end,
                    timeframe=tf,
                    feed=feed_enum,
                    adjustment=adj_enum,
                )
                if remote_df.empty:
                    continue
                _write_parquet_atomic(remote_df, canonical_path)
                for old_path in existing_files:
                    if old_path != canonical_path:
                        old_path.unlink(missing_ok=True)
                ts_now = _to_naive_utc(self._now_fn())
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
                result.downloaded += 1
                continue

            # 4.3 Canonical file missing locally -> download & save
            if not canonical_path.is_file():
                remote_df = self._fetch_bars(
                    symbol=symbol,
                    start=month_start,
                    end=fetch_end,
                    timeframe=tf,
                    feed=feed_enum,
                    adjustment=adj_enum,
                )
                if remote_df.empty:
                    continue
                _write_parquet_atomic(remote_df, canonical_path)
                for old_path in existing_files:
                    if old_path != canonical_path:
                        old_path.unlink(missing_ok=True)
                ts_now = _to_naive_utc(self._now_fn())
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
                result.downloaded += 1
                continue

            # 4.4 Canonical file exists locally -> progressive 4-count rule
            rec = indexed.get((year, month))
            if rec is not None and rec.is_audited:
                check_counter += 1
                if every_n > 0 and check_counter % every_n == 0:
                    audit_next_unaudited = True
                result.skipped_already_audited += 1
                continue

            check_counter += 1
            hit_interval = every_n > 0 and (check_counter % every_n == 0)
            should_audit = (
                (year, month) == oldest_ym or audit_next_unaudited or hit_interval
            )

            if should_audit:
                remote_df = self._fetch_bars(
                    symbol=symbol,
                    start=month_start,
                    end=fetch_end,
                    timeframe=tf,
                    feed=feed_enum,
                    adjustment=adj_enum,
                )
                if remote_df.empty:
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
                ts_now = _to_naive_utc(self._now_fn())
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
                ts_now = _to_naive_utc(self._now_fn())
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

        return result

    def run(
        self,
        *,
        symbols: Sequence[str] | None = None,
        exchanges: Sequence[str] | None = None,
        statuses: Sequence[str] | None = None,
        timeframe: str | TimeFrame | None = None,
        feed: str | DataFeed | None = None,
        adjustment: str | Adjustment | None = None,
        start_date: datetime.date | None = None,
        audit_every_n: int | None = None,
        limit: int | None = None,
    ) -> DataAuditSummary:
        tf = parse_timeframe(timeframe if timeframe is not None else self._cfg.timeframe)
        tf_str = str(tf)

        if symbols is not None:
            target_symbols = list(symbols)
        else:
            ex = list(exchanges) if exchanges is not None else self._cfg.exchanges
            st = list(statuses) if statuses is not None else self._cfg.statuses
            target_symbols = self._asset_repo.get_symbols(
                exchanges=ex,
                statuses=st,
            )

        if limit is not None:
            target_symbols = target_symbols[:limit]

        summary = DataAuditSummary(
            timeframe=tf_str,
            symbols_total=len(target_symbols),
        )
        logger.info(
            "Starting data audit/update for {} symbols (timeframe={})",
            len(target_symbols),
            tf_str,
        )

        for idx, sym in enumerate(target_symbols, start=1):
            try:
                sym_res = self.audit_symbol(
                    sym,
                    timeframe=tf,
                    feed=feed,
                    adjustment=adjustment,
                    start_date=start_date,
                    audit_every_n=audit_every_n,
                )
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
                    len(target_symbols),
                    sym,
                    sym_res.downloaded,
                    sym_res.audited,
                    sym_res.checked,
                    sym_res.skipped_already_audited,
                    sym_res.replaced_on_mismatch,
                )
            except Exception as exc:
                logger.error(
                    "[{}/{}] Failed auditing {}: {}",
                    idx,
                    len(target_symbols),
                    sym,
                    exc,
                )
                summary.symbols_failed += 1
                summary.failed_symbols.append(sym)

        return summary


def run_data_audit(
    *,
    db: DatabasePool | None = None,
    symbols: Sequence[str] | None = None,
    exchanges: Sequence[str] | None = None,
    statuses: Sequence[str] | None = None,
    timeframe: str | TimeFrame | None = None,
    feed: str | DataFeed | None = None,
    adjustment: str | Adjustment | None = None,
    start_date: datetime.date | None = None,
    audit_every_n: int | None = None,
    requests_per_minute: int | None = None,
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
        cfg = (
            DATA_AUDIT_CONFIG.model_copy(
                update={"requests_per_minute": requests_per_minute}
            )
            if requests_per_minute is not None
            else DATA_AUDIT_CONFIG
        )
        auditor = BarDataAuditor(
            client=client,
            root_directory=MARKET_DATA_CONFIG.root_directory,
            asset_repository=AssetRepository(pool),
            bar_index_repository=BarIndexRepository(pool),
            audit_config=cfg,
        )
        return auditor.run(
            symbols=symbols,
            exchanges=exchanges,
            statuses=statuses,
            timeframe=timeframe,
            feed=feed,
            adjustment=adjustment,
            start_date=start_date,
            audit_every_n=audit_every_n,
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
        "--limit",
        type=int,
        help="Limit number of symbols processed (useful for smoke testing).",
    )
    args = parser.parse_args(argv)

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
        start_date=start_d,
        audit_every_n=args.audit_every_n,
        requests_per_minute=args.requests_per_minute,
        limit=args.limit,
    )
    print(summary.model_dump_json(indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
