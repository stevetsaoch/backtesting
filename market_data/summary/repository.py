from __future__ import annotations

import datetime
from collections.abc import Sequence
from zoneinfo import ZoneInfo

from psycopg import sql as psql

from market_data.db.pool import DatabasePool
from market_data.schemas import SummaryIndexRecord, SummarySymbolRecord
from market_data.summary.timezones import (
    DEFAULT_MARKET_TIMEZONE,
    normalize_market_timezone,
)


def _to_naive_utc(dt: datetime.datetime) -> datetime.datetime:
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        return dt
    return dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)


def _to_naive_tz(dt: datetime.datetime, tz: ZoneInfo) -> datetime.datetime:
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        return dt
    return dt.astimezone(tz).replace(tzinfo=None)


def _to_naive_system_local(dt: datetime.datetime | None) -> datetime.datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        return dt
    return dt.astimezone().replace(tzinfo=None)


def _as_int(val: object, *, field: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise TypeError(f"Expected int for {field}, got {type(val).__name__}")
    return val


def _as_datetime(val: object, *, field: str) -> datetime.datetime:
    if not isinstance(val, datetime.datetime):
        raise TypeError(f"Expected datetime for {field}, got {type(val).__name__}")
    return val


def _as_opt_datetime(val: object, *, field: str) -> datetime.datetime | None:
    if val is None:
        return None
    if not isinstance(val, datetime.datetime):
        raise TypeError(f"Expected datetime for {field}, got {type(val).__name__}")
    return val


class SummaryIndexRepository:
    """Postgres repository for ``market_data.summary_index`` and ``market_data.summary_symbols``."""

    def __init__(self, db: DatabasePool) -> None:
        self._db = db

    def get_by_timeframe(
        self,
        timeframe: str,
        *,
        timezone: str = DEFAULT_MARKET_TIMEZONE,
    ) -> dict[tuple[int, int], SummaryIndexRecord]:
        tz_name = normalize_market_timezone(timezone)
        with self._db.connection() as conn:
            rows = conn.execute(
                """
                SELECT
                    timezone, timeframe, source_timeframe, year, month,
                    started_at_local, ended_at_local, started_at_utc, ended_at_utc,
                    output_file_path, source_file_count, source_max_audited_at,
                    row_count, symbol_count, built_at, updated_at
                FROM market_data.summary_index
                WHERE timezone = %s AND timeframe = %s
                ORDER BY year, month
                """,
                (tz_name, timeframe),
            ).fetchall()

        result: dict[tuple[int, int], SummaryIndexRecord] = {}
        for r in rows:
            rec = self._row_to_record(r)
            result[(rec.year, rec.month)] = rec
        return result

    def get_by_month(
        self,
        year: int,
        month: int,
        *,
        timeframes: Sequence[str] | None = None,
        timezone: str = DEFAULT_MARKET_TIMEZONE,
    ) -> dict[str, SummaryIndexRecord]:
        if timeframes is not None and len(timeframes) == 0:
            return {}

        tz_name = normalize_market_timezone(timezone)
        conditions: list[psql.Composable] = [
            psql.SQL("timezone = %s"),
            psql.SQL("year = %s"),
            psql.SQL("month = %s"),
        ]
        params: list[object] = [tz_name, year, month]
        if timeframes is not None:
            conditions.append(psql.SQL("timeframe = ANY(%s)"))
            params.append(list(timeframes))

        query = psql.SQL(
            """
            SELECT
                timezone, timeframe, source_timeframe, year, month,
                started_at_local, ended_at_local, started_at_utc, ended_at_utc,
                output_file_path, source_file_count, source_max_audited_at,
                row_count, symbol_count, built_at, updated_at
            FROM market_data.summary_index
            WHERE {where_clause}
            ORDER BY timeframe
            """
        ).format(where_clause=psql.SQL(" AND ").join(conditions))

        with self._db.connection() as conn:
            rows = conn.execute(query, params).fetchall()

        out: dict[str, SummaryIndexRecord] = {}
        for r in rows:
            rec = self._row_to_record(r)
            out[rec.timeframe] = rec
        return out

    def get_range(
        self,
        timeframe: str,
        *,
        start_ym: tuple[int, int] | None = None,
        end_ym: tuple[int, int] | None = None,
        timezone: str = DEFAULT_MARKET_TIMEZONE,
    ) -> list[SummaryIndexRecord]:
        tz_name = normalize_market_timezone(timezone)
        conditions: list[psql.Composable] = [
            psql.SQL("timezone = %s"),
            psql.SQL("timeframe = %s"),
        ]
        params: list[object] = [tz_name, timeframe]
        if start_ym is not None:
            conditions.append(psql.SQL("(year, month) >= (%s, %s)"))
            params.extend([start_ym[0], start_ym[1]])
        if end_ym is not None:
            conditions.append(psql.SQL("(year, month) <= (%s, %s)"))
            params.extend([end_ym[0], end_ym[1]])

        query = psql.SQL(
            """
            SELECT
                timezone, timeframe, source_timeframe, year, month,
                started_at_local, ended_at_local, started_at_utc, ended_at_utc,
                output_file_path, source_file_count, source_max_audited_at,
                row_count, symbol_count, built_at, updated_at
            FROM market_data.summary_index
            WHERE {where_clause}
            ORDER BY year, month
            """
        ).format(where_clause=psql.SQL(" AND ").join(conditions))

        with self._db.connection() as conn:
            rows = conn.execute(query, params).fetchall()

        return [self._row_to_record(r) for r in rows]

    def get_symbols_by_month(
        self,
        year: int,
        month: int,
        *,
        timeframe: str | None = None,
        timezone: str = DEFAULT_MARKET_TIMEZONE,
    ) -> list[SummarySymbolRecord]:
        tz_name = normalize_market_timezone(timezone)
        conditions: list[psql.Composable] = [
            psql.SQL("timezone = %s"),
            psql.SQL("year = %s"),
            psql.SQL("month = %s"),
        ]
        params: list[object] = [tz_name, year, month]
        if timeframe is not None:
            conditions.append(psql.SQL("timeframe = %s"))
            params.append(timeframe)

        query = psql.SQL(
            """
            SELECT timezone, timeframe, year, month, symbol, row_count, updated_at
            FROM market_data.summary_symbols
            WHERE {where_clause}
            ORDER BY timeframe, symbol
            """
        ).format(where_clause=psql.SQL(" AND ").join(conditions))

        with self._db.connection() as conn:
            rows = conn.execute(query, params).fetchall()

        return [self._row_to_symbol_record(r) for r in rows]

    def get_months_by_symbol(
        self,
        symbol: str,
        *,
        timeframe: str | None = None,
        timezone: str = DEFAULT_MARKET_TIMEZONE,
    ) -> list[SummarySymbolRecord]:
        tz_name = normalize_market_timezone(timezone)
        conditions: list[psql.Composable] = [
            psql.SQL("timezone = %s"),
            psql.SQL("symbol = %s"),
        ]
        params: list[object] = [tz_name, symbol]
        if timeframe is not None:
            conditions.append(psql.SQL("timeframe = %s"))
            params.append(timeframe)

        query = psql.SQL(
            """
            SELECT timezone, timeframe, year, month, symbol, row_count, updated_at
            FROM market_data.summary_symbols
            WHERE {where_clause}
            ORDER BY timeframe, year, month
            """
        ).format(where_clause=psql.SQL(" AND ").join(conditions))

        with self._db.connection() as conn:
            rows = conn.execute(query, params).fetchall()

        return [self._row_to_symbol_record(r) for r in rows]

    def upsert(
        self,
        record: SummaryIndexRecord,
        *,
        symbol_row_counts: Sequence[tuple[str, int]] | None = None,
    ) -> None:
        now = datetime.datetime.now()
        tz_name = normalize_market_timezone(record.timezone)
        tz_info = ZoneInfo(tz_name)
        built_at = _to_naive_system_local(record.built_at) or now
        updated_at = _to_naive_system_local(record.updated_at) or now
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO market_data.summary_index (
                    timezone, timeframe, source_timeframe, year, month,
                    started_at_local, ended_at_local, started_at_utc, ended_at_utc,
                    output_file_path, source_file_count, source_max_audited_at,
                    row_count, symbol_count, built_at, updated_at
                )
                VALUES (
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s, %s
                )
                ON CONFLICT (timezone, timeframe, year, month) DO UPDATE SET
                    source_timeframe      = EXCLUDED.source_timeframe,
                    started_at_local      = EXCLUDED.started_at_local,
                    ended_at_local        = EXCLUDED.ended_at_local,
                    started_at_utc        = EXCLUDED.started_at_utc,
                    ended_at_utc          = EXCLUDED.ended_at_utc,
                    output_file_path      = EXCLUDED.output_file_path,
                    source_file_count     = EXCLUDED.source_file_count,
                    source_max_audited_at = EXCLUDED.source_max_audited_at,
                    row_count             = EXCLUDED.row_count,
                    symbol_count          = EXCLUDED.symbol_count,
                    built_at              = EXCLUDED.built_at,
                    updated_at            = EXCLUDED.updated_at
                """,
                (
                    tz_name,
                    record.timeframe,
                    record.source_timeframe,
                    record.year,
                    record.month,
                    _to_naive_tz(record.started_at_local, tz_info),
                    _to_naive_tz(record.ended_at_local, tz_info),
                    _to_naive_utc(record.started_at_utc),
                    _to_naive_utc(record.ended_at_utc),
                    record.output_file_path,
                    record.source_file_count,
                    _to_naive_system_local(record.source_max_audited_at),
                    record.row_count,
                    record.symbol_count,
                    built_at,
                    updated_at,
                ),
            )

            if symbol_row_counts is not None:
                conn.execute(
                    """
                    DELETE FROM market_data.summary_symbols
                    WHERE timezone = %s AND timeframe = %s AND year = %s AND month = %s
                    """,
                    (tz_name, record.timeframe, record.year, record.month),
                )
                if symbol_row_counts:
                    payload = [
                        (
                            tz_name,
                            record.timeframe,
                            record.year,
                            record.month,
                            sym,
                            cnt,
                            updated_at,
                        )
                        for sym, cnt in symbol_row_counts
                    ]
                    with conn.cursor() as cur:
                        cur.executemany(
                            """
                            INSERT INTO market_data.summary_symbols (
                                timezone, timeframe, year, month, symbol, row_count, updated_at
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s)
                            """,
                            payload,
                        )

    @staticmethod
    def _row_to_record(r: dict[str, object]) -> SummaryIndexRecord:
        tz_name = normalize_market_timezone(
            str(r.get("timezone", DEFAULT_MARKET_TIMEZONE))
        )
        tz_info = ZoneInfo(tz_name)
        return SummaryIndexRecord(
            timezone=tz_name,
            timeframe=str(r["timeframe"]),
            source_timeframe=str(r["source_timeframe"]),
            year=_as_int(r["year"], field="year"),
            month=_as_int(r["month"], field="month"),
            started_at_local=_to_naive_tz(
                _as_datetime(r["started_at_local"], field="started_at_local"),
                tz_info,
            ),
            ended_at_local=_to_naive_tz(
                _as_datetime(r["ended_at_local"], field="ended_at_local"),
                tz_info,
            ),
            started_at_utc=_to_naive_utc(
                _as_datetime(r["started_at_utc"], field="started_at_utc")
            ),
            ended_at_utc=_to_naive_utc(
                _as_datetime(r["ended_at_utc"], field="ended_at_utc")
            ),
            output_file_path=str(r["output_file_path"]),
            source_file_count=_as_int(r["source_file_count"], field="source_file_count"),
            source_max_audited_at=_to_naive_system_local(
                _as_opt_datetime(
                    r["source_max_audited_at"], field="source_max_audited_at"
                )
            ),
            row_count=_as_int(r["row_count"], field="row_count"),
            symbol_count=_as_int(r["symbol_count"], field="symbol_count"),
            built_at=_to_naive_system_local(
                _as_datetime(r["built_at"], field="built_at")
            )
            or datetime.datetime.now(),
            updated_at=_to_naive_system_local(
                _as_datetime(r["updated_at"], field="updated_at")
            )
            or datetime.datetime.now(),
        )

    @staticmethod
    def _row_to_symbol_record(r: dict[str, object]) -> SummarySymbolRecord:
        tz_name = normalize_market_timezone(
            str(r.get("timezone", DEFAULT_MARKET_TIMEZONE))
        )
        return SummarySymbolRecord(
            timezone=tz_name,
            timeframe=str(r["timeframe"]),
            year=_as_int(r["year"], field="year"),
            month=_as_int(r["month"], field="month"),
            symbol=str(r["symbol"]),
            row_count=_as_int(r["row_count"], field="row_count"),
            updated_at=_to_naive_system_local(
                _as_datetime(r["updated_at"], field="updated_at")
            )
            or datetime.datetime.now(),
        )
