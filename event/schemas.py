from __future__ import annotations

import datetime
import enum
import json
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

SCHEMA_VERSION: int = 1


class EventRecordLevel(str, enum.Enum):
    SUMMARY = "summary"
    STANDARD = "standard"
    FULL = "full"


class EventType(str, enum.Enum):
    # Lifecycle
    MISSION_STARTED = "mission_started"
    MISSION_ENDED = "mission_ended"
    SESSION_STARTED = "session_started"
    SESSION_ENDED = "session_ended"

    # Screening & Opportunity Funnel
    WATCHLIST_CREATED = "watchlist_created"
    ENTRY_SIGNAL_TRIGGERED = "entry_signal_triggered"
    CANDIDATES_RANKED = "candidates_ranked"
    PRE_ORDER_VALIDATED = "pre_order_validated"
    POST_ORDER_VALIDATED = "post_order_validated"
    OPPORTUNITY_DROPPED = "opportunity_dropped"
    EXIT_SIGNAL_TRIGGERED = "exit_signal_triggered"
    FORCED_CLOSE_TRIGGERED = "forced_close_triggered"

    # Order Lifecycle
    ORDER_CREATED = "order_created"
    ORDER_SUBMITTED = "order_submitted"
    ORDER_ACCEPTED = "order_accepted"
    ORDER_PARTIALLY_FILLED = "order_partially_filled"
    ORDER_FILLED = "order_filled"
    ORDER_CANCELED = "order_canceled"
    ORDER_REJECTED = "order_rejected"
    ORDER_EXPIRED = "order_expired"

    # Position & Account
    POSITION_OPENED = "position_opened"
    POSITION_CLOSED = "position_closed"
    ACCOUNT_STATE_UPDATED = "account_state_updated"


class OpportunityDropStage(str, enum.Enum):
    RANKED_OUT = "ranked_out"
    PRE_VALIDATION = "pre_validation"
    POST_VALIDATION = "post_validation"
    SIZING_ZERO = "sizing_zero"
    ORDER_REJECTED = "order_rejected"
    ORDER_CANCELED = "order_canceled"
    ORDER_EXPIRED = "order_expired"


