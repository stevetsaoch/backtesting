from __future__ import annotations

from pathlib import Path

from config import POSTGRES_CONFIG
from market_data.db.pool import DatabasePool

INIT_SQL_PATH = Path(__file__).parent / "init.sql"


def init_schema(db: DatabasePool, sql_path: Path = INIT_SQL_PATH) -> None:
    sql = sql_path.read_text(encoding="utf-8")
    with db.transaction() as conn:
        conn.execute(sql)  # type: ignore[arg-type]


if __name__ == "__main__":
    with DatabasePool(POSTGRES_CONFIG) as db:
        init_schema(db)
    print("Schema initialized: market_data.assets, market_data.bar_index")
