from __future__ import annotations

import datetime
import json
from collections.abc import Sequence

from psycopg import sql as psql

from market_data.db.pool import DatabasePool
from market_data.schemas import CorporateActionFields, CorporateActionsSyncResult


def _to_naive_local(dt: datetime.datetime | None) -> datetime.datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        return dt
    return dt.astimezone().replace(tzinfo=None)


class CorporateActionsRepository:
    """Postgres repository for market_data.corporate_actions using bulk COPY + set-based upsert."""

    def __init__(self, db: DatabasePool) -> None:
        self._db = db

    def get_max_process_date(self) -> datetime.date | None:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT MAX(process_date) AS max_date FROM market_data.corporate_actions"
            ).fetchone()
        if row is None or row["max_date"] is None:
            return None
        val = row["max_date"]
        return val if isinstance(val, datetime.date) else datetime.date.fromisoformat(str(val)[:10])

    def upsert_many(
        self,
        records: Sequence[CorporateActionFields],
        *,
        start_date: datetime.date,
        end_date: datetime.date,
    ) -> CorporateActionsSyncResult:
        now = datetime.datetime.now()
        if not records:
            return CorporateActionsSyncResult(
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
                    CREATE TEMP TABLE _staging_corporate_actions (
                        LIKE market_data.corporate_actions
                    ) ON COMMIT DROP
                    """
                )
                with cur.copy(
                    """
                    COPY _staging_corporate_actions (
                        id, symbol, corporate_action_type, cusip,
                        process_date, ex_date, effective_date, record_date, payable_date,
                        payload, created_at, edited_at
                    ) FROM STDIN
                    """
                ) as copy:
                    for r in records:
                        copy.write_row(
                            (
                                r.id,
                                r.symbol,
                                r.corporate_action_type,
                                r.cusip,
                                r.process_date,
                                r.ex_date,
                                r.effective_date,
                                r.record_date,
                                r.payable_date,
                                json.dumps(r.payload, sort_keys=True, default=str),
                                _to_naive_local(r.created_at),
                                _to_naive_local(r.edited_at),
                            )
                        )

                rows = cur.execute(
                    """
                    INSERT INTO market_data.corporate_actions (
                        id, symbol, corporate_action_type, cusip,
                        process_date, ex_date, effective_date, record_date, payable_date,
                        payload, created_at, edited_at
                    )
                    SELECT
                        id, symbol, corporate_action_type, cusip,
                        process_date, ex_date, effective_date, record_date, payable_date,
                        payload, created_at, edited_at
                    FROM _staging_corporate_actions
                    ON CONFLICT (id, symbol) DO UPDATE SET
                        corporate_action_type = EXCLUDED.corporate_action_type,
                        cusip                 = EXCLUDED.cusip,
                        process_date          = EXCLUDED.process_date,
                        ex_date               = EXCLUDED.ex_date,
                        effective_date        = EXCLUDED.effective_date,
                        record_date           = EXCLUDED.record_date,
                        payable_date          = EXCLUDED.payable_date,
                        payload               = EXCLUDED.payload,
                        edited_at             = %s
                    WHERE
                        market_data.corporate_actions.corporate_action_type IS DISTINCT FROM EXCLUDED.corporate_action_type OR
                        market_data.corporate_actions.cusip                 IS DISTINCT FROM EXCLUDED.cusip OR
                        market_data.corporate_actions.process_date          IS DISTINCT FROM EXCLUDED.process_date OR
                        market_data.corporate_actions.ex_date               IS DISTINCT FROM EXCLUDED.ex_date OR
                        market_data.corporate_actions.effective_date        IS DISTINCT FROM EXCLUDED.effective_date OR
                        market_data.corporate_actions.record_date           IS DISTINCT FROM EXCLUDED.record_date OR
                        market_data.corporate_actions.payable_date          IS DISTINCT FROM EXCLUDED.payable_date OR
                        market_data.corporate_actions.payload               IS DISTINCT FROM EXCLUDED.payload
                    RETURNING (xmax = 0) AS is_insert
                    """,
                    (now,),
                ).fetchall()

        inserted = sum(1 for r in rows if r["is_insert"])
        updated = len(rows) - inserted
        unchanged = len(records) - len(rows)
        return CorporateActionsSyncResult(
            start_date=start_date,
            end_date=end_date,
            total_fetched=len(records),
            inserted=inserted,
            updated=updated,
            unchanged=unchanged,
            synced_at=now,
        )

    def get_by_symbol(
        self,
        symbol: str,
        action_types: Sequence[str] | None = None,
    ) -> list[CorporateActionFields]:
        clauses: list[psql.Composable] = [psql.SQL("symbol = %s")]
        params: list[object] = [symbol]
        if action_types:
            clauses.append(psql.SQL("corporate_action_type = ANY(%s)"))
            params.append(list(action_types))

        query = psql.SQL(
            """
            SELECT
                id, symbol, corporate_action_type, cusip,
                process_date, ex_date, effective_date, record_date, payable_date,
                payload, created_at, edited_at
            FROM market_data.corporate_actions
            WHERE {}
            ORDER BY process_date, id
            """
        ).format(psql.SQL(" AND ").join(clauses))

        with self._db.connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [CorporateActionFields(**r) for r in rows]

    def get_by_symbols_in_range(
        self,
        symbols: Sequence[str],
        start_date: datetime.date,
        end_date: datetime.date,
        action_types: Sequence[str] | None = None,
    ) -> list[CorporateActionFields]:
        """Return corporate actions for symbols with any relevant event date in [start_date, end_date]."""
        if not symbols:
            return []
        clauses: list[psql.Composable] = [
            psql.SQL("symbol = ANY(%s)"),
            psql.SQL(
                "(COALESCE(ex_date, effective_date, process_date) >= %s "
                "AND COALESCE(ex_date, effective_date, process_date) <= %s)"
            ),
        ]
        params: list[object] = [list(symbols), start_date, end_date]
        if action_types:
            clauses.append(psql.SQL("corporate_action_type = ANY(%s)"))
            params.append(list(action_types))

        query = psql.SQL(
            """
            SELECT
                id, symbol, corporate_action_type, cusip,
                process_date, ex_date, effective_date, record_date, payable_date,
                payload, created_at, edited_at
            FROM market_data.corporate_actions
            WHERE {}
            ORDER BY symbol, COALESCE(ex_date, effective_date, process_date), id
            """
        ).format(psql.SQL(" AND ").join(clauses))

        with self._db.connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [CorporateActionFields(**r) for r in rows]
