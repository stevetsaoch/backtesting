from __future__ import annotations

import unittest
from typing import Any
from uuid import UUID, uuid4

from alpaca.trading.enums import AssetClass, AssetStatus
from pydantic import BaseModel

from config import POSTGRES_CONFIG
from market_data.asset.manager import AssetManager
from market_data.asset.repository import AssetRepository
from market_data.db import DatabasePool, init_schema


class _FakeAlpacaAsset(BaseModel):
    id: UUID
    symbol: str
    name: str | None
    exchange: str
    asset_class: AssetClass
    status: AssetStatus


class _FakeTradingClient:
    def __init__(self, assets: list[_FakeAlpacaAsset]) -> None:
        self._assets = assets

    def get_all_assets(self, request: Any) -> list[_FakeAlpacaAsset]:
        return [
            a
            for a in self._assets
            if a.asset_class == request.asset_class and a.status == request.status
        ]


class AssetSyncTest(unittest.TestCase):
    db: DatabasePool

    @classmethod
    def setUpClass(cls) -> None:
        cls.db = DatabasePool(POSTGRES_CONFIG)
        cls.db.open()
        init_schema(cls.db)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.db.close()

    def setUp(self) -> None:
        self.repo = AssetRepository(self.db)
        self.test_ids = [uuid4(), uuid4()]

    def tearDown(self) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                "DELETE FROM market_data.assets WHERE id = ANY(%s)",
                (self.test_ids,),
            )

    def test_insert_noop_and_status_update(self) -> None:
        a1 = _FakeAlpacaAsset(
            id=self.test_ids[0],
            symbol="__TEST_A1__",
            name="Test One",
            exchange="NASDAQ",
            asset_class=AssetClass.US_EQUITY,
            status=AssetStatus.ACTIVE,
        )
        a2 = _FakeAlpacaAsset(
            id=self.test_ids[1],
            symbol="__TEST_A2__",
            name="Test Two",
            exchange="NYSE",
            asset_class=AssetClass.US_EQUITY,
            status=AssetStatus.INACTIVE,
        )

        # 1. Initial sync inserts both with edited_at = NULL
        mgr = AssetManager(
            client=_FakeTradingClient([a1, a2]),  # type: ignore[arg-type]
            repository=self.repo,
        )
        r1 = mgr.sync()
        self.assertEqual(r1.total_fetched, 2)
        self.assertEqual(r1.inserted, 2)
        self.assertEqual(r1.updated, 0)
        self.assertEqual(r1.unchanged, 0)

        with self.db.connection() as conn:
            row1 = conn.execute(
                "SELECT status, created_at, edited_at FROM market_data.assets WHERE id = %s",
                (a1.id,),
            ).fetchone()
        assert row1 is not None
        self.assertEqual(row1["status"], "active")
        self.assertIsNone(row1["created_at"].tzinfo)
        self.assertIsNone(row1["edited_at"])

        # 2. Re-sync with identical data: 0 inserted, 0 updated, 2 unchanged
        r2 = mgr.sync()
        self.assertEqual(r2.inserted, 0)
        self.assertEqual(r2.updated, 0)
        self.assertEqual(r2.unchanged, 2)

        # 3. Flip a1 status active -> inactive: 1 updated, edited_at populated
        a1_inactive = a1.model_copy(update={"status": AssetStatus.INACTIVE})
        mgr_updated = AssetManager(
            client=_FakeTradingClient([a1_inactive, a2]),  # type: ignore[arg-type]
            repository=self.repo,
        )
        r3 = mgr_updated.sync()
        self.assertEqual(r3.inserted, 0)
        self.assertEqual(r3.updated, 1)
        self.assertEqual(r3.unchanged, 1)

        with self.db.connection() as conn:
            row1_after = conn.execute(
                "SELECT status, edited_at FROM market_data.assets WHERE id = %s",
                (a1.id,),
            ).fetchone()
            row2_after = conn.execute(
                "SELECT status, edited_at FROM market_data.assets WHERE id = %s",
                (a2.id,),
            ).fetchone()
        assert row1_after is not None and row2_after is not None
        self.assertEqual(row1_after["status"], "inactive")
        self.assertIsNotNone(row1_after["edited_at"])
        self.assertIsNone(row1_after["edited_at"].tzinfo)
        self.assertIsNone(row2_after["edited_at"])

        # 4. get_symbols respects exchange and status filter
        symbols = mgr_updated.get_symbols(
            exchanges=["NASDAQ"], status=AssetStatus.INACTIVE
        )
        self.assertIn("__TEST_A1__", symbols)
        self.assertNotIn("__TEST_A2__", symbols)


if __name__ == "__main__":
    unittest.main()
