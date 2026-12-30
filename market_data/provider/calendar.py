from __future__ import annotations

import datetime
import inspect
from dataclasses import dataclass
from typing import Protocol
from zoneinfo import ZoneInfo

from loguru import logger

from market_data.schemas import MarketCalendarFields
from market_data.summary.timezones import (
    DEFAULT_MARKET_TIMEZONE,
    normalize_market_timezone,
)

NY_TZ = ZoneInfo(DEFAULT_MARKET_TIMEZONE)
UTC_TZ = datetime.timezone.utc
_STANDARD_CLOSE_ET = datetime.time(16, 0)


class MarketCalendarReader(Protocol):
    def get_range(
        self,
        start_date: datetime.date,
        end_date: datetime.date,
    ) -> list[MarketCalendarFields]: ...


@dataclass(frozen=True)
class MarketSessionWindow:
    """UTC and ET session boundaries for a single trading date."""

    date: datetime.date
    open_et: datetime.datetime
    close_et: datetime.datetime
    open_utc: datetime.datetime
    close_utc: datetime.datetime
    session_open_utc: datetime.datetime | None = None
    session_close_utc: datetime.datetime | None = None

    @property
    def is_early_close(self) -> bool:
        return self.close_et.time() < _STANDARD_CLOSE_ET


def _ensure_naive_utc(dt: datetime.datetime) -> datetime.datetime:
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        return dt
    return dt.astimezone(UTC_TZ).replace(tzinfo=None)


def local_datetime_to_naive_utc(
    d: datetime.date,
    t: datetime.time,
    timezone: str = DEFAULT_MARKET_TIMEZONE,
) -> datetime.datetime:
    """Convert a market-local wall-clock ``(date, time)`` in ``timezone`` to naive UTC (DST-aware)."""
    tz = ZoneInfo(normalize_market_timezone(timezone))
    local_dt = datetime.datetime.combine(d, t, tzinfo=tz)
    return local_dt.astimezone(UTC_TZ).replace(tzinfo=None)


def et_datetime_to_naive_utc(
    d: datetime.date,
    t: datetime.time,
) -> datetime.datetime:
    """Convert an America/New_York wall-clock (date, time) to naive UTC datetime (DST-aware)."""
    return local_datetime_to_naive_utc(d, t, DEFAULT_MARKET_TIMEZONE)


def utc_to_ny_time(dt: datetime.datetime) -> datetime.time:
    """Convert a UTC datetime (naive treated as UTC) to America/New_York wall-clock time."""
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        aware = dt.replace(tzinfo=UTC_TZ)
    else:
        aware = dt.astimezone(UTC_TZ)
    return aware.astimezone(NY_TZ).time()


def next_et_time_utc(
    reference_utc: datetime.datetime,
    et_time: datetime.time,
) -> datetime.datetime:
    """Return the next naive UTC datetime strictly after ``reference_utc``
    whose America/New_York wall-clock time equals ``et_time`` (DST-aware).
    """
    ref_naive_utc = _ensure_naive_utc(reference_utc)
    ref_et = ref_naive_utc.replace(tzinfo=UTC_TZ).astimezone(NY_TZ)
    candidate_date = ref_et.date()
    candidate_utc = et_datetime_to_naive_utc(candidate_date, et_time)
    if candidate_utc <= ref_naive_utc:
        candidate_date += datetime.timedelta(days=1)
        candidate_utc = et_datetime_to_naive_utc(candidate_date, et_time)
    return candidate_utc


