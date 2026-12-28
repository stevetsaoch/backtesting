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
