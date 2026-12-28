from __future__ import annotations

import argparse
import concurrent.futures
import datetime
import math
import os
import re
import subprocess
import sys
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
from market_data.data.repository import BarIndexRepository, SymbolAuditStateRepository
from market_data.db import DatabasePool, init_schema
from market_data.schemas import DataAuditSummary, SymbolAuditResult, SymbolAuditState
from schemas import DataAuditConfig

_FILENAME_YM_RE = re.compile(r"^(\d{4})-(\d{2})-\d{2}_\d{2}:\d{2}:\d{2}\|.*\.parquet$")
_TIMEFRAME_RE = re.compile(r"^(\d+)\s*([a-zA-Z]+)$")
_UNSET: Any = object()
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


def parse_asof(value: str | None) -> str | None:
    """Validate and normalize Alpaca's `asof` parameter ('-', 'YYYY-MM-DD', or None)."""
    if value is None:
        return None
    cleaned = value.strip()
    if cleaned == "" or cleaned.lower() == "none":
        return None
    if cleaned == "-":
        return "-"
    try:
        return datetime.date.fromisoformat(cleaned).isoformat()
    except ValueError as exc:
        raise ValueError(
            f"Invalid asof value {value!r}; expected '-', 'YYYY-MM-DD', or 'none'."
        ) from exc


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
        self._pause_until = 0.0
        self._lock = threading.Lock()
        self._detected_limit: int | None = None
        self._session_attached = False

    @property
    def session_attached(self) -> bool:
        return self._session_attached

    def acquire(self, tokens: float = 1.0) -> float:
        """Acquire token(s), respecting shared pause_until and token bucket rate."""
        total_slept = 0.0
        while True:
            with self._lock:
                now_wall = self._wall_time()
                if self._pause_until > now_wall:
                    wait_seconds = self._pause_until - now_wall
                else:
                    now = self._monotonic()
                    elapsed = max(0.0, now - self._last_refill)
                    self._tokens = min(
                        self._capacity, self._tokens + elapsed * self._rate
                    )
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
            # Alpaca uses a continuous GCRA/leaky-bucket limiter where X-RateLimit-Reset
            # is when the bucket is 100% full (~60s), NOT when the next token refills.
            # Sleep only enough to refill a healthy cushion (capped by reset_delta).
            cushion_wait = max(2.0, (self._safety_buffer * 2 + 5) / self._rate)
            wait_s = cushion_wait
            if reset_raw is not None:
                try:
                    reset_delta = float(reset_raw) - self._wall_time() + 0.15
                    if reset_delta > 0:
                        wait_s = min(cushion_wait, reset_delta)
                except ValueError:
                    pass

            now_wall = self._wall_time()
            target_until = now_wall + wait_s
            should_log = False
            with self._lock:
                if target_until > self._pause_until + 0.5:
                    self._pause_until = target_until
                    self._tokens = 0.0
                    self._last_refill = self._monotonic()
                    should_log = True

            if should_log:
                logger.warning(
                    "Alpaca X-RateLimit-Remaining={} (<= buffer {}); pausing all workers for {:.2f}s",
                    remaining,
                    self._safety_buffer,
                    wait_s,
                )

        return response

    def attach_to_session(self, session: Any) -> None:
        """Pace every outgoing HTTP request (including internal pagination) and read headers."""
        hooks = getattr(session, "hooks", None)
        if isinstance(hooks, dict):
            resp_hooks = hooks.setdefault("response", [])
            if self.on_response not in resp_hooks:
                resp_hooks.append(self.on_response)

        orig_send = getattr(session, "send", None)
        if callable(orig_send) and not getattr(orig_send, "_alpaca_paced", False):
            limiter = self

            def _paced_send(*args: Any, **kwargs: Any) -> Any:
                limiter.acquire()
                return orig_send(*args, **kwargs)

            setattr(_paced_send, "_alpaca_paced", True)
            session.send = _paced_send
            self._session_attached = True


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
        effective_asof = self._cfg.asof if asof is _UNSET else parse_asof(asof)
        last_exc: Exception | None = None
        sym_arg: str | list[str] = (
            symbol if isinstance(symbol, str) else list(symbol)
        )
        sym_label = (
            symbol
            if isinstance(symbol, str)
            else f"batch[{len(sym_arg)}:{sym_arg[0]}..{sym_arg[-1]}]"
            if sym_arg
            else "batch[0]"
        )
        for attempt in range(1, self._max_retries + 1):
            if not self._rate_limiter.session_attached:
                self._rate_limiter.acquire()
            try:
                req = StockBarsRequest(
                    symbol_or_symbols=sym_arg,
                    timeframe=timeframe,
                    start=start,
                    end=end,
                    feed=feed,
                    adjustment=adjustment,
                    asof=effective_asof,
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
                        sym_label,
                        attempt,
                        self._max_retries,
                        status_code,
                        exc,
                        backoff,
                    )
                    self._sleep_fn(backoff)
        assert last_exc is not None
        raise last_exc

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
        size = max(1, batch_size if batch_size is not None else self._cfg.discovery_batch_size)
        start_dt = datetime.datetime(
            start_date.year, start_date.month, start_date.day, tzinfo=datetime.timezone.utc
        )
        months_by_sym: dict[str, set[tuple[int, int]]] = {s: set() for s in symbols}

        sym_list = list(symbols)
        for i in range(0, len(sym_list), size):
            chunk = sym_list[i : i + size]
            monthly_df = self._fetch_bars(
                symbol=chunk,
                start=start_dt,
                end=end_utc,
                timeframe=TimeFrame(1, TimeFrameUnit.Month),  # type: ignore[arg-type]
                feed=feed,
                adjustment=adjustment,
                asof=asof,
            )
            if monthly_df.empty or "symbol" not in monthly_df.columns:
                continue
            for sym_val, ts_val in zip(monthly_df["symbol"], monthly_df["timestamp"]):
                s = str(sym_val)
                ts = pd.Timestamp(ts_val)
                if s in months_by_sym:
                    months_by_sym[s].add((int(ts.year), int(ts.month)))

        return {s: sorted(ms) for s, ms in months_by_sym.items()}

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
            asof=asof,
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
            asof=asof,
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
            if is_current_month or is_last_existing:
                remote_df = self._fetch_bars(
                    symbol=symbol,
                    start=month_start,
                    end=fetch_end,
                    timeframe=tf,
                    feed=feed_enum,
                    adjustment=adj_enum,
                    asof=effective_asof,
                )
                if remote_df.empty:
                    skipped_empty_remote += 1
                    continue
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
                    asof=effective_asof,
                )
                if remote_df.empty:
                    skipped_empty_remote += 1
                    continue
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
                remote_df = self._fetch_bars(
                    symbol=symbol,
                    start=month_start,
                    end=fetch_end,
                    timeframe=tf,
                    feed=feed_enum,
                    adjustment=adj_enum,
                    asof=effective_asof,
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


def launch_audit_background(
    extra_args: Sequence[str] = (),
    log_path: Path = Path("logs/audit_data.log"),
) -> int:
    """Spawn `python -m market_data.data.auditor` detached in the background."""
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
    return proc.pid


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


if __name__ == "__main__":
    raise SystemExit(main())