class TradingCalendarService:
    """Cached, read-only trading calendar service backed by MarketCalendarRepository."""

    def __init__(
        self,
        repository: MarketCalendarReader,
        *,
        timezone: str = DEFAULT_MARKET_TIMEZONE,
    ) -> None:
        self._repo = repository
        self._timezone = normalize_market_timezone(timezone)
        self._days: dict[datetime.date, MarketSessionWindow] = {}
        self._loaded_ranges: list[tuple[datetime.date, datetime.date]] = []
        sig = inspect.signature(repository.get_range)
        self._repo_supports_timezone = "timezone" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )

    @property
    def timezone(self) -> str:
        return self._timezone

    def _ensure_loaded(self, start_date: datetime.date, end_date: datetime.date) -> None:
        if start_date > end_date:
            return
        for s, e in self._loaded_ranges:
            if s <= start_date and end_date <= e:
                return

        if self._repo_supports_timezone:
            records = self._repo.get_range(
                start_date, end_date, timezone=self._timezone  # type: ignore[call-arg]
            )
        else:
            records = [
                r
                for r in self._repo.get_range(start_date, end_date)
                if normalize_market_timezone(r.timezone) == self._timezone
            ]
        for r in records:
            self._days[r.date] = MarketSessionWindow(
                date=r.date,
                open_et=r.open,
                close_et=r.close,
                open_utc=_ensure_naive_utc(r.open_utc),
                close_utc=_ensure_naive_utc(r.close_utc),
                session_open_utc=(
                    _ensure_naive_utc(r.session_open_utc)
                    if r.session_open_utc is not None
                    else None
                ),
                session_close_utc=(
                    _ensure_naive_utc(r.session_close_utc)
                    if r.session_close_utc is not None
                    else None
                ),
            )
        self._loaded_ranges.append((start_date, end_date))
        self._loaded_ranges.sort()
        merged: list[tuple[datetime.date, datetime.date]] = []
        for s, e in self._loaded_ranges:
            if merged and s <= merged[-1][1] + datetime.timedelta(days=1):
                merged[-1] = (merged[-1][0], max(merged[-1][1], e))
            else:
                merged.append((s, e))
        self._loaded_ranges = merged

    def preload(self, start_date: datetime.date, end_date: datetime.date) -> None:
        """Warm the in-memory cache for ``[start_date, end_date]``."""
        self._ensure_loaded(start_date, end_date)

    def get_trading_days(
        self,
        start_date: datetime.date,
        end_date: datetime.date,
    ) -> list[datetime.date]:
        """Return sorted trading dates within ``[start_date, end_date]``."""
        self._ensure_loaded(start_date, end_date)
        return sorted(d for d in self._days if start_date <= d <= end_date)

    def get_session_bounds_utc(self, d: datetime.date) -> MarketSessionWindow | None:
        """Return the UTC/ET session window for ``d``, or None if market is closed."""
        self._ensure_loaded(d, d)
        return self._days.get(d)

    def is_trading_day(self, d: datetime.date) -> bool:
        return self.get_session_bounds_utc(d) is not None

    def resolve_trading_window_utc(
        self,
        start_date: datetime.date,
        end_date: datetime.date,
        *,
        include_extended_hours: bool = False,
    ) -> tuple[datetime.datetime, datetime.datetime]:
        """Return ``(start_utc, end_utc)`` covering the trading sessions in ``[start_date, end_date]``."""
        days = self.get_trading_days(start_date, end_date)
        if not days:
            # Fallback to full UTC calendar day boundaries when no calendar rows exist
            return (
                datetime.datetime.combine(start_date, datetime.time.min),
                datetime.datetime.combine(end_date, datetime.time(23, 59, 59)),
            )
        first = self._days[days[0]]
        last = self._days[days[-1]]
        start_dt = (
            first.session_open_utc
            if include_extended_hours and first.session_open_utc is not None
            else first.open_utc
        )
        end_dt = (
            last.session_close_utc
            if include_extended_hours and last.session_close_utc is not None
            else last.close_utc
        )
        return start_dt, end_dt

    def shift_trading_days(
        self,
        d: datetime.date,
        offset: int,
        *,
        lookback_buffer_days: int = 30,
    ) -> datetime.date:
        """Shift ``d`` by ``offset`` trading days (negative for lookback, positive for forward).

        Falls back to calendar days if the calendar repository has insufficient rows.
        """
        if offset == 0:
            return d

        span = max(abs(offset) * 3, lookback_buffer_days)
        if offset < 0:
            start = d - datetime.timedelta(days=span)
            days = [x for x in self.get_trading_days(start, d) if x < d]
            if len(days) >= abs(offset):
                return days[offset]
        else:
            end = d + datetime.timedelta(days=span)
            days = [x for x in self.get_trading_days(d, end) if x > d]
            if len(days) >= offset:
                return days[offset - 1]

        fallback_date = d + datetime.timedelta(days=offset)
        logger.warning(
            "Insufficient trading calendar rows to shift {} by {} trading days "
            "(found {} of {} needed within {} calendar days); falling back to calendar date {}",
            d.isoformat(),
            offset,
            len(days),
            abs(offset),
            span,
            fallback_date.isoformat(),
        )
        return fallback_date

    def resolve_local_time_utc(
        self,
        d: datetime.date,
        local_time: datetime.time,
        *,
        clamp_to_close: bool = False,
    ) -> datetime.datetime:
        """Resolve a wall-clock time in ``self.timezone`` on date ``d`` to naive UTC.

        When ``clamp_to_close=True`` and ``d`` is an early-close trading day,
        clamps the resulting timestamp to ``session.close_utc``.
        """
        target_utc = local_datetime_to_naive_utc(d, local_time, self._timezone)
        if clamp_to_close:
            session = self.get_session_bounds_utc(d)
            if session is not None and target_utc > session.close_utc:
                return session.close_utc
        return target_utc

    def resolve_et_time_utc(
        self,
        d: datetime.date,
        et_time: datetime.time,
        *,
        clamp_to_close: bool = False,
    ) -> datetime.datetime:
        """Resolve an ET wall-clock time on date ``d`` to naive UTC.

        When ``clamp_to_close=True`` and ``d`` is an early-close trading day,
        clamps the resulting timestamp to ``session.close_utc``.
        """
        target_utc = et_datetime_to_naive_utc(d, et_time)
        if clamp_to_close:
            session = self.get_session_bounds_utc(d)
            if session is not None and target_utc > session.close_utc:
                return session.close_utc
        return target_utc
