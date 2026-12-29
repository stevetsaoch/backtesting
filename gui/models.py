"""Pydantic DTOs for the NiceGUI + Plotly viewer."""

from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

UNIT_LABELS = {
    "MINUTE": "m",
    "HOUR": "h",
    "DAY": "d",
}

FilterOperator = Literal[">", ">=", "<", "<=", "==", "!="]


class BarTypeRef(BaseModel):
    bar_type_str: str
    instrument_id: str
    symbol: str
    venue: str
    step: int
    unit: str

    @property
    def timeframe_label(self) -> str:
        suffix = UNIT_LABELS.get(self.unit, self.unit.lower())
        return f"{self.step}{suffix}"

    @property
    def bar_spec_requirement(self) -> str:
        return f"{self.step}-{self.unit}"


class CandlePoint(BaseModel):
    ts_ns: int
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float


class IndicatorSeries(BaseModel):
    name: str
    label: str = ""
    pane: Literal["main", "sub"]
    timestamps: list[datetime] = Field(default_factory=list)
    values: list[float] = Field(default_factory=list)
    color: str = "#f5b041"
    unit: str = ""


class FilterRule(BaseModel):
    field: str
    operator: FilterOperator
    threshold: float
    enabled: bool = True


class FilterSummary(BaseModel):
    total_bars: int = 0
    matched_bars: int = 0
    matched_timestamps: list[datetime] = Field(default_factory=list)
    matched_mask: list[bool] = Field(default_factory=list)
    highlight_prices: list[float] = Field(default_factory=list)
    rules_applied: list[FilterRule] = Field(default_factory=list)


EventCategory = Literal["lifecycle", "funnel", "order", "position"]
TraceIdField = Literal["trade_id", "client_order_id", "position_id"]

EVENT_CATEGORY_ORDER: tuple[EventCategory, ...] = (
    "lifecycle",
    "funnel",
    "order",
    "position",
)

CATEGORY_LABELS: dict[EventCategory, str] = {
    "lifecycle": "Lifecycle",
    "funnel": "Funnel",
    "order": "Order",
    "position": "Position & Account",
}

EVENT_TYPE_CATEGORIES: dict[str, EventCategory] = {
    # Lifecycle
    "mission_started": "lifecycle",
    "mission_ended": "lifecycle",
    "session_started": "lifecycle",
    "session_ended": "lifecycle",
    # Screening & Opportunity Funnel
    "watchlist_created": "funnel",
    "entry_signal_triggered": "funnel",
    "candidates_ranked": "funnel",
    "pre_order_validated": "funnel",
    "post_order_validated": "funnel",
    "opportunity_dropped": "funnel",
    "exit_signal_triggered": "funnel",
    "forced_close_triggered": "funnel",
    # Order Lifecycle
    "order_created": "order",
    "order_submitted": "order",
    "order_accepted": "order",
    "order_partially_filled": "order",
    "order_filled": "order",
    "order_canceled": "order",
    "order_rejected": "order",
    "order_expired": "order",
    # Position & Account
    "position_opened": "position",
    "position_closed": "position",
    "account_state_updated": "position",
}


class MissionRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    preset: str
    run_id: str
    mission_id: str
    store_root: Path
    event_file_count: int = Field(ge=0)


