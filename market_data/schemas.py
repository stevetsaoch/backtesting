from __future__ import annotations

import enum
import datetime
from typing import Any
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field

from alpaca.trading.enums import AssetClass, AssetStatus


class MarketSession(str, enum.Enum):
    RTH = "rth"
    PRE = "pre"
    POST = "post"


class AssetFields(BaseModel):
    model_config = ConfigDict(extra="ignore", arbitrary_types_allowed=True)

    id: UUID
    symbol: str
    name: str | None = None
    exchange: str
    asset_class: AssetClass
    status: AssetStatus
    created_at: datetime.datetime = Field(default_factory=datetime.datetime.now)
    edited_at: datetime.datetime | None = None


class AssetSyncResult(BaseModel):
    total_fetched: int
    inserted: int
    updated: int
    unchanged: int
    synced_at: datetime.datetime = Field(default_factory=datetime.datetime.now)


class SystemStartupResult(BaseModel):
    data_dir: str
    data_dir_mount_point: str
    pgdata_dir: str
    pgdata_initialized_now: bool
    compose_file: str
    database_started: bool
    schema_initialized: bool
    asset_sync: AssetSyncResult | None = None
    calendar_sync: MarketCalendarSyncResult | None = None
    corporate_actions_sync: CorporateActionsSyncResult | None = None
    data_audit: DataAuditSummary | None = None


class MarketCalendarFields(BaseModel):
    date: datetime.date
    open: datetime.datetime
    close: datetime.datetime
    open_utc: datetime.datetime
    close_utc: datetime.datetime
    session_open: datetime.datetime | None = None
    session_close: datetime.datetime | None = None
    session_open_utc: datetime.datetime | None = None
    session_close_utc: datetime.datetime | None = None
    settlement_date: datetime.date | None = None
    created_at: datetime.datetime = Field(default_factory=datetime.datetime.now)
    edited_at: datetime.datetime | None = None


class MarketCalendarSyncResult(BaseModel):
    start_date: datetime.date
    end_date: datetime.date
    total_fetched: int
    inserted: int
    updated: int
    unchanged: int
    synced_at: datetime.datetime = Field(default_factory=datetime.datetime.now)


class CorporateActionFields(BaseModel):
    id: UUID
    symbol: str
    corporate_action_type: str
    cusip: str | None = None
    process_date: datetime.date | None = None
    ex_date: datetime.date | None = None
    effective_date: datetime.date | None = None
    record_date: datetime.date | None = None
    payable_date: datetime.date | None = None
    payload: dict[str, Any]
    created_at: datetime.datetime = Field(default_factory=datetime.datetime.now)
    edited_at: datetime.datetime | None = None


class CorporateActionsSyncResult(BaseModel):
    start_date: datetime.date
    end_date: datetime.date
    total_fetched: int
    inserted: int
    updated: int
    unchanged: int
    synced_at: datetime.datetime = Field(default_factory=datetime.datetime.now)


class BarIndexRecord(BaseModel):
    symbol: str
    timeframe: str
    year: int
    month: int
    started_at: datetime.datetime
    ended_at: datetime.datetime
    file_path: str
    is_checked: bool = False
    checked_at: datetime.datetime | None = None
    is_audited: bool = False
    audited_at: datetime.datetime | None = None


class SymbolAuditState(BaseModel):
    symbol: str
    timeframe: str
    last_checked_at: datetime.datetime | None = None
    last_audited_at: datetime.datetime | None = None
    has_no_data: bool = False
    is_inactive_complete: bool = False


class SymbolAuditResult(BaseModel):
    symbol: str
    timeframe: str
    checked: int = 0
    audited: int = 0
    skipped_already_audited: int = 0
    downloaded: int = 0
    replaced_on_mismatch: int = 0
    skipped_no_data: bool = False
    skipped_fresh: bool = False
    skipped_inactive_complete: bool = False
    error: str | None = None


class DataAuditSummary(BaseModel):
    timeframe: str
    symbols_total: int = 0
    symbols_processed: int = 0
    symbols_skipped_no_data: int = 0
    symbols_skipped_fresh: int = 0
    symbols_skipped_inactive_complete: int = 0
    symbols_failed: int = 0
    files_checked: int = 0
    files_audited: int = 0
    files_skipped_already_audited: int = 0
    files_downloaded: int = 0
    files_replaced_on_mismatch: int = 0
    failed_symbols: list[str] = Field(default_factory=list)


class IndexFields(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    year: str
    month: str
    symbol: str
    timeframe: str
    started_at: datetime.datetime
    ended_at: datetime.datetime
    file_path: str


class AggregatedDataRawMonthlyFields(BaseModel):
    symbol: str
    year: str
    month: str
    started_at: datetime.datetime
    ended_at: datetime.datetime
    session: MarketSession
    highest_price: float
    lowest_price: float
    trading_volume: float
    trading_value: float
    avg_trading_value: float
    avg_trading_volume: float
    created_at: datetime.datetime = Field(default_factory=datetime.datetime.now)
    edited_at: datetime.datetime | None = None


class AggregatedDataRawDailyFields(BaseModel):
    symbol: str
    year: str
    month: str
    day: str
    started_at: datetime.datetime
    ended_at: datetime.datetime
    session: MarketSession
    highest_price: float
    lowest_price: float
    trading_volume: float
    trading_value: float
    avg_trading_value: float
    avg_trading_volume: float
    created_at: datetime.datetime = Field(default_factory=datetime.datetime.now)
    edited_at: datetime.datetime | None = None
