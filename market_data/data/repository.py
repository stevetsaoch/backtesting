from __future__ import annotations

import datetime

from market_data.db.pool import DatabasePool
from market_data.schemas import BarIndexRecord


def _to_naive_utc(dt: datetime.datetime) -> datetime.datetime:
    """Convert any datetime to timezone-naive UTC (stored as TIMESTAMP WITHOUT TIME ZONE)."""
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        return dt
    return dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)


class BarIndexRepository:
    """Postgres repository for market_data.bar_index."""

    def __init__(self, db: DatabasePool) -> None:
        self._db = db

    def get_by_symbol(
        self,
        symbol: str,
        timeframe: str,
    ) -> dict[tuple[int, int], BarIndexRecord]:
        with self._db.connection() as conn:
            rows = conn.execute(
                """
                SELECT
                    symbol, timeframe, year, month,
                    started_at, ended_at, file_path,
                    is_checked, checked_date, is_audited, audited_date
                FROM market_data.bar_index
                WHERE symbol = %s AND timeframe = %s
                ORDER BY year, month
                """,
                (symbol, timeframe),
            ).fetchall()

        result: dict[tuple[int, int], BarIndexRecord] = {}
        for r in rows:
            rec = BarIndexRecord(
                symbol=str(r["symbol"]),
                timeframe=str(r["timeframe"]),
                year=int(r["year"]),
                month=int(r["month"]),
                started_at=_to_naive_utc(r["started_at"]),
                ended_at=_to_naive_utc(r["ended_at"]),
                file_path=str(r["file_path"]),
                is_checked=bool(r["is_checked"]),
                checked_date=_to_naive_utc(r["checked_date"]) if r["checked_date"] else None,
                is_audited=bool(r["is_audited"]),
                audited_date=_to_naive_utc(r["audited_date"]) if r["audited_date"] else None,
            )
            result[(rec.year, rec.month)] = rec
        return result

    def upsert_checked(
        self,
        *,
        symbol: str,
        timeframe: str,
        year: int,
        month: int,
        started_at: datetime.datetime,
        ended_at: datetime.datetime,
        file_path: str,
        checked_at: datetime.datetime | None = None,
    ) -> None:
        """Record an existence check without clobbering any prior audit status."""
        now = _to_naive_utc(checked_at or datetime.datetime.now(datetime.timezone.utc))
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO market_data.bar_index (
                    symbol, timeframe, year, month,
                    started_at, ended_at, file_path,
                    is_checked, checked_date, is_audited, audited_date
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, TRUE, %s, FALSE, NULL)
                ON CONFLICT (symbol, timeframe, year, month) DO UPDATE SET
                    started_at   = EXCLUDED.started_at,
                    ended_at     = EXCLUDED.ended_at,
                    file_path    = EXCLUDED.file_path,
                    is_checked   = TRUE,
                    checked_date = EXCLUDED.checked_date
                """,
                (
                    symbol,
                    timeframe,
                    year,
                    month,
                    _to_naive_utc(started_at),
                    _to_naive_utc(ended_at),
                    file_path,
                    now,
                ),
            )

    def upsert_audited(
        self,
        *,
        symbol: str,
        timeframe: str,
        year: int,
        month: int,
        started_at: datetime.datetime,
        ended_at: datetime.datetime,
        file_path: str,
        checked_at: datetime.datetime | None = None,
        audited_at: datetime.datetime | None = None,
    ) -> None:
        """Record a downloaded or audited file (both is_checked and is_audited = TRUE)."""
        now = datetime.datetime.now(datetime.timezone.utc)
        c_at = _to_naive_utc(checked_at or now)
        a_at = _to_naive_utc(audited_at or now)
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO market_data.bar_index (
                    symbol, timeframe, year, month,
                    started_at, ended_at, file_path,
                    is_checked, checked_date, is_audited, audited_date
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, TRUE, %s, TRUE, %s)
                ON CONFLICT (symbol, timeframe, year, month) DO UPDATE SET
                    started_at   = EXCLUDED.started_at,
                    ended_at     = EXCLUDED.ended_at,
                    file_path    = EXCLUDED.file_path,
                    is_checked   = TRUE,
                    checked_date = EXCLUDED.checked_date,
                    is_audited   = TRUE,
                    audited_date = EXCLUDED.audited_date
                """,
                (
                    symbol,
                    timeframe,
                    year,
                    month,
                    _to_naive_utc(started_at),
                    _to_naive_utc(ended_at),
                    file_path,
                    c_at,
                    a_at,
                ),
            )