class BaseEventPayload(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# --- Lifecycle Payloads ---


class MissionStartedPayload(BaseEventPayload):
    preset_name: str
    preset_params: dict[str, Any] = Field(default_factory=dict)
    universe_size: int = Field(ge=0)
    bar_types: list[str] = Field(default_factory=list)
    start_datetime_utc: datetime.datetime | None = None
    end_datetime_utc: datetime.datetime | None = None
    starting_balance: Decimal
    currency: str = "USD"
    record_level: EventRecordLevel = EventRecordLevel.STANDARD


class MissionEndedPayload(BaseEventPayload):
    status: Literal["completed", "failed", "interrupted"]
    ending_balance: Decimal | None = None
    total_trades: int = Field(default=0, ge=0)
    error: str | None = None


class SessionStartedPayload(BaseEventPayload):
    trading_date_et: datetime.date
    market_open_utc: datetime.datetime | None = None
    market_close_utc: datetime.datetime | None = None
    forced_close_utc: datetime.datetime | None = None
    starting_balance: Decimal
    remaining_trades: int = Field(ge=0)
    open_positions_count: int = Field(default=0, ge=0)


class SessionEndedPayload(BaseEventPayload):
    trading_date_et: datetime.date
    ending_balance: Decimal
    realized_pnl: Decimal = Decimal("0")
    trades_executed: int = Field(default=0, ge=0)
    open_positions_count: int = Field(default=0, ge=0)


# --- Screening & Opportunity Funnel Payloads ---


class WatchlistCreatedPayload(BaseEventPayload):
    universe_size: int = Field(ge=0)
    passed_count: int = Field(ge=0)
    snapshot_time_et: str | None = None
    conditions: dict[str, dict[str, Any]] = Field(default_factory=dict)
    passed_symbols_preview: list[str] = Field(default_factory=list)


class EntrySignalTriggeredPayload(BaseEventPayload):
    signal_name: str
    metrics: dict[str, Any] = Field(default_factory=dict)


class CandidatesRankedPayload(BaseEventPayload):
    candidate_count: int = Field(ge=0)
    ranked_symbols: list[str] = Field(default_factory=list)
    scores: dict[str, float] = Field(default_factory=dict)


class PreOrderValidatedPayload(BaseEventPayload):
    passed: bool
    rules: dict[str, bool] = Field(default_factory=dict)
    failed_rules: list[str] = Field(default_factory=list)


class PostOrderValidatedPayload(BaseEventPayload):
    passed: bool
    rules: dict[str, bool] = Field(default_factory=dict)
    failed_rules: list[str] = Field(default_factory=list)
    estimated_cost: Decimal | None = None
    risk_amount: Decimal | None = None
    quantity: Decimal | None = None


class OpportunityDroppedPayload(BaseEventPayload):
    stage: OpportunityDropStage
    reasons: list[str] = Field(default_factory=list)
    rank: int | None = None
    score: float | None = None
    metrics: dict[str, Any] = Field(default_factory=dict)


class ExitSignalTriggeredPayload(BaseEventPayload):
    signal_name: str
    opening_order_id: str
    metrics: dict[str, Any] = Field(default_factory=dict)


class ForcedCloseTriggeredPayload(BaseEventPayload):
    reason: Literal["eod_time", "kill_switch", "exit_signal", "manual"] = "eod_time"
    canceled_order_ids: list[str] = Field(default_factory=list)
    closed_opening_order_ids: list[str] = Field(default_factory=list)


# --- Order Lifecycle Payloads ---


class OrderCreatedPayload(BaseEventPayload):
    order_role: str
    order_side: str
    order_type: str
    quantity: Decimal
    price: Decimal | None = None
    trigger_price: Decimal | None = None
    parent_order_id: str | None = None
    child_order_id: str | None = None
    is_forced_close: bool = False
    intended_risk: Decimal | None = None


class OrderSubmittedPayload(BaseEventPayload):
    status: str = "SUBMITTED"


class OrderAcceptedPayload(BaseEventPayload):
    venue_order_id: str | None = None


class OrderPartiallyFilledPayload(BaseEventPayload):
    last_px: Decimal
    last_qty: Decimal
    cum_qty: Decimal | None = None
    leaves_qty: Decimal | None = None
    commission: Decimal = Decimal("0")


class OrderFilledPayload(BaseEventPayload):
    last_px: Decimal
    last_qty: Decimal
    avg_px: Decimal | None = None
    total_qty: Decimal | None = None
    commission: Decimal = Decimal("0")


class OrderCanceledPayload(BaseEventPayload):
    reason: str | None = None


class OrderRejectedPayload(BaseEventPayload):
    reason: str | None = None


class OrderExpiredPayload(BaseEventPayload):
    reason: str | None = None


# --- Position & Account Payloads ---


class PositionOpenedPayload(BaseEventPayload):
    opening_order_id: str
    side: str
    entry_px: Decimal | None = None
    quantity: Decimal | None = None
    initial_stop_px: Decimal | None = None


class PositionClosedPayload(BaseEventPayload):
    opening_order_id: str
    closing_order_id: str | None = None
    entry_px: Decimal | None = None
    exit_px: Decimal | None = None
    quantity: Decimal | None = None
    realized_pnl: Decimal | None = None
    commission_total: Decimal | None = None
    mae: Decimal | None = None
    mfe: Decimal | None = None
    exit_reason: str | None = None
    duration_s: float | None = None
    holding_days: int | None = None


class AccountStateUpdatedPayload(BaseEventPayload):
    balance: Decimal
    intraday_pnl: Decimal = Decimal("0")
    remaining_trades: int = Field(ge=0)
    kill_switch_active: bool = False
    open_positions_count: int = Field(default=0, ge=0)


PAYLOAD_REGISTRY: dict[EventType, type[BaseEventPayload]] = {
    EventType.MISSION_STARTED: MissionStartedPayload,
    EventType.MISSION_ENDED: MissionEndedPayload,
    EventType.SESSION_STARTED: SessionStartedPayload,
    EventType.SESSION_ENDED: SessionEndedPayload,
    EventType.WATCHLIST_CREATED: WatchlistCreatedPayload,
    EventType.ENTRY_SIGNAL_TRIGGERED: EntrySignalTriggeredPayload,
    EventType.CANDIDATES_RANKED: CandidatesRankedPayload,
    EventType.PRE_ORDER_VALIDATED: PreOrderValidatedPayload,
    EventType.POST_ORDER_VALIDATED: PostOrderValidatedPayload,
    EventType.OPPORTUNITY_DROPPED: OpportunityDroppedPayload,
    EventType.EXIT_SIGNAL_TRIGGERED: ExitSignalTriggeredPayload,
    EventType.FORCED_CLOSE_TRIGGERED: ForcedCloseTriggeredPayload,
    EventType.ORDER_CREATED: OrderCreatedPayload,
    EventType.ORDER_SUBMITTED: OrderSubmittedPayload,
    EventType.ORDER_ACCEPTED: OrderAcceptedPayload,
    EventType.ORDER_PARTIALLY_FILLED: OrderPartiallyFilledPayload,
    EventType.ORDER_FILLED: OrderFilledPayload,
    EventType.ORDER_CANCELED: OrderCanceledPayload,
    EventType.ORDER_REJECTED: OrderRejectedPayload,
    EventType.ORDER_EXPIRED: OrderExpiredPayload,
    EventType.POSITION_OPENED: PositionOpenedPayload,
    EventType.POSITION_CLOSED: PositionClosedPayload,
    EventType.ACCOUNT_STATE_UPDATED: AccountStateUpdatedPayload,
}

SUMMARY_LEVEL_EVENT_TYPES: frozenset[EventType] = frozenset(
    {
        EventType.MISSION_STARTED,
        EventType.MISSION_ENDED,
        EventType.SESSION_STARTED,
        EventType.SESSION_ENDED,
        EventType.WATCHLIST_CREATED,
        EventType.FORCED_CLOSE_TRIGGERED,
        EventType.ORDER_CREATED,
        EventType.ORDER_PARTIALLY_FILLED,
        EventType.ORDER_FILLED,
        EventType.ORDER_CANCELED,
        EventType.ORDER_REJECTED,
        EventType.ORDER_EXPIRED,
        EventType.POSITION_OPENED,
        EventType.POSITION_CLOSED,
        EventType.ACCOUNT_STATE_UPDATED,
    }
)


def should_record_event(event_type: EventType, level: EventRecordLevel) -> bool:
    if level == EventRecordLevel.SUMMARY:
        return event_type in SUMMARY_LEVEL_EVENT_TYPES
    return True


def _json_default(obj: Any) -> Any:
    if isinstance(obj, (pd.Timestamp, datetime.datetime, datetime.date, datetime.time)):
        return obj.isoformat()
    if isinstance(obj, enum.Enum):
        return obj.value
    if isinstance(obj, (set, frozenset)):
        return list(obj)
    if isinstance(obj, (Decimal, Path, UUID)):
        return str(obj)
    # Fallback for NautilusTrader value types (InstrumentId, ClientOrderId, Price, etc.)
    if type(obj).__module__.startswith("nautilus_trader"):
        return str(obj)
    raise TypeError(f"Object of type {obj.__class__.__name__} is not JSON serializable")


def normalize_json_value(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            (k.value if isinstance(k, enum.Enum) else str(k)): normalize_json_value(v)
            for k, v in obj.items()
        }
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [normalize_json_value(item) for item in obj]
    return obj


def serialize_payload_json(payload: BaseEventPayload) -> str:
    raw = normalize_json_value(payload.model_dump(mode="python"))
    return json.dumps(raw, default=_json_default)


def parse_payload_json(event_type: EventType, payload_json: str) -> BaseEventPayload:
    payload_cls = PAYLOAD_REGISTRY[event_type]
    return payload_cls.model_validate_json(payload_json)


class EventEnvelope(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    seq: int = Field(ge=0)
    schema_version: int = Field(default=SCHEMA_VERSION, ge=1)
    run_id: str
    mission_id: str
    event_type: EventType
    timestamp_utc: datetime.datetime
    bar_timestamp_utc: datetime.datetime | None = None
    symbol: str | None = None
    trade_id: str | None = None
    client_order_id: str | None = None
    position_id: str | None = None
    reference_file: str | None = None
    payload: BaseEventPayload

    @model_validator(mode="after")
    def _validate_payload_matches_type(self) -> EventEnvelope:
        expected_cls = PAYLOAD_REGISTRY[self.event_type]
        if not isinstance(self.payload, expected_cls):
            raise ValueError(
                f"EventType {self.event_type.value!r} requires payload of type "
                f"{expected_cls.__name__}, got {type(self.payload).__name__}"
            )
        return self

    def to_storage_row(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "mission_id": self.mission_id,
            "event_type": self.event_type.value,
            "timestamp_utc": self.timestamp_utc,
            "bar_timestamp_utc": self.bar_timestamp_utc,
            "symbol": self.symbol,
            "trade_id": self.trade_id,
            "client_order_id": self.client_order_id,
            "position_id": self.position_id,
            "reference_file": self.reference_file,
            "payload_json": serialize_payload_json(self.payload),
        }

    @classmethod
    def from_storage_row(cls, row: dict[str, Any]) -> EventEnvelope:
        event_type = EventType(row["event_type"])
        payload = parse_payload_json(event_type, str(row["payload_json"]))

        def _clean_opt_str(val: Any) -> str | None:
            if val is None or (isinstance(val, float) and pd.isna(val)):
                return None
            return str(val)

        def _clean_opt_dt(val: Any) -> datetime.datetime | None:
            if val is None or pd.isna(val):
                return None
            if isinstance(val, pd.Timestamp):
                return val.to_pydatetime()
            if isinstance(val, datetime.datetime):
                return val
            return datetime.datetime.fromisoformat(str(val))

        ts_raw = row["timestamp_utc"]
        ts = (
            ts_raw.to_pydatetime()
            if isinstance(ts_raw, pd.Timestamp)
            else (
                ts_raw
                if isinstance(ts_raw, datetime.datetime)
                else datetime.datetime.fromisoformat(str(ts_raw))
            )
        )
        return cls(
            seq=int(row["seq"]),
            schema_version=int(row["schema_version"]),
            run_id=str(row["run_id"]),
            mission_id=str(row["mission_id"]),
            event_type=event_type,
            timestamp_utc=ts,
            bar_timestamp_utc=_clean_opt_dt(row.get("bar_timestamp_utc")),
            symbol=_clean_opt_str(row.get("symbol")),
            trade_id=_clean_opt_str(row.get("trade_id")),
            client_order_id=_clean_opt_str(row.get("client_order_id")),
            position_id=_clean_opt_str(row.get("position_id")),
            reference_file=_clean_opt_str(row.get("reference_file")),
            payload=payload,
        )
