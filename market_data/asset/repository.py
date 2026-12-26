from __future__ import annotations

import datetime
from collections.abc import Sequence

from psycopg import sql as psql

from market_data.db.pool import DatabasePool
from market_data.schemas import AssetFields, AssetSyncResult


def _to_naive_local(dt: datetime.datetime) -> datetime.datetime:
    """Strip timezone info, converting tz-aware datetimes to current local time."""
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        return dt
    return dt.astimezone().replace(tzinfo=None)


def _enum_val(val: object) -> str:
    return str(getattr(val, "value", val))


class AssetRepository:
    """Postgres repository for market_data.assets using bulk COPY + set-based upsert."""

    def __init__(self, db: DatabasePool) -> None:
        self._db = db

    def upsert_many(self, assets: Sequence[AssetFields]) -> AssetSyncResult:
        now = datetime.datetime.now()
        if not assets:
            return AssetSyncResult(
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
                    CREATE TEMP TABLE _staging_assets (
                        LIKE market_data.assets
                    ) ON COMMIT DROP
                    """
                )
                with cur.copy(
                    """
                    COPY _staging_assets (
                        id, symbol, name, exchange, asset_class, status, created_at, edited_at
                    ) FROM STDIN
                    """
                ) as copy:
                    for a in assets:
                        copy.write_row(
                            (
                                a.id,
                                a.symbol,
                                a.name,
                                _enum_val(a.exchange),
                                _enum_val(a.asset_class),
                                _enum_val(a.status),
                                _to_naive_local(a.created_at),
                                _to_naive_local(a.edited_at) if a.edited_at else None,
                            )
                        )

                rows = cur.execute(
                    """
                    INSERT INTO market_data.assets (
                        id, symbol, name, exchange, asset_class, status, created_at, edited_at
                    )
                    SELECT
                        id, symbol, name, exchange, asset_class, status, created_at, edited_at
                    FROM _staging_assets
                    ON CONFLICT (id) DO UPDATE SET
                        symbol      = EXCLUDED.symbol,
                        name        = EXCLUDED.name,
                        exchange    = EXCLUDED.exchange,
                        asset_class = EXCLUDED.asset_class,
                        status      = EXCLUDED.status,
                        edited_at   = %s
                    WHERE
                        market_data.assets.symbol      IS DISTINCT FROM EXCLUDED.symbol OR
                        market_data.assets.name        IS DISTINCT FROM EXCLUDED.name OR
                        market_data.assets.exchange    IS DISTINCT FROM EXCLUDED.exchange OR
                        market_data.assets.asset_class IS DISTINCT FROM EXCLUDED.asset_class OR
                        market_data.assets.status      IS DISTINCT FROM EXCLUDED.status
                    RETURNING (xmax = 0) AS is_insert
                    """,
                    (now,),
                ).fetchall()

        inserted = sum(1 for r in rows if r["is_insert"])
        updated = len(rows) - inserted
        unchanged = len(assets) - len(rows)
        return AssetSyncResult(
            total_fetched=len(assets),
            inserted=inserted,
            updated=updated,
            unchanged=unchanged,
            synced_at=now,
        )

    def get_symbols(
        self,
        exchanges: Sequence[str] | None = None,
        status: str | None = None,
        statuses: Sequence[str] | None = None,
        asset_class: str | None = None,
    ) -> list[str]:
        clauses: list[psql.Composable] = []
        params: list[object] = []

        if exchanges:
            clauses.append(psql.SQL("exchange = ANY(%s)"))
            params.append(list(exchanges))
        if statuses:
            clauses.append(psql.SQL("status = ANY(%s)"))
            params.append(list(statuses))
        elif status is not None:
            clauses.append(psql.SQL("status = %s"))
            params.append(status)
        if asset_class is not None:
            clauses.append(psql.SQL("asset_class = %s"))
            params.append(asset_class)

        where = (
            psql.SQL("WHERE ") + psql.SQL(" AND ").join(clauses)
            if clauses
            else psql.SQL("")
        )
        query = psql.SQL(
            "SELECT DISTINCT symbol FROM market_data.assets {} ORDER BY symbol"
        ).format(where)

        with self._db.connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [str(r["symbol"]) for r in rows]

    def get_symbol_statuses(
        self,
        exchanges: Sequence[str] | None = None,
        statuses: Sequence[str] | None = None,
        asset_class: str | None = None,
    ) -> dict[str, str]:
        """Return {symbol: status} where 'active' wins if a symbol has both active & inactive rows."""
        clauses: list[psql.Composable] = []
        params: list[object] = []

        if exchanges:
            clauses.append(psql.SQL("exchange = ANY(%s)"))
            params.append(list(exchanges))
        if statuses:
            clauses.append(psql.SQL("status = ANY(%s)"))
            params.append(list(statuses))
        if asset_class is not None:
            clauses.append(psql.SQL("asset_class = %s"))
            params.append(asset_class)

        where = (
            psql.SQL("WHERE ") + psql.SQL(" AND ").join(clauses)
            if clauses
            else psql.SQL("")
        )
        query = psql.SQL(
            """
            SELECT symbol,
                   BOOL_OR(status = 'active') AS has_active
            FROM market_data.assets
            {}
            GROUP BY symbol
            ORDER BY symbol
            """
        ).format(where)

        with self._db.connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return {
            str(r["symbol"]): ("active" if r["has_active"] else "inactive")
            for r in rows
        }

    def count_by_status(self) -> dict[str, int]:
        with self._db.connection() as conn:
            rows = conn.execute(
                """
                SELECT status, COUNT(*)::int AS cnt
                FROM market_data.assets
                GROUP BY status
                ORDER BY status
                """
            ).fetchall()
        return {str(r["status"]): int(r["cnt"]) for r in rows}
