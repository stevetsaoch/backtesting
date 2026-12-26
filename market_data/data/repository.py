from __future__ import annotations

import datetime

from market_data.db.pool import DatabasePool
from market_data.schemas import BarIndexRecord, SymbolAuditState


def _to_naive_utc(dt: datetime.datetime) -> datetime.datetime:
    """Convert any datetime to timezone-naive UTC (for market bar boundaries)."""
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        return dt
    return dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)


def _to_naive_local(dt: datetime.datetime) -> datetime.datetime:
    """Strip timezone info, converting tz-aware datetimes to current local time."""
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        return dt
    return dt.astimezone().replace(tzinfo=None)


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
                    is_checked, checked_at, is_audited, audited_at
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
                checked_at=_to_naive_local(r["checked_at"]) if r["checked_at"] else None,
                is_audited=bool(r["is_audited"]),
                audited_at=_to_naive_local(r["audited_at"]) if r["audited_at"] else None,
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
        now = _to_naive_local(checked_at or datetime.datetime.now())
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO market_data.bar_index (
                    symbol, timeframe, year, month,
                    started_at, ended_at, file_path,
                    is_checked, checked_at, is_audited, audited_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, TRUE, %s, FALSE, NULL)
                ON CONFLICT (symbol, timeframe, year, month) DO UPDATE SET
                    started_at = EXCLUDED.started_at,
                    ended_at   = EXCLUDED.ended_at,
                    file_path  = EXCLUDED.file_path,
                    is_checked = TRUE,
                    checked_at = EXCLUDED.checked_at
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
        now = datetime.datetime.now()
        c_at = _to_naive_local(checked_at or now)
        a_at = _to_naive_local(audited_at or now)
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO market_data.bar_index (
                    symbol, timeframe, year, month,
                    started_at, ended_at, file_path,
                    is_checked, checked_at, is_audited, audited_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, TRUE, %s, TRUE, %s)
                ON CONFLICT (symbol, timeframe, year, month) DO UPDATE SET
                    started_at = EXCLUDED.started_at,
                    ended_at   = EXCLUDED.ended_at,
                    file_path  = EXCLUDED.file_path,
                    is_checked = TRUE,
                    checked_at = EXCLUDED.checked_at,
                    is_audited = TRUE,
                    audited_at = EXCLUDED.audited_at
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


class SymbolAuditStateRepository:
    """Postgres repository for market_data.symbol_audit_state."""

    def __init__(self, db: DatabasePool) -> None:
        self._db = db

    def get_all(self, timeframe: str) -> dict[str, SymbolAuditState]:
        with self._db.connection() as conn:
            rows = conn.execute(
                """
                SELECT
                    symbol, timeframe, last_checked_at, last_audited_at,
                    has_no_data, is_inactive_complete
                FROM market_data.symbol_audit_state
                WHERE timeframe = %s
                """,
                (timeframe,),
            ).fetchall()

        out: dict[str, SymbolAuditState] = {}
        for r in rows:
            st = SymbolAuditState(
                symbol=str(r["symbol"]),
                timeframe=str(r["timeframe"]),
                last_checked_at=(
                    _to_naive_local(r["last_checked_at"])
                    if r["last_checked_at"]
                    else None
                ),
                last_audited_at=(
                    _to_naive_local(r["last_audited_at"])
                    if r["last_audited_at"]
                    else None
                ),
                has_no_data=bool(r["has_no_data"]),
                is_inactive_complete=bool(r["is_inactive_complete"]),
            )
            out[st.symbol] = st
        return out

    def upsert(
        self,
        *,
        symbol: str,
        timeframe: str,
        last_checked_at: datetime.datetime | None = None,
        last_audited_at: datetime.datetime | None = None,
        has_no_data: bool = False,
        is_inactive_complete: bool = False,
    ) -> None:
        c_at = _to_naive_local(last_checked_at) if last_checked_at else None
        a_at = _to_naive_local(last_audited_at) if last_audited_at else None
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO market_data.symbol_audit_state (
                    symbol, timeframe, last_checked_at, last_audited_at,
                    has_no_data, is_inactive_complete
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (symbol, timeframe) DO UPDATE SET
                    last_checked_at      = COALESCE(EXCLUDED.last_checked_at, market_data.symbol_audit_state.last_checked_at),
                    last_audited_at      = COALESCE(EXCLUDED.last_audited_at, market_data.symbol_audit_state.last_audited_at),
                    has_no_data          = EXCLUDED.has_no_data,
                    is_inactive_complete = EXCLUDED.is_inactive_complete
                """,
                (symbol, timeframe, c_at, a_at, has_no_data, is_inactive_complete),
            )
