from __future__ import annotations

import datetime
import zoneinfo
from typing import Any

from alpaca.trading.client import TradingClient
from alpaca.trading.requests import GetCalendarRequest
from loguru import logger

from config import ALPACA_CONFIG, POSTGRES_CONFIG
from market_data.calendar.repository import MarketCalendarRepository
from market_data.db import DatabasePool, init_schema
from market_data.schemas import MarketCalendarFields, MarketCalendarSyncResult
from market_data.summary.timezones import DEFAULT_MARKET_TIMEZONE

NY_TZ = zoneinfo.ZoneInfo(DEFAULT_MARKET_TIMEZONE)
DEFAULT_CALENDAR_START = datetime.date(2016, 1, 1)


def _parse_et_datetime(
    day: datetime.date,
    raw_time: str | datetime.datetime | None,
) -> datetime.datetime | None:
    """Parse Alpaca calendar time ('09:30', '0400', or datetime) into naive ET datetime."""
    if raw_time is None:
        return None
    if isinstance(raw_time, datetime.datetime):
        if raw_time.tzinfo is not None:
            return raw_time.astimezone(NY_TZ).replace(tzinfo=None)
        return raw_time

    s = str(raw_time).strip()
    if not s:
        return None
    if ":" in s:
        parts = s.split(":")
        hour, minute = int(parts[0]), int(parts[1])
        second = int(parts[2]) if len(parts) > 2 else 0
    elif len(s) == 4 and s.isdigit():
        hour, minute, second = int(s[:2]), int(s[2:]), 0
    else:
        raise ValueError(f"Unsupported calendar time format: {raw_time!r}")

    return datetime.datetime(day.year, day.month, day.day, hour, minute, second)


def et_to_naive_utc(et_naive: datetime.datetime) -> datetime.datetime:
    """Convert a naive America/New_York datetime to timezone-naive UTC (DST-aware)."""
    et_aware = et_naive.replace(tzinfo=NY_TZ)
    return et_aware.astimezone(datetime.timezone.utc).replace(tzinfo=None)


def parse_calendar_item(
    item: Any,
    *,
    now_naive: datetime.datetime,
) -> MarketCalendarFields:
    data = item if isinstance(item, dict) else item.model_dump(mode="python")
    raw_date = data["date"]
    day = (
        raw_date
        if isinstance(raw_date, datetime.date) and not isinstance(raw_date, datetime.datetime)
        else datetime.date.fromisoformat(str(raw_date)[:10])
    )

    open_et = _parse_et_datetime(day, data["open"])
    close_et = _parse_et_datetime(day, data["close"])
    assert open_et is not None and close_et is not None

    session_open_et = _parse_et_datetime(day, data.get("session_open"))
    session_close_et = _parse_et_datetime(day, data.get("session_close"))

    raw_settlement = data.get("settlement_date")
    settlement_date: datetime.date | None = None
    if raw_settlement is not None:
        settlement_date = (
            raw_settlement
            if isinstance(raw_settlement, datetime.date)
            and not isinstance(raw_settlement, datetime.datetime)
            else datetime.date.fromisoformat(str(raw_settlement)[:10])
        )

    return MarketCalendarFields(
        timezone=DEFAULT_MARKET_TIMEZONE,
        date=day,
        open=open_et,
        close=close_et,
        open_utc=et_to_naive_utc(open_et),
        close_utc=et_to_naive_utc(close_et),
        session_open=session_open_et,
        session_close=session_close_et,
        session_open_utc=et_to_naive_utc(session_open_et) if session_open_et else None,
        session_close_utc=(
            et_to_naive_utc(session_close_et) if session_close_et else None
        ),
        settlement_date=settlement_date,
        created_at=now_naive,
        edited_at=None,
    )


class MarketCalendarManager:
    """Fetches US market calendar from Alpaca (/v2/calendar) and persists to Postgres."""

    def __init__(
        self,
        client: TradingClient,
        repository: MarketCalendarRepository,
    ) -> None:
        self._client = client
        self._repository = repository

    def sync(
        self,
        *,
        start_date: datetime.date = DEFAULT_CALENDAR_START,
        end_date: datetime.date | None = None,
    ) -> MarketCalendarSyncResult:
        eff_end = (
            end_date
            if end_date is not None
            else datetime.datetime.now(datetime.timezone.utc).date()
            + datetime.timedelta(days=365)
        )
        now_naive = datetime.datetime.now()

        raw_days = self._client.get_calendar(
            GetCalendarRequest(start=start_date, end=eff_end)
        )
        deduped: dict[datetime.date, MarketCalendarFields] = {}
        if isinstance(raw_days, list):
            for item in raw_days:
                rec = parse_calendar_item(item, now_naive=now_naive)
                deduped[rec.date] = rec

        result = self._repository.upsert_many(
            list(deduped.values()),
            start_date=start_date,
            end_date=eff_end,
        )
        logger.info(
            "Market calendar sync complete ({}..{}): fetched={}, inserted={}, updated={}, unchanged={}",
            start_date,
            eff_end,
            result.total_fetched,
            result.inserted,
            result.updated,
            result.unchanged,
        )
        return result


if __name__ == "__main__":
    with DatabasePool(POSTGRES_CONFIG) as pool:
        init_schema(pool)
        client = TradingClient(
            api_key=ALPACA_CONFIG.api_key,
            secret_key=ALPACA_CONFIG.secret_key,
            raw_data=True,
        )
        mgr = MarketCalendarManager(
            client=client,
            repository=MarketCalendarRepository(pool),
        )
        res = mgr.sync()
        print(res.model_dump_json(indent=2))
