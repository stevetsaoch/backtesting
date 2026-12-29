from __future__ import annotations

import datetime
from collections.abc import Sequence

from psycopg import sql as psql

from market_data.db.pool import DatabasePool
from market_data.schemas import SummaryIndexRecord, SummaryStatus

_VALID_STATUSES: frozenset[str] = frozenset({"completed", "skipped_empty", "failed"})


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


def _as_int(val: object, *, field: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise TypeError(f"Expected int for {field}, got {type(val).__name__}")
    return val


def _as_opt_datetime(val: object, *, field: str) -> datetime.datetime | None:
    if val is None:
        return None
    if not isinstance(val, datetime.datetime):
        raise TypeError(f"Expected datetime for {field}, got {type(val).__name__}")
    return val


def _as_status(val: object) -> SummaryStatus:
    s = str(val)
    if s not in _VALID_STATUSES:
        raise ValueError(f"Invalid summary status in database: {s!r}")
    return s  # type: ignore[return-value]


class SummaryIndexRepository:
    """Postgres repository for ``market_data.summary_index``."""

    def __init__(self, db: DatabasePool) -> None:
        self._db = db

    def get_by_summary(
        self,
        summary_name: str,
    ) -> dict[tuple[int, int], SummaryIndexRecord]:
        with self._db.connection() as conn:
            rows = conn.execute(
                """
                SELECT
                    summary_name, source_timeframe, year, month, status,
                    started_at_utc, ended_at_utc, output_file_path,
                    source_file_count, source_max_audited_at,
                    row_count, symbol_count, error_message,
                    built_at, updated_at
                FROM market_data.summary_index
                WHERE summary_name = %s
                ORDER BY year, month
                """,
                (summary_name,),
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
        summary_names: Sequence[str] | None = None,
    ) -> dict[str, SummaryIndexRecord]:
        if summary_names is not None and len(summary_names) == 0:
            return {}

        conditions: list[psql.Composable] = [
            psql.SQL("year = %s"),
            psql.SQL("month = %s"),
        ]
        params: list[object] = [year, month]
        if summary_names is not None:
            conditions.append(psql.SQL("summary_name = ANY(%s)"))
            params.append(list(summary_names))

        query = psql.SQL(
            """
            SELECT
                summary_name, source_timeframe, year, month, status,
                started_at_utc, ended_at_utc, output_file_path,
                source_file_count, source_max_audited_at,
                row_count, symbol_count, error_message,
                built_at, updated_at
            FROM market_data.summary_index
            WHERE {where_clause}
            ORDER BY summary_name
            """
        ).format(where_clause=psql.SQL(" AND ").join(conditions))

        with self._db.connection() as conn:
            rows = conn.execute(query, params).fetchall()

        out: dict[str, SummaryIndexRecord] = {}
        for r in rows:
            rec = self._row_to_record(r)
            out[rec.summary_name] = rec
        return out

    def get_range(
        self,
        summary_name: str,
        *,
        start_ym: tuple[int, int] | None = None,
        end_ym: tuple[int, int] | None = None,
    ) -> list[SummaryIndexRecord]:
        conditions: list[psql.Composable] = [psql.SQL("summary_name = %s")]
        params: list[object] = [summary_name]
        if start_ym is not None:
            conditions.append(psql.SQL("(year, month) >= (%s, %s)"))
            params.extend([start_ym[0], start_ym[1]])
        if end_ym is not None:
            conditions.append(psql.SQL("(year, month) <= (%s, %s)"))
            params.extend([end_ym[0], end_ym[1]])

        query = psql.SQL(
            """
            SELECT
                summary_name, source_timeframe, year, month, status,
                started_at_utc, ended_at_utc, output_file_path,
                source_file_count, source_max_audited_at,
                row_count, symbol_count, error_message,
                built_at, updated_at
            FROM market_data.summary_index
            WHERE {where_clause}
            ORDER BY year, month
            """
        ).format(where_clause=psql.SQL(" AND ").join(conditions))

        with self._db.connection() as conn:
            rows = conn.execute(query, params).fetchall()

        return [self._row_to_record(r) for r in rows]

    def upsert(self, record: SummaryIndexRecord) -> None:
        updated_at = _to_naive_local(record.updated_at) or datetime.datetime.now()
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO market_data.summary_index (
                    summary_name, source_timeframe, year, month, status,
                    started_at_utc, ended_at_utc, output_file_path,
                    source_file_count, source_max_audited_at,
                    row_count, symbol_count, error_message,
                    built_at, updated_at
                )
                VALUES (
                    %s, %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s,
                    %s, %s, %s,
                    %s, %s
                )
                ON CONFLICT (summary_name, year, month) DO UPDATE SET
                    source_timeframe      = EXCLUDED.source_timeframe,
                    status                = EXCLUDED.status,
                    started_at_utc        = EXCLUDED.started_at_utc,
                    ended_at_utc          = EXCLUDED.ended_at_utc,
                    output_file_path      = EXCLUDED.output_file_path,
                    source_file_count     = EXCLUDED.source_file_count,
                    source_max_audited_at = EXCLUDED.source_max_audited_at,
                    row_count             = EXCLUDED.row_count,
                    symbol_count          = EXCLUDED.symbol_count,
                    error_message         = EXCLUDED.error_message,
                    built_at              = EXCLUDED.built_at,
                    updated_at            = EXCLUDED.updated_at
                """,
                (
                    record.summary_name,
                    record.source_timeframe,
                    record.year,
                    record.month,
                    record.status,
                    _to_naive_utc(record.started_at_utc),
                    _to_naive_utc(record.ended_at_utc),
                    record.output_file_path,
                    record.source_file_count,
                    _to_naive_local(record.source_max_audited_at),
                    record.row_count,
                    record.symbol_count,
                    record.error_message,
                    _to_naive_local(record.built_at),
                    updated_at,
                ),
            )

    @staticmethod
    def _row_to_record(r: dict[str, object]) -> SummaryIndexRecord:
        return SummaryIndexRecord(
            summary_name=str(r["summary_name"]),
            source_timeframe=str(r["source_timeframe"]),
            year=_as_int(r["year"], field="year"),
            month=_as_int(r["month"], field="month"),
            status=_as_status(r["status"]),
            started_at_utc=_to_naive_utc(
                _as_opt_datetime(r["started_at_utc"], field="started_at_utc")
            ),
            ended_at_utc=_to_naive_utc(
                _as_opt_datetime(r["ended_at_utc"], field="ended_at_utc")
            ),
            output_file_path=(
                str(r["output_file_path"])
                if r["output_file_path"] is not None
                else None
            ),
            source_file_count=_as_int(r["source_file_count"], field="source_file_count"),
            source_max_audited_at=_to_naive_local(
                _as_opt_datetime(
                    r["source_max_audited_at"], field="source_max_audited_at"
                )
            ),
            row_count=_as_int(r["row_count"], field="row_count"),
            symbol_count=_as_int(r["symbol_count"], field="symbol_count"),
            error_message=(
                str(r["error_message"]) if r["error_message"] is not None else None
            ),
            built_at=_to_naive_local(
                _as_opt_datetime(r["built_at"], field="built_at")
            ),
            updated_at=_to_naive_local(
                _as_opt_datetime(r["updated_at"], field="updated_at")
            )
            or datetime.datetime.now(),
        )
