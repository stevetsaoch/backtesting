from __future__ import annotations

import datetime
from collections.abc import Sequence
from uuid import UUID

from alpaca.trading.client import TradingClient
from alpaca.trading.enums import AssetClass, AssetStatus
from alpaca.trading.requests import GetAssetsRequest
from loguru import logger

from market_data.asset.repository import AssetRepository
from market_data.schemas import AssetFields, AssetSyncResult


def _enum_str(value: str | AssetClass | AssetStatus | None) -> str | None:
    if value is None:
        return None
    return str(getattr(value, "value", value))


class AssetManager:
    """Fetches assets from Alpaca and persists them into Postgres via AssetRepository."""

    def __init__(
        self,
        client: TradingClient,
        repository: AssetRepository,
    ) -> None:
        self._client = client
        self._repository = repository

    def sync(
        self,
        asset_class: AssetClass = AssetClass.US_EQUITY,
        statuses: Sequence[AssetStatus] = (
            AssetStatus.ACTIVE,
            AssetStatus.INACTIVE,
        ),
    ) -> AssetSyncResult:
        now = datetime.datetime.now(datetime.timezone.utc)
        deduped: dict[UUID, AssetFields] = {}

        for status in statuses:
            raw_assets = self._client.get_all_assets(
                GetAssetsRequest(asset_class=asset_class, status=status)
            )
            if isinstance(raw_assets, dict):
                continue
            for item in raw_assets:
                data = (
                    item
                    if isinstance(item, dict)
                    else item.model_dump(mode="python")
                )
                raw_id = data["id"]
                asset_id = raw_id if isinstance(raw_id, UUID) else UUID(str(raw_id))
                raw_class = data.get("asset_class") or data.get("class") or asset_class
                record = AssetFields(
                    id=asset_id,
                    symbol=str(data["symbol"]),
                    name=data.get("name"),
                    exchange=str(getattr(data["exchange"], "value", data["exchange"])),
                    asset_class=AssetClass(getattr(raw_class, "value", raw_class)),
                    status=AssetStatus(
                        getattr(data["status"], "value", data["status"])
                    ),
                    created_at=now,
                    edited_at=None,
                )
                deduped[record.id] = record

        result = self._repository.upsert_many(list(deduped.values()))
        logger.info(
            "Asset sync complete ({}): fetched={}, inserted={}, updated={}, unchanged={}",
            asset_class.value,
            result.total_fetched,
            result.inserted,
            result.updated,
            result.unchanged,
        )
        return result

    def get_symbols(
        self,
        exchanges: Sequence[str] | None = None,
        status: AssetStatus | str | None = None,
        statuses: Sequence[AssetStatus | str] | None = None,
        asset_class: AssetClass | str | None = None,
    ) -> list[str]:
        norm_statuses = (
            [s for item in statuses if (s := _enum_str(item)) is not None]
            if statuses is not None
            else None
        )
        return self._repository.get_symbols(
            exchanges=exchanges,
            status=_enum_str(status),
            statuses=norm_statuses,
            asset_class=_enum_str(asset_class),
        )
