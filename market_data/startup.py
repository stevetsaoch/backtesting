from __future__ import annotations

from alpaca.trading.client import TradingClient
from alpaca.trading.enums import AssetClass

from config import ALPACA_CONFIG, POSTGRES_CONFIG
from market_data.asset.manager import AssetManager
from market_data.asset.repository import AssetRepository
from market_data.db import DatabasePool, init_schema
from market_data.schemas import AssetSyncResult


def startup_sync_assets(
    db: DatabasePool | None = None,
    asset_class: AssetClass = AssetClass.US_EQUITY,
) -> AssetSyncResult:
    """Initialize Postgres schema and sync Alpaca assets on system startup."""
    owns_pool = db is None
    pool = db if db is not None else DatabasePool(POSTGRES_CONFIG)
    if owns_pool:
        pool.open()
    try:
        init_schema(pool)
        client = TradingClient(
            api_key=ALPACA_CONFIG.api_key,
            secret_key=ALPACA_CONFIG.secret_key,
            raw_data=True,
        )
        manager = AssetManager(client=client, repository=AssetRepository(pool))
        return manager.sync(asset_class=asset_class)
    finally:
        if owns_pool:
            pool.close()


if __name__ == "__main__":
    res = startup_sync_assets()
    print(res.model_dump_json(indent=2))
