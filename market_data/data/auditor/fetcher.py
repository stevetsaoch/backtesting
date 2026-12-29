from __future__ import annotations

import datetime
from collections.abc import Callable, Sequence

import pandas as pd
from alpaca.data.enums import Adjustment, DataFeed
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
from loguru import logger

from market_data.data.auditor.helpers import _UNSET, normalize_bars_df, parse_asof
from market_data.rate_limiter import AlpacaRateLimiter


def fetch_bars(
    *,
    client: StockHistoricalDataClient,
    rate_limiter: AlpacaRateLimiter,
    default_asof: str | None,
    max_retries: int,
    sleep_fn: Callable[[float], None],
    symbol: str | Sequence[str],
    start: datetime.datetime,
    end: datetime.datetime | None,
    timeframe: TimeFrame,
    feed: DataFeed,
    adjustment: Adjustment,
    asof: str | None = _UNSET,
    limit: int | None = None,
) -> pd.DataFrame:
    """Fetch normalized bars from Alpaca with rate limiting and retry backoff."""
    effective_asof = default_asof if asof is _UNSET else parse_asof(asof)
    last_exc: Exception | None = None
    sym_arg: str | list[str] = symbol if isinstance(symbol, str) else list(symbol)
    sym_label = (
        symbol
        if isinstance(symbol, str)
        else f"batch[{len(sym_arg)}:{sym_arg[0]}..{sym_arg[-1]}]"
        if sym_arg
        else "batch[0]"
    )
    for attempt in range(1, max_retries + 1):
        if not rate_limiter.session_attached:
            rate_limiter.acquire()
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
            bar_set = client.get_stock_bars(req)
            raw_df = getattr(bar_set, "df", None)
            df = raw_df if isinstance(raw_df, pd.DataFrame) else pd.DataFrame()
            if df.empty:
                return df
            return normalize_bars_df(df)
        except Exception as exc:
            last_exc = exc
            if attempt < max_retries:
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
                    max_retries,
                    status_code,
                    exc,
                    backoff,
                )
                sleep_fn(backoff)
    assert last_exc is not None
    raise last_exc


def discover_active_months_batch(
    *,
    fetch_fn: Callable[..., pd.DataFrame],
    symbols: Sequence[str],
    start_date: datetime.date,
    end_utc: datetime.datetime,
    feed: DataFeed,
    adjustment: Adjustment,
    asof: str | None = _UNSET,
    batch_size: int,
) -> dict[str, list[tuple[int, int]]]:
    """Discover active (year, month) pairs for many symbols using batched Month queries."""
    size = max(1, batch_size)
    start_dt = datetime.datetime(
        start_date.year, start_date.month, start_date.day, tzinfo=datetime.timezone.utc
    )
    months_by_sym: dict[str, set[tuple[int, int]]] = {s: set() for s in symbols}

    sym_list = list(symbols)
    for i in range(0, len(sym_list), size):
        chunk = sym_list[i : i + size]
        monthly_df = fetch_fn(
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
    *,
    fetch_fn: Callable[..., pd.DataFrame],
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
    monthly_df = fetch_fn(
        symbol=symbol,
        start=start_dt,
        end=end_utc,
        timeframe=TimeFrame(1, TimeFrameUnit.Month),  # type: ignore[arg-type]
        feed=feed,
        adjustment=adjustment,
        asof=asof,
    )
    if not monthly_df.empty:
        return sorted(
            {(int(ts.year), int(ts.month)) for ts in monthly_df["timestamp"]}
        )

    # Fallback: check if any daily bar exists (e.g., brand-new IPO in current month)
    day_df = fetch_fn(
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
