from __future__ import annotations

import enum
import datetime
from typing import Any, Literal
from uuid import UUID
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from alpaca.trading.enums import AssetClass, AssetStatus


class MarketSession(str, enum.Enum):
    OVERNIGHT = "overnight"
    PRE = "pre"
    RTH = "rth"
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
    data_summary: SummaryRunReport | None = None


class MarketCalendarFields(BaseModel):
    timezone: str = "America/New_York"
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


NautilusTransformStatus = Literal[
    "transformed",
    "audited_match",
    "replaced",
    "failed",
    "skipped_empty",
    "missing_raw",
]


class NautilusBarIndexRecord(BaseModel):
    symbol: str
    timeframe: str
    venue: str
    bar_type: str
    year: int
    month: int
    status: NautilusTransformStatus
    source_file_path: str
    source_audited_at: datetime.datetime | None = None
    catalog_file_path: str | None = None
    raw_bar_count: int | None = None
    raw_first_bar_at: datetime.datetime | None = None
    raw_last_bar_at: datetime.datetime | None = None
    catalog_bar_count: int | None = None
    catalog_first_bar_at: datetime.datetime | None = None
    catalog_last_bar_at: datetime.datetime | None = None
    mismatch_reason: str | None = None
    error_message: str | None = None
    audited_at: datetime.datetime | None = None
    transformed_at: datetime.datetime | None = None
    updated_at: datetime.datetime = Field(default_factory=datetime.datetime.now)


class SymbolTransformResult(BaseModel):
    symbol: str
    timeframe: str
    bar_type: str
    transformed: int = 0
    audited_match: int = 0
    replaced: int = 0
    skipped_up_to_date: int = 0
    skipped_empty: int = 0
    missing_raw: int = 0
    failed: int = 0
    errors: list[str] = Field(default_factory=list)


class CatalogTransformSummary(BaseModel):
    catalog_path: str
    venue: str
    timeframe: str
    dry_run: bool = False
    symbols_total: int = 0
    symbols_processed: int = 0
    symbols_with_errors: int = 0
    months_total: int = 0
    months_transformed: int = 0
    months_audited_match: int = 0
    months_replaced: int = 0
    months_skipped_up_to_date: int = 0
    months_skipped_empty: int = 0
    months_missing_raw: int = 0
    months_failed: int = 0
    failed_items: list[str] = Field(default_factory=list)


class RepairTargetGroupResult(BaseModel):
    timeframe: str
    venue: str
    targeted_months: int = 0
    targeted_symbols: int = 0
    expanded_months: int = 0
    audit_summary: DataAuditSummary | None = None
    transform_summary: CatalogTransformSummary | None = None
    remaining_failed: list[str] = Field(default_factory=list)
    spanning_catalog_items: list[str] = Field(default_factory=list)


class RepairErrorsSummary(BaseModel):
    dry_run: bool = False
    targeted_count: int = 0
    targeted_symbols: int = 0
    expanded_months: int = 0
    groups: list[RepairTargetGroupResult] = Field(default_factory=list)
    audit_files_downloaded: int = 0
    audit_files_audited: int = 0
    audit_files_replaced: int = 0
    audit_symbols_failed: int = 0
    transform_months_transformed: int = 0
    transform_months_audited_match: int = 0
    transform_months_replaced: int = 0
    transform_months_skipped_empty: int = 0
    transform_months_missing_raw: int = 0
    transform_months_failed: int = 0
    remaining_failed: list[str] = Field(default_factory=list)
    spanning_catalog_items: list[str] = Field(default_factory=list)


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


class SummaryIndexRecord(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    timezone: str = "America/New_York"
    timeframe: str
    source_timeframe: str
    year: int
    month: int
    started_at_local: datetime.datetime = Field(
        validation_alias=AliasChoices("started_at_local", "started_at_et")
    )
    ended_at_local: datetime.datetime = Field(
        validation_alias=AliasChoices("ended_at_local", "ended_at_et")
    )
    started_at_utc: datetime.datetime
    ended_at_utc: datetime.datetime
    output_file_path: str
    source_file_count: int = 0
    source_max_audited_at: datetime.datetime | None = None
    row_count: int = 0
    symbol_count: int = 0
    built_at: datetime.datetime = Field(default_factory=datetime.datetime.now)
    updated_at: datetime.datetime = Field(default_factory=datetime.datetime.now)


class SummarySymbolRecord(BaseModel):
    timezone: str = "America/New_York"
    timeframe: str
    year: int
    month: int
    symbol: str
    row_count: int = 0
    updated_at: datetime.datetime = Field(default_factory=datetime.datetime.now)


class MonthSummaryResult(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    timezone: str = "America/New_York"
    timeframe: str
    year: int
    month: int
    status: Literal[
        "built",
        "skipped_up_to_date",
        "skipped_protected",
        "skipped_empty",
        "failed",
    ]
    started_at_local: datetime.datetime | None = Field(
        default=None,
        validation_alias=AliasChoices("started_at_local", "started_at_et"),
    )
    ended_at_local: datetime.datetime | None = Field(
        default=None,
        validation_alias=AliasChoices("ended_at_local", "ended_at_et"),
    )
    started_at_utc: datetime.datetime | None = None
    ended_at_utc: datetime.datetime | None = None
    output_file_path: str | None = None
    source_file_count: int = 0
    row_count: int = 0
    symbol_count: int = 0
    error_message: str | None = None


class SummaryRunReport(BaseModel):
    summary_dir: str
    timezone: str = "America/New_York"
    timezone_slug: str = "new_york"
    source_timeframe: str
    assignments: dict[str, list[str]] = Field(default_factory=dict)
    jobs: list[str] = Field(default_factory=list)
    dry_run: bool = False
    index_tracking_enabled: bool = True
    months_total: int = 0
    months_built: int = 0
    months_skipped_up_to_date: int = 0
    months_skipped_protected: int = 0
    months_skipped_empty: int = 0
    months_failed: int = 0
    failed_items: list[str] = Field(default_factory=list)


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