class FunnelTotals(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    universe_size: int = Field(default=0, ge=0)
    watchlist_passed: int = Field(default=0, ge=0)
    signals_triggered: int = Field(default=0, ge=0)
    pre_validated_passed: int = Field(default=0, ge=0)
    pre_validated_rejected: int = Field(default=0, ge=0)
    post_validated_passed: int = Field(default=0, ge=0)
    post_validated_rejected: int = Field(default=0, ge=0)
    opportunities_dropped: int = Field(default=0, ge=0)
    orders_filled: int = Field(default=0, ge=0)
    positions_opened: int = Field(default=0, ge=0)
    positions_closed: int = Field(default=0, ge=0)

    @property
    def is_empty(self) -> bool:
        return (
            self.universe_size == 0
            and self.watchlist_passed == 0
            and self.signals_triggered == 0
            and self.pre_validated_passed == 0
            and self.pre_validated_rejected == 0
            and self.post_validated_passed == 0
            and self.post_validated_rejected == 0
            and self.opportunities_dropped == 0
            and self.orders_filled == 0
            and self.positions_opened == 0
            and self.positions_closed == 0
        )


class EventsSummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    total_events: int = Field(default=0, ge=0)
    unique_symbols: int = Field(default=0, ge=0)
    date_start_et: str | None = None
    date_end_et: str | None = None
    signals_count: int = Field(default=0, ge=0)
    fills_count: int = Field(default=0, ge=0)
    record_level: str | None = None
    mission_status: str | None = None
    event_type_counts: dict[str, int] = Field(default_factory=dict)


class TraceFilter(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    field: TraceIdField
    value: str


class EventRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    seq: int = Field(ge=0)
    event_type: str
    category: EventCategory
    timestamp_et: str
    timestamp_utc: str
    date_et: str
    bar_timestamp_et: str | None = None
    bar_timestamp_utc: str | None = None
    symbol: str | None = None
    trade_id: str | None = None
    client_order_id: str | None = None
    position_id: str | None = None
    reference_file: str | None = None
    summary: str
    ids_label: str
    payload_fields: dict[str, str] = Field(default_factory=dict)
    payload_json: str
    search_blob: str


OrderTerminalStatus = Literal[
    "CREATED",
    "SUBMITTED",
    "ACCEPTED",
    "PARTIALLY_FILLED",
    "FILLED",
    "CANCELED",
    "REJECTED",
    "EXPIRED",
]
OrderPositionRole = Literal["opens", "closes", "protects", "none"]
PositionStatus = Literal["OPEN", "CLOSED"]


class OrderLifecycleStep(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    seq: int = Field(ge=0)
    event_type: str
    status_label: str
    timestamp_et: str
    timestamp_utc: str
    timestamp_epoch_ms: int
    elapsed_s: float = Field(ge=0.0)
    delta_s: float = Field(ge=0.0)
    summary: str


class OrderSummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    client_order_id: str
    trade_id: str | None = None
    venue_order_id: str | None = None
    position_id: str | None = None
    position_role: OrderPositionRole = "none"
    position_status: PositionStatus | None = None
    position_pnl: str | None = None
    symbol: str
    order_role: str = "unknown"
    order_side: str = "—"
    order_type: str = "—"
    parent_order_id: str | None = None
    child_order_id: str | None = None
    quantity: str = "—"
    order_price: str | None = None
    trigger_price: str | None = None
    filled_qty: str | None = None
    avg_fill_px: str | None = None
    commission: str | None = None
    terminal_status: OrderTerminalStatus = "CREATED"
    reason: str | None = None
    created_at_et: str
    terminal_at_et: str
    date_et: str
    lifetime_s: float = Field(ge=0.0)
    lifetime_label: str
    event_count: int = Field(ge=1)
    steps: list[OrderLifecycleStep] = Field(default_factory=list)
    search_blob: str


class TradePositionSpan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    trade_id: str
    position_id: str
    opening_order_id: str
    closing_order_id: str | None = None
    status: PositionStatus = "OPEN"
    symbol: str
    side: str = "—"
    quantity: str | None = None
    initial_stop_px: str | None = None
    entry_px: str | None = None
    exit_px: str | None = None
    realized_pnl: str | None = None
    commission_total: str | None = None
    mae: str | None = None
    mfe: str | None = None
    exit_reason: str | None = None
    holding_days: int | None = None
    opened_at_et: str
    closed_at_et: str | None = None
    opened_epoch_ms: int
    closed_epoch_ms: int | None = None
    duration_s: float | None = None
    open_seq: int = Field(ge=0)
    close_seq: int | None = None


SummaryTimeframe = Literal["1Day", "1Hour"]
SummarySession = Literal["overnight", "pre", "rth", "post"]
SummarySubpaneMetric = Literal["volume", "dollar_volume", "trade_count", "bar_count"]
AxisMode = Literal["compact", "calendar"]

SUMMARY_TIMEFRAMES: tuple[SummaryTimeframe, ...] = ("1Day", "1Hour")
SUMMARY_SESSIONS: tuple[SummarySession, ...] = ("overnight", "pre", "rth", "post")
SUMMARY_SESSION_LABELS: dict[SummarySession, str] = {
    "overnight": "Overnight",
    "pre": "Pre-Market",
    "rth": "RTH",
    "post": "Post-Market",
}


class SummaryMonthMeta(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    timeframe: SummaryTimeframe
    year: int = Field(ge=1900, le=2200)
    month: int = Field(ge=1, le=12)
    month_key: str
    file_path: Path
    file_size_bytes: int = Field(ge=0)
    row_count: int = Field(ge=0)
    mtime_ns: int = Field(ge=0)


class SummaryMonthDetail(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    timeframe: SummaryTimeframe
    month_key: str
    unique_symbols: int = Field(ge=0)
    session_counts: dict[str, int] = Field(default_factory=dict)
    date_min: str | None = None
    date_max: str | None = None
    extra_columns: list[str] = Field(default_factory=list)


class ScreenerFilterSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = Field(default=1, ge=1)
    timeframe: SummaryTimeframe = "1Day"
    start_month: str | None = None
    end_month: str | None = None
    sessions: list[SummarySession] = Field(default_factory=lambda: ["rth"])
    min_close: float | None = None
    max_close: float | None = None
    min_avg_dollar_volume: float | None = None
    max_avg_dollar_volume: float | None = None
    min_avg_volume: float | None = None
    min_active_days: int | None = None
    min_active_bars: int | None = None
    min_avg_trade_count: float | None = None
    min_avg_bar_count: float | None = None
    min_return_pct: float | None = None
    max_return_pct: float | None = None
    min_avg_range_pct: float | None = None
    max_avg_range_pct: float | None = None
    extra_rules: list[FilterRule] = Field(default_factory=list)


class ScreenerSymbolRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    last_close: float
    first_open: float
    avg_close: float
    avg_daily_dollar_volume: float
    total_dollar_volume: float
    avg_volume: float
    total_volume: float
    active_days: int = Field(ge=0)
    active_bars: int = Field(ge=0)
    avg_trade_count: float = Field(ge=0.0)
    avg_bar_count: float = Field(ge=0.0)
    return_pct: float
    avg_range_pct: float = Field(ge=0.0)
    extra_metrics: dict[str, float] = Field(default_factory=dict)
    passed: bool = True


class ScreenerFunnelStage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str
    remaining: int = Field(ge=0)
    eliminated: int = Field(ge=0)


class ScreenerResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    spec: ScreenerFilterSpec
    total_symbols: int = Field(ge=0)
    passed_symbols: int = Field(ge=0)
    rows: list[ScreenerSymbolRow] = Field(default_factory=list)
    funnel: list[ScreenerFunnelStage] = Field(default_factory=list)
    available_extra_metrics: list[str] = Field(default_factory=list)


# -------------------- Assets & Data File Status (/data) --------------------

DataStatusSource = Literal["postgres_live", "offline_disk"]
RawAuditStatus = Literal["audited", "checked_only", "unknown"]
TransformSyncStatus = Literal[
    "up_to_date",
    "stale",
    "not_transformed",
    "failed",
    "missing_raw",
    "skipped_empty",
    "pending_audit",
]
CatalogIndexStatus = Literal[
    "transformed",
    "audited_match",
    "replaced",
    "failed",
    "skipped_empty",
    "missing_raw",
]
DiskCheckStatus = Literal["unchecked", "present", "missing"]


class AssetStatusRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    asset_id: str | None = None
    symbol: str
    name: str | None = None
    exchange: str = "—"
    asset_class: str = "—"
    asset_status: str = "unknown"
    timeframe: str
    last_checked_at: str | None = None
    last_audited_at: str | None = None
    has_no_data: bool = False
    is_inactive_complete: bool = False
    raw_total_months: int = Field(default=0, ge=0)
    raw_audited_months: int = Field(default=0, ge=0)
    raw_checked_only_months: int = Field(default=0, ge=0)
    catalog_up_to_date_months: int = Field(default=0, ge=0)
    catalog_stale_months: int = Field(default=0, ge=0)
    catalog_not_transformed_months: int = Field(default=0, ge=0)
    catalog_failed_months: int = Field(default=0, ge=0)
    catalog_missing_raw_months: int = Field(default=0, ge=0)
    first_ym: str | None = None
    last_ym: str | None = None


class RawFileStatusRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    timeframe: str
    year: int = Field(ge=1900, le=2200)
    month: int = Field(ge=1, le=12)
    ym_label: str
    file_path: str
    is_checked: bool = False
    checked_at: str | None = None
    is_audited: bool = False
    audited_at: str | None = None
    audit_status: RawAuditStatus = "unknown"
    transform_status: TransformSyncStatus = "pending_audit"
    catalog_status: CatalogIndexStatus | None = None
    source_audited_at: str | None = None
    transformed_at: str | None = None
    disk_status: DiskCheckStatus = "unchecked"


class CatalogFileStatusRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    timeframe: str
    venue: str
    bar_type: str
    year: int = Field(ge=1900, le=2200)
    month: int = Field(ge=1, le=12)
    ym_label: str
    status: CatalogIndexStatus
    sync_status: TransformSyncStatus
    source_file_path: str
    source_audited_at: str | None = None
    raw_audited_at: str | None = None
    catalog_file_path: str | None = None
    raw_bar_count: int | None = None
    catalog_bar_count: int | None = None
    bar_count_delta: int | None = None
    raw_first_bar_at: str | None = None
    raw_last_bar_at: str | None = None
    catalog_first_bar_at: str | None = None
    catalog_last_bar_at: str | None = None
    timestamps_match: bool | None = None
    mismatch_reason: str | None = None
    error_message: str | None = None
    audited_at: str | None = None
    transformed_at: str | None = None
    updated_at: str | None = None
    disk_status: DiskCheckStatus = "unchecked"


class SymbolMonthMatrixCell(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    timeframe: str
    year: int = Field(ge=1900, le=2200)
    month: int = Field(ge=1, le=12)
    ym_label: str
    raw_audit_status: RawAuditStatus
    transform_status: TransformSyncStatus
    raw_file_path: str | None = None
    catalog_file_path: str | None = None
    raw_disk_status: DiskCheckStatus = "unchecked"
    catalog_disk_status: DiskCheckStatus = "unchecked"
    error_message: str | None = None
    mismatch_reason: str | None = None


class DataStatusSummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    total_assets: int = Field(default=0, ge=0)
    active_assets: int = Field(default=0, ge=0)
    inactive_assets: int = Field(default=0, ge=0)
    raw_total_files: int = Field(default=0, ge=0)
    raw_audited_files: int = Field(default=0, ge=0)
    raw_checked_only_files: int = Field(default=0, ge=0)
    catalog_total_files: int = Field(default=0, ge=0)
    catalog_verified_files: int = Field(default=0, ge=0)
    pending_transform_files: int = Field(default=0, ge=0)
    stale_transform_files: int = Field(default=0, ge=0)
    error_files: int = Field(default=0, ge=0)
    disk_raw_symbol_dirs: int = Field(default=0, ge=0)
    disk_catalog_bar_types: int = Field(default=0, ge=0)
    disk_catalog_parquet_files: int = Field(default=0, ge=0)


class DataStatusSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source: DataStatusSource
    timeframe: str
    available_timeframes: list[str] = Field(default_factory=list)
    available_exchanges: list[str] = Field(default_factory=list)
    available_years: list[int] = Field(default_factory=list)
    summary: DataStatusSummary = Field(default_factory=DataStatusSummary)
    assets: list[AssetStatusRow] = Field(default_factory=list)
    raw_files: list[RawFileStatusRow] = Field(default_factory=list)
    catalog_files: list[CatalogFileStatusRow] = Field(default_factory=list)
    status_message: str = ""
    loaded_at: str = ""
    offline_reason: str | None = None

