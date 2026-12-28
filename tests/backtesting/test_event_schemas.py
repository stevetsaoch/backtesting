import datetime
import unittest
from decimal import Decimal

from pydantic import ValidationError

from event.schemas import (
    AccountStateUpdatedPayload,
    CandidatesRankedPayload,
    EntrySignalTriggeredPayload,
    EventEnvelope,
    EventRecordLevel,
    EventType,
    ExitSignalTriggeredPayload,
    ForcedCloseTriggeredPayload,
    MissionEndedPayload,
    MissionStartedPayload,
    OpportunityDroppedPayload,
    OpportunityDropStage,
    OrderAcceptedPayload,
    OrderCanceledPayload,
    OrderCreatedPayload,
    OrderExpiredPayload,
    OrderFilledPayload,
    OrderPartiallyFilledPayload,
    OrderRejectedPayload,
    OrderSubmittedPayload,
    PAYLOAD_REGISTRY,
    PositionClosedPayload,
    PositionOpenedPayload,
    PostOrderValidatedPayload,
    PreOrderValidatedPayload,
    SCHEMA_VERSION,
    SessionEndedPayload,
    SessionStartedPayload,
    WatchlistCreatedPayload,
    should_record_event,
)
from event.store import EventStore


class TestEventSchemas(unittest.TestCase):
    def test_every_event_type_has_registered_payload(self) -> None:
        self.assertEqual(set(EventType), set(PAYLOAD_REGISTRY.keys()))

    def test_envelope_rejects_mismatched_payload_type(self) -> None:
        with self.assertRaises(ValidationError):
            EventEnvelope(
                seq=1,
                run_id="run-1",
                mission_id="m-1",
                event_type=EventType.ORDER_FILLED,
                timestamp_utc=datetime.datetime(2025, 3, 14, 14, 30, 0),
                payload=OrderSubmittedPayload(),
            )

    def test_payload_forbids_extra_fields(self) -> None:
        with self.assertRaises(ValidationError):
            OrderFilledPayload.model_validate(
                {
                    "last_px": "150.25",
                    "last_qty": "10",
                    "unexpected_field": True,
                }
            )

    def test_storage_row_round_trip_all_payloads(self) -> None:
        ts = datetime.datetime(2025, 3, 14, 14, 30, 0)
        samples = [
            (
                EventType.MISSION_STARTED,
                MissionStartedPayload(
                    preset_name="cb_v1",
                    preset_params={"risk": 0.01, "window": 10},
                    universe_size=10000,
                    bar_types=["AAPL.XNAS-1-DAY-LAST-EXTERNAL"],
                    start_datetime_utc=ts,
                    end_datetime_utc=ts,
                    starting_balance=Decimal("100000"),
                ),
            ),
            (
                EventType.MISSION_ENDED,
                MissionEndedPayload(
                    status="completed",
                    ending_balance=Decimal("101500.50"),
                    total_trades=12,
                ),
            ),
            (
                EventType.SESSION_STARTED,
                SessionStartedPayload(
                    trading_date_et=datetime.date(2025, 3, 14),
                    starting_balance=Decimal("100000"),
                    remaining_trades=5,
                    open_positions_count=2,
                ),
            ),
            (
                EventType.SESSION_ENDED,
                SessionEndedPayload(
                    trading_date_et=datetime.date(2025, 3, 14),
                    ending_balance=Decimal("100250"),
                    realized_pnl=Decimal("250"),
                    trades_executed=1,
                    open_positions_count=2,
                ),
            ),
            (
                EventType.WATCHLIST_CREATED,
                WatchlistCreatedPayload(
                    universe_size=10000,
                    passed_count=42,
                    snapshot_time_et="09:40:00",
                    passed_symbols_preview=["AAPL.XNAS", "MSFT.XNAS"],
                ),
            ),
            (
                EventType.ENTRY_SIGNAL_TRIGGERED,
                EntrySignalTriggeredPayload(
                    signal_name="orb_entry", metrics={"clv": 0.85}
                ),
            ),
            (
                EventType.CANDIDATES_RANKED,
                CandidatesRankedPayload(
                    candidate_count=2,
                    ranked_symbols=["AAPL.XNAS", "MSFT.XNAS"],
                    scores={"AAPL.XNAS": 0.9, "MSFT.XNAS": 0.7},
                ),
            ),
            (
                EventType.PRE_ORDER_VALIDATED,
                PreOrderValidatedPayload(
                    passed=False,
                    rules={"kill_switch": True, "remaining_trade": False},
                    failed_rules=["remaining_trade"],
                ),
            ),
            (
                EventType.POST_ORDER_VALIDATED,
                PostOrderValidatedPayload(
                    passed=True,
                    rules={"min_risk": True},
                    estimated_cost=Decimal("1.25"),
                    risk_amount=Decimal("200"),
                    quantity=Decimal("100"),
                ),
            ),
            (
                EventType.OPPORTUNITY_DROPPED,
                OpportunityDroppedPayload(
                    stage=OpportunityDropStage.PRE_VALIDATION,
                    reasons=["remaining_trade"],
                    rank=2,
                    score=0.7,
                ),
            ),
            (
                EventType.EXIT_SIGNAL_TRIGGERED,
                ExitSignalTriggeredPayload(
                    signal_name="one_hour_no_new_high",
                    opening_order_id="O-1",
                    metrics={"bars_since_high": 60},
                ),
            ),
            (
                EventType.FORCED_CLOSE_TRIGGERED,
                ForcedCloseTriggeredPayload(
                    reason="eod_time",
                    canceled_order_ids=["O-2"],
                    closed_opening_order_ids=["O-1"],
                ),
            ),
            (
                EventType.ORDER_CREATED,
                OrderCreatedPayload(
                    order_role="PARENT",
                    order_side="BUY",
                    order_type="MARKET",
                    quantity=Decimal("100"),
                    child_order_id="O-2",
                ),
            ),
            (EventType.ORDER_SUBMITTED, OrderSubmittedPayload()),
            (EventType.ORDER_ACCEPTED, OrderAcceptedPayload(venue_order_id="V-1")),
            (
                EventType.ORDER_PARTIALLY_FILLED,
                OrderPartiallyFilledPayload(
                    last_px=Decimal("150.10"),
                    last_qty=Decimal("40"),
                    cum_qty=Decimal("40"),
                    leaves_qty=Decimal("60"),
                    commission=Decimal("0.40"),
                ),
            ),
            (
                EventType.ORDER_FILLED,
                OrderFilledPayload(
                    last_px=Decimal("150.25"),
                    last_qty=Decimal("100"),
                    avg_px=Decimal("150.20"),
                    total_qty=Decimal("100"),
                    commission=Decimal("1.00"),
                ),
            ),
            (EventType.ORDER_CANCELED, OrderCanceledPayload(reason="forced_close")),
            (EventType.ORDER_REJECTED, OrderRejectedPayload(reason="insufficient_funds")),
            (EventType.ORDER_EXPIRED, OrderExpiredPayload(reason="day_tif")),
            (
                EventType.POSITION_OPENED,
                PositionOpenedPayload(
                    opening_order_id="O-1",
                    side="LONG",
                    entry_px=Decimal("150.20"),
                    quantity=Decimal("100"),
                    initial_stop_px=Decimal("148.00"),
                ),
            ),
            (
                EventType.POSITION_CLOSED,
                PositionClosedPayload(
                    opening_order_id="O-1",
                    closing_order_id="O-2",
                    entry_px=Decimal("150.20"),
                    exit_px=Decimal("154.20"),
                    quantity=Decimal("100"),
                    realized_pnl=Decimal("400.00"),
                    commission_total=Decimal("2.00"),
                    mae=Decimal("-50.00"),
                    mfe=Decimal("450.00"),
                    exit_reason="exit_signal",
                    duration_s=86400.0,
                    holding_days=1,
                ),
            ),
            (
                EventType.ACCOUNT_STATE_UPDATED,
                AccountStateUpdatedPayload(
                    balance=Decimal("100400.00"),
                    intraday_pnl=Decimal("400.00"),
                    remaining_trades=4,
                    kill_switch_active=False,
                    open_positions_count=1,
                ),
            ),
        ]

        self.assertEqual(len(samples), len(EventType))
        for seq, (event_type, payload) in enumerate(samples, start=1):
            env = EventEnvelope(
                seq=seq,
                run_id="run-123",
                mission_id="mission-abc",
                event_type=event_type,
                timestamp_utc=ts,
                bar_timestamp_utc=ts,
                symbol="AAPL.XNAS",
                trade_id="T-0001",
                client_order_id="O-1",
                position_id="P-1",
                reference_file="ref_01.parquet",
                payload=payload,
            )
            row = env.to_storage_row()
            restored = EventEnvelope.from_storage_row(row)
            self.assertEqual(restored.schema_version, SCHEMA_VERSION)
            self.assertEqual(restored, env)

    def test_record_level_filtering(self) -> None:
        self.assertTrue(
            should_record_event(EventType.POSITION_CLOSED, EventRecordLevel.SUMMARY)
        )
        self.assertFalse(
            should_record_event(
                EventType.ENTRY_SIGNAL_TRIGGERED, EventRecordLevel.SUMMARY
            )
        )
        self.assertTrue(
            should_record_event(
                EventType.ENTRY_SIGNAL_TRIGGERED, EventRecordLevel.STANDARD
            )
        )
        self.assertTrue(
            should_record_event(EventType.OPPORTUNITY_DROPPED, EventRecordLevel.FULL)
        )

    def test_event_store_protocol_is_runtime_checkable(self) -> None:
        self.assertTrue(hasattr(EventStore, "append_events"))
        self.assertTrue(hasattr(EventStore, "read_events"))


if __name__ == "__main__":
    unittest.main()
