from __future__ import annotations

import datetime
from collections.abc import Sequence

from market_data.db.pool import DatabasePool
from market_data.schemas import MarketCalendarFields, MarketCalendarSyncResult
from market_data.summary.timezones import (
    DEFAULT_MARKET_TIMEZONE,
    normalize_market_timezone,
)


def _to_naive(dt: datetime.datetime | None) -> datetime.datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        return dt
    return dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)


class MarketCalendarRepository:
    """Postgres repository for market_data.market_calendar using bulk COPY + set-based upsert."""

    def __init__(self, db: DatabasePool) -> None:
        self._db = db

    def upsert_many(
        self,
        records: Sequence[MarketCalendarFields],
        *,
        start_date: datetime.date,
        end_date: datetime.date,
    ) -> MarketCalendarSyncResult:
        now = datetime.datetime.now()
        if not records:
            return MarketCalendarSyncResult(
                start_date=start_date,
                end_date=end_date,
                total_fetched=0,
                inserted=0,
                updated=0,
                unchanged=0,
                synced_at=now,
            )

        with self._db.transaction() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TEMP TABLE _staging_market_calendar (
                        LIKE market_data.market_calendar
                    ) ON COMMIT DROP
                    """
                )
                with cur.copy(
                    """
                    COPY _staging_market_calendar (
                        timezone, date, open, close, open_utc, close_utc,
                        session_open, session_close, session_open_utc, session_close_utc,
                        settlement_date, created_at, edited_at
                    ) FROM STDIN
                    """
                ) as copy:
                    for r in records:
                        copy.write_row(
                            (
                                normalize_market_timezone(r.timezone),
                                r.date,
                                _to_naive(r.open),
                                _to_naive(r.close),
                                _to_naive(r.open_utc),
                                _to_naive(r.close_utc),
                                _to_naive(r.session_open),
                                _to_naive(r.session_close),
                                _to_naive(r.session_open_utc),
                                _to_naive(r.session_close_utc),
                                r.settlement_date,
                                _to_naive(r.created_at),
                                _to_naive(r.edited_at),
                            )
                        )

                rows = cur.execute(
                    """
                    INSERT INTO market_data.market_calendar (
                        timezone, date, open, close, open_utc, close_utc,
                        session_open, session_close, session_open_utc, session_close_utc,
                        settlement_date, created_at, edited_at
                    )
                    SELECT
                        timezone, date, open, close, open_utc, close_utc,
                        session_open, session_close, session_open_utc, session_close_utc,
                        settlement_date, created_at, edited_at
                    FROM _staging_market_calendar
                    ON CONFLICT (timezone, date) DO UPDATE SET
                        open              = EXCLUDED.open,
                        close             = EXCLUDED.close,
                        open_utc          = EXCLUDED.open_utc,
                        close_utc         = EXCLUDED.close_utc,
                        session_open      = EXCLUDED.session_open,
                        session_close     = EXCLUDED.session_close,
                        session_open_utc  = EXCLUDED.session_open_utc,
                        session_close_utc = EXCLUDED.session_close_utc,
                        settlement_date   = EXCLUDED.settlement_date,
                        edited_at         = %s
                    WHERE
                        market_data.market_calendar.open              IS DISTINCT FROM EXCLUDED.open OR
                        market_data.market_calendar.close             IS DISTINCT FROM EXCLUDED.close OR
                        market_data.market_calendar.open_utc          IS DISTINCT FROM EXCLUDED.open_utc OR
                        market_data.market_calendar.close_utc         IS DISTINCT FROM EXCLUDED.close_utc OR
                        market_data.market_calendar.session_open      IS DISTINCT FROM EXCLUDED.session_open OR
                        market_data.market_calendar.session_close     IS DISTINCT FROM EXCLUDED.session_close OR
                        market_data.market_calendar.session_open_utc  IS DISTINCT FROM EXCLUDED.session_open_utc OR
                        market_data.market_calendar.session_close_utc IS DISTINCT FROM EXCLUDED.session_close_utc OR
                        market_data.market_calendar.settlement_date   IS DISTINCT FROM EXCLUDED.settlement_date
                    RETURNING (xmax = 0) AS is_insert
                    """,
                    (now,),
                ).fetchall()

        inserted = sum(1 for r in rows if r["is_insert"])
        updated = len(rows) - inserted
        unchanged = len(records) - len(rows)
        return MarketCalendarSyncResult(
            start_date=start_date,
            end_date=end_date,
            total_fetched=len(records),
            inserted=inserted,
            updated=updated,
            unchanged=unchanged,
            synced_at=now,
        )

    def get_range(
        self,
        start_date: datetime.date,
        end_date: datetime.date,
        *,
        timezone: str = DEFAULT_MARKET_TIMEZONE,
    ) -> list[MarketCalendarFields]:
        tz_name = normalize_market_timezone(timezone)
        with self._db.connection() as conn:
            rows = conn.execute(
                """
                SELECT
                    timezone, date, open, close, open_utc, close_utc,
                    session_open, session_close, session_open_utc, session_close_utc,
                    settlement_date, created_at, edited_at
                FROM market_data.market_calendar
                WHERE timezone = %s AND date >= %s AND date <= %s
                ORDER BY date
                """,
                (tz_name, start_date, end_date),
            ).fetchall()
        return [MarketCalendarFields(**r) for r in rows]

    def get_by_date(
        self,
        target_date: datetime.date,
        *,
        timezone: str = DEFAULT_MARKET_TIMEZONE,
    ) -> MarketCalendarFields | None:
        tz_name = normalize_market_timezone(timezone)
        with self._db.connection() as conn:
            row = conn.execute(
                """
                SELECT
                    timezone, date, open, close, open_utc, close_utc,
                    session_open, session_close, session_open_utc, session_close_utc,
                    settlement_date, created_at, edited_at
                FROM market_data.market_calendar
                WHERE timezone = %s AND date = %s
                """,
                (tz_name, target_date),
            ).fetchone()
        return MarketCalendarFields(**row) if row is not None else None
