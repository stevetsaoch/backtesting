from __future__ import annotations

import datetime
from collections.abc import Sequence

from psycopg import sql as psycopg_sql

from market_data.db.pool import DatabasePool
from market_data.schemas import NautilusBarIndexRecord


def _to_naive_utc(dt: datetime.datetime | None) -> datetime.datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        return dt
    return dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)


def _to_naive_local(dt: datetime.datetime | None) -> datetime.datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        return dt
    return dt.astimezone().replace(tzinfo=None)


class NautilusBarIndexRepository:
    """Postgres repository for market_data.nautilus_bar_index."""

    def __init__(self, db: DatabasePool) -> None:
        self._db = db

    def get_by_symbol(
        self,
        symbol: str,
        bar_type: str,
    ) -> dict[tuple[int, int], NautilusBarIndexRecord]:
        with self._db.connection() as conn:
            rows = conn.execute(
                """
                SELECT
                    symbol, timeframe, venue, bar_type, year, month, status,
                    source_file_path, source_audited_at, catalog_file_path,
                    raw_bar_count, raw_first_bar_at, raw_last_bar_at,
                    catalog_bar_count, catalog_first_bar_at, catalog_last_bar_at,
                    mismatch_reason, error_message,
                    audited_at, transformed_at, updated_at
                FROM market_data.nautilus_bar_index
                WHERE symbol = %s AND bar_type = %s
                ORDER BY year, month
                """,
                (symbol, bar_type),
            ).fetchall()

        result: dict[tuple[int, int], NautilusBarIndexRecord] = {}
        for r in rows:
            rec = self._row_to_record(r)
            result[(rec.year, rec.month)] = rec
        return result

    def get_by_symbols(
        self,
        symbols: Sequence[str],
        bar_type_suffix: str | None = None,
        *,
        start_ym: tuple[int, int] | None = None,
        end_ym: tuple[int, int] | None = None,
    ) -> dict[tuple[str, str, int, int], NautilusBarIndexRecord]:
        if not symbols:
            return {}
        conditions: list[psycopg_sql.SQL] = [psycopg_sql.SQL("symbol = ANY(%s)")]
        params: list[object] = [list(symbols)]
        if bar_type_suffix is not None:
            suffix_with_dash = f"-{bar_type_suffix}"
            conditions.append(psycopg_sql.SQL("RIGHT(bar_type, %s) = %s"))
            params.extend([len(suffix_with_dash), suffix_with_dash])
        if start_ym is not None:
            conditions.append(psycopg_sql.SQL("(year, month) >= (%s, %s)"))
            params.extend([start_ym[0], start_ym[1]])
        if end_ym is not None:
            conditions.append(psycopg_sql.SQL("(year, month) <= (%s, %s)"))
            params.extend([end_ym[0], end_ym[1]])

        query = psycopg_sql.SQL(
            """
            SELECT
                symbol, timeframe, venue, bar_type, year, month, status,
                source_file_path, source_audited_at, catalog_file_path,
                raw_bar_count, raw_first_bar_at, raw_last_bar_at,
                catalog_bar_count, catalog_first_bar_at, catalog_last_bar_at,
                mismatch_reason, error_message,
                audited_at, transformed_at, updated_at
            FROM market_data.nautilus_bar_index
            WHERE {where_clause}
            ORDER BY symbol, year, month
            """
        ).format(where_clause=psycopg_sql.SQL(" AND ").join(conditions))

        with self._db.connection() as conn:
            rows = conn.execute(query, params).fetchall()

        out: dict[tuple[str, str, int, int], NautilusBarIndexRecord] = {}
        for r in rows:
            rec = self._row_to_record(r)
            out[(rec.symbol, rec.bar_type, rec.year, rec.month)] = rec
        return out

    def upsert(self, record: NautilusBarIndexRecord) -> None:
        updated_at = _to_naive_utc(record.updated_at) or datetime.datetime.now(
            datetime.timezone.utc
        ).replace(tzinfo=None)
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO market_data.nautilus_bar_index (
                    symbol, timeframe, venue, bar_type, year, month, status,
                    source_file_path, source_audited_at, catalog_file_path,
                    raw_bar_count, raw_first_bar_at, raw_last_bar_at,
                    catalog_bar_count, catalog_first_bar_at, catalog_last_bar_at,
                    mismatch_reason, error_message,
                    audited_at, transformed_at, updated_at
                )
                VALUES (
                    %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s,
                    %s, %s,
                    %s, %s, %s
                )
                ON CONFLICT (symbol, bar_type, year, month) DO UPDATE SET
                    timeframe            = EXCLUDED.timeframe,
                    venue                = EXCLUDED.venue,
                    status               = EXCLUDED.status,
                    source_file_path     = EXCLUDED.source_file_path,
                    source_audited_at    = EXCLUDED.source_audited_at,
                    catalog_file_path    = EXCLUDED.catalog_file_path,
                    raw_bar_count        = EXCLUDED.raw_bar_count,
                    raw_first_bar_at     = EXCLUDED.raw_first_bar_at,
                    raw_last_bar_at      = EXCLUDED.raw_last_bar_at,
                    catalog_bar_count    = EXCLUDED.catalog_bar_count,
                    catalog_first_bar_at = EXCLUDED.catalog_first_bar_at,
                    catalog_last_bar_at  = EXCLUDED.catalog_last_bar_at,
                    mismatch_reason      = EXCLUDED.mismatch_reason,
                    error_message        = EXCLUDED.error_message,
                    audited_at           = EXCLUDED.audited_at,
                    transformed_at       = EXCLUDED.transformed_at,
                    updated_at           = EXCLUDED.updated_at
                """,
                (
                    record.symbol,
                    record.timeframe,
                    record.venue,
                    record.bar_type,
                    record.year,
                    record.month,
                    record.status,
                    record.source_file_path,
                    _to_naive_local(record.source_audited_at),
                    record.catalog_file_path,
                    record.raw_bar_count,
                    _to_naive_utc(record.raw_first_bar_at),
                    _to_naive_utc(record.raw_last_bar_at),
                    record.catalog_bar_count,
                    _to_naive_utc(record.catalog_first_bar_at),
                    _to_naive_utc(record.catalog_last_bar_at),
                    record.mismatch_reason,
                    record.error_message,
                    _to_naive_local(record.audited_at),
                    _to_naive_local(record.transformed_at),
                    updated_at,
                ),
            )

    @staticmethod
    def _row_to_record(r: dict[str, object]) -> NautilusBarIndexRecord:
        return NautilusBarIndexRecord(
            symbol=str(r["symbol"]),
            timeframe=str(r["timeframe"]),
            venue=str(r["venue"]),
            bar_type=str(r["bar_type"]),
            year=int(r["year"]),  # type: ignore[arg-type]
            month=int(r["month"]),  # type: ignore[arg-type]
            status=str(r["status"]),  # type: ignore[arg-type]
            source_file_path=str(r["source_file_path"]),
            source_audited_at=_to_naive_local(r["source_audited_at"]),  # type: ignore[arg-type]
            catalog_file_path=(
                str(r["catalog_file_path"]) if r["catalog_file_path"] is not None else None
            ),
            raw_bar_count=(
                int(r["raw_bar_count"]) if r["raw_bar_count"] is not None else None  # type: ignore[arg-type]
            ),
            raw_first_bar_at=_to_naive_utc(r["raw_first_bar_at"]),  # type: ignore[arg-type]
            raw_last_bar_at=_to_naive_utc(r["raw_last_bar_at"]),  # type: ignore[arg-type]
            catalog_bar_count=(
                int(r["catalog_bar_count"]) if r["catalog_bar_count"] is not None else None  # type: ignore[arg-type]
            ),
            catalog_first_bar_at=_to_naive_utc(r["catalog_first_bar_at"]),  # type: ignore[arg-type]
            catalog_last_bar_at=_to_naive_utc(r["catalog_last_bar_at"]),  # type: ignore[arg-type]
            mismatch_reason=(
                str(r["mismatch_reason"]) if r["mismatch_reason"] is not None else None
            ),
            error_message=(
                str(r["error_message"]) if r["error_message"] is not None else None
            ),
            audited_at=_to_naive_local(r["audited_at"]),  # type: ignore[arg-type]
            transformed_at=_to_naive_local(r["transformed_at"]),  # type: ignore[arg-type]
            updated_at=_to_naive_local(r["updated_at"]) or datetime.datetime.now(),  # type: ignore[arg-type]
        )
