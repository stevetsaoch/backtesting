"""Unit tests for the read-only /events dashboard loader, filters, and funnel."""

from __future__ import annotations

import datetime
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from event.schemas import (
    EntrySignalTriggeredPayload,
    EventEnvelope,
    EventRecordLevel,
    EventType,
    MissionEndedPayload,
    MissionStartedPayload,
    OpportunityDropStage,
    OpportunityDroppedPayload,
    OrderAcceptedPayload,
    OrderCanceledPayload,
    OrderCreatedPayload,
    OrderFilledPayload,
    OrderPartiallyFilledPayload,
    OrderRejectedPayload,
    OrderSubmittedPayload,
    PositionClosedPayload,
    PositionOpenedPayload,
    PreOrderValidatedPayload,
    WatchlistCreatedPayload,
)
from event.store import ParquetEventStore
from gui.components.event_funnel import build_event_funnel_figure
from gui.components.order_lifetime import build_order_lifetime_figure
from gui.event_loader import (
    build_connected_lifecycle_steps,
    build_order_summaries,
    discover_missions,
    filter_event_rows,
    filter_order_summaries,
    format_duration,
    format_et_timestamp,
    format_utc_timestamp,
    load_mission_events,
)
from gui.models import FunnelTotals, MissionRef, TraceFilter


def _sample_envelopes(run_id: str = "run_001", mission_id: str = "m_001") -> list[EventEnvelope]:
    t0 = datetime.datetime(2026, 1, 6, 14, 30, 0, tzinfo=datetime.timezone.utc)  # 09:30 ET
    t1 = datetime.datetime(2026, 1, 6, 14, 35, 0, tzinfo=datetime.timezone.utc)  # 09:35 ET
    t2 = datetime.datetime(2026, 1, 7, 15, 0, 0, tzinfo=datetime.timezone.utc)  # 10:00 ET
    return [
        EventEnvelope(
            seq=0,
            run_id=run_id,
            mission_id=mission_id,
            event_type=EventType.MISSION_STARTED,
            timestamp_utc=t0,
            payload=MissionStartedPayload(
                preset_name="breakout",
                universe_size=100,
                starting_balance=Decimal("50000"),
                record_level=EventRecordLevel.STANDARD,
            ),
        ),
        EventEnvelope(
            seq=1,
            run_id=run_id,
            mission_id=mission_id,
            event_type=EventType.WATCHLIST_CREATED,
            timestamp_utc=t0,
            payload=WatchlistCreatedPayload(universe_size=100, passed_count=20),
        ),
        EventEnvelope(
            seq=2,
            run_id=run_id,
            mission_id=mission_id,
            event_type=EventType.ENTRY_SIGNAL_TRIGGERED,
            timestamp_utc=t1,
            bar_timestamp_utc=t1,
            symbol="AAPL",
            trade_id="trd_1",
            payload=EntrySignalTriggeredPayload(signal_name="orb_breakout"),
        ),
        EventEnvelope(
            seq=3,
            run_id=run_id,
            mission_id=mission_id,
            event_type=EventType.PRE_ORDER_VALIDATED,
            timestamp_utc=t1,
            symbol="AAPL",
            trade_id="trd_1",
            payload=PreOrderValidatedPayload(
                passed=False,
                failed_rules=["max_positions"],
            ),
        ),
        EventEnvelope(
            seq=4,
            run_id=run_id,
            mission_id=mission_id,
            event_type=EventType.OPPORTUNITY_DROPPED,
            timestamp_utc=t1,
            symbol="AAPL",
            trade_id="trd_1",
            payload=OpportunityDroppedPayload(
                stage=OpportunityDropStage.PRE_VALIDATION,
                reasons=["max_positions"],
            ),
        ),
        EventEnvelope(
            seq=5,
            run_id=run_id,
            mission_id=mission_id,
            event_type=EventType.ENTRY_SIGNAL_TRIGGERED,
            timestamp_utc=t2,
            symbol="MSFT",
            trade_id="trd_2",
            client_order_id="ord_2",
            payload=EntrySignalTriggeredPayload(signal_name="orb_breakout"),
        ),
        EventEnvelope(
            seq=6,
            run_id=run_id,
            mission_id=mission_id,
            event_type=EventType.ORDER_FILLED,
            timestamp_utc=t2,
            symbol="MSFT",
            trade_id="trd_2",
            client_order_id="ord_2",
            payload=OrderFilledPayload(last_px=Decimal("410.50"), last_qty=Decimal("10")),
        ),
        EventEnvelope(
            seq=7,
            run_id=run_id,
            mission_id=mission_id,
            event_type=EventType.POSITION_OPENED,
            timestamp_utc=t2,
            symbol="MSFT",
            trade_id="trd_2",
            client_order_id="ord_2",
            position_id="pos_2",
            payload=PositionOpenedPayload(
                opening_order_id="ord_2",
                side="BUY",
                entry_px=Decimal("410.50"),
                quantity=Decimal("10"),
            ),
        ),
        EventEnvelope(
            seq=8,
            run_id=run_id,
            mission_id=mission_id,
            event_type=EventType.POSITION_CLOSED,
            timestamp_utc=t2,
            symbol="MSFT",
            trade_id="trd_2",
            client_order_id="ord_2",
            position_id="pos_2",
            payload=PositionClosedPayload(
                opening_order_id="ord_2",
                exit_px=Decimal("415.00"),
                realized_pnl=Decimal("45.00"),
                exit_reason="take_profit",
            ),
        ),
        EventEnvelope(
            seq=9,
            run_id=run_id,
            mission_id=mission_id,
            event_type=EventType.MISSION_ENDED,
            timestamp_utc=t2,
            payload=MissionEndedPayload(status="completed", total_trades=1),
        ),
    ]


class TestEventDiscovery(unittest.TestCase):
    def test_missing_or_empty_dir_returns_empty(self) -> None:
        self.assertEqual(discover_missions(None), [])
        self.assertEqual(discover_missions("/nonexistent/events/path"), [])
        with tempfile.TemporaryDirectory() as tmp:
            # Directory without events/*.parquet must be ignored
            (Path(tmp) / "breakout" / "run_1" / "m_1" / "events").mkdir(parents=True)
            self.assertEqual(discover_missions(tmp), [])

    def test_discovers_missions_with_parquet_chunks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_root = Path(tmp) / "breakout"
            store = ParquetEventStore(store_root)
            store.append_events("run_001", "m_001", _sample_envelopes())

            missions = discover_missions(tmp)
            self.assertEqual(len(missions), 1)
            m = missions[0]
            self.assertEqual(m.preset, "breakout")
            self.assertEqual(m.run_id, "run_001")
            self.assertEqual(m.mission_id, "m_001")
            self.assertEqual(m.store_root, store_root)
            self.assertGreaterEqual(m.event_file_count, 1)


class TestEventLoaderAndFiltering(unittest.TestCase):
    def test_timestamp_formatting_et_and_utc(self) -> None:
        ts_utc = datetime.datetime(2026, 1, 6, 14, 30, 0, tzinfo=datetime.timezone.utc)
        et_str, et_date = format_et_timestamp(ts_utc)
        self.assertEqual(et_str, "2026-01-06 09:30:00")
        self.assertEqual(et_date, "2026-01-06")
        self.assertEqual(format_utc_timestamp(ts_utc), "2026-01-06 14:30:00Z")

    def test_load_mission_summary_funnel_and_filters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_root = Path(tmp) / "breakout"
            store = ParquetEventStore(store_root)
            store.append_events("run_001", "m_001", _sample_envelopes())
            mission = discover_missions(tmp)[0]

            loaded = load_mission_events(mission)
            self.assertEqual(loaded.summary.total_events, 10)
            self.assertEqual(loaded.summary.unique_symbols, 2)
            self.assertEqual(loaded.summary.date_start_et, "2026-01-06")
            self.assertEqual(loaded.summary.date_end_et, "2026-01-07")
            self.assertEqual(loaded.summary.signals_count, 2)
            self.assertEqual(loaded.summary.fills_count, 1)
            self.assertEqual(loaded.summary.record_level, "standard")
            self.assertEqual(loaded.summary.mission_status, "completed")
            self.assertEqual(loaded.symbols, ["AAPL", "MSFT"])
            self.assertEqual(loaded.dates_et, ["2026-01-06", "2026-01-07"])

            self.assertEqual(loaded.funnel.universe_size, 100)
            self.assertEqual(loaded.funnel.watchlist_passed, 20)
            self.assertEqual(loaded.funnel.signals_triggered, 2)
            self.assertEqual(loaded.funnel.opportunities_dropped, 1)
            self.assertEqual(loaded.funnel.orders_filled, 1)
            self.assertEqual(loaded.funnel.positions_closed, 1)

            # Event type filter
            only_signals = filter_event_rows(
                loaded.rows, event_types=["entry_signal_triggered"]
            )
            self.assertEqual(len(only_signals), 2)

            # Symbol + date filter
            aapl_day1 = filter_event_rows(
                loaded.rows, symbol="AAPL", date_et="2026-01-06"
            )
            self.assertEqual(len(aapl_day1), 3)

            # Free-text search
            max_pos = filter_event_rows(loaded.rows, search_query="max_positions")
            self.assertEqual(len(max_pos), 2)

            # Trace by trade_id
            trd1 = filter_event_rows(
                loaded.rows, trace=TraceFilter(field="trade_id", value="trd_1")
            )
            self.assertEqual([r.seq for r in trd1], [2, 3, 4])

            # Trace by position_id
            pos2 = filter_event_rows(
                loaded.rows, trace=TraceFilter(field="position_id", value="pos_2")
            )
            self.assertEqual([r.seq for r in pos2], [7, 8])

            # Payload summary sanity & bar_timestamp handling
            sig_row = next(r for r in loaded.rows if r.seq == 2)
            self.assertEqual(sig_row.bar_timestamp_et, "2026-01-06 09:35:00")
            self.assertIn("orb_breakout", sig_row.summary)
            drop_row = next(r for r in loaded.rows if r.seq == 4)
            self.assertIsNone(drop_row.bar_timestamp_et)
            self.assertIn("pre_validation", drop_row.summary)

    def test_load_empty_mission(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_root = Path(tmp) / "empty_preset"
            mission = MissionRef(
                preset="empty_preset",
                run_id="run_empty",
                mission_id="m_empty",
                store_root=store_root,
                event_file_count=0,
            )
            loaded = load_mission_events(mission)
            self.assertEqual(loaded.rows, [])
            self.assertEqual(loaded.summary.total_events, 0)
            self.assertTrue(loaded.funnel.is_empty)


class TestEventFunnelFigure(unittest.TestCase):
    def test_empty_funnel_returns_annotated_figure(self) -> None:
        fig_dict = build_event_funnel_figure(FunnelTotals()).to_dict()
        self.assertEqual(len(fig_dict["data"]), 0)
        self.assertTrue(fig_dict["layout"].get("annotations"))

    def test_populated_funnel_has_eight_stages(self) -> None:
        fig_dict = build_event_funnel_figure(
            FunnelTotals(
                universe_size=100,
                watchlist_passed=25,
                signals_triggered=10,
                pre_validated_passed=6,
                post_validated_passed=4,
                opportunities_dropped=6,
                orders_filled=4,
                positions_closed=4,
            )
        ).to_dict()
        self.assertEqual(len(fig_dict["data"]), 1)
        bar_trace = fig_dict["data"][0]
        self.assertEqual(bar_trace["type"], "bar")
        self.assertEqual(len(bar_trace["x"]), 8)
        self.assertEqual(len(bar_trace["y"]), 8)


def _sample_bracket_envelopes() -> list[EventEnvelope]:
    """Parent entry + child stop + forced close + rejected order."""
    t0 = datetime.datetime(2026, 1, 7, 15, 33, 2, tzinfo=datetime.timezone.utc)
    t1 = datetime.datetime(2026, 1, 7, 18, 19, 4, tzinfo=datetime.timezone.utc)
    t2 = datetime.datetime(2026, 1, 7, 18, 25, 0, tzinfo=datetime.timezone.utc)
    return [
        # Parent order (instant fill)
        EventEnvelope(
            seq=10,
            run_id="r1",
            mission_id="m1",
            event_type=EventType.ORDER_CREATED,
            timestamp_utc=t0,
            symbol="A.SIM",
            trade_id="O-parent",
            client_order_id="O-parent",
            payload=OrderCreatedPayload(
                order_role="parent",
                order_side="BUY",
                order_type="MARKET",
                quantity=Decimal("9"),
                price=Decimal("84.41"),
                child_order_id="O-child",
            ),
        ),
        EventEnvelope(
            seq=11,
            run_id="r1",
            mission_id="m1",
            event_type=EventType.ORDER_SUBMITTED,
            timestamp_utc=t0,
            symbol="A.SIM",
            trade_id="O-parent",
            client_order_id="O-parent",
            payload=OrderSubmittedPayload(status="SUBMITTED"),
        ),
        EventEnvelope(
            seq=12,
            run_id="r1",
            mission_id="m1",
            event_type=EventType.ORDER_PARTIALLY_FILLED,
            timestamp_utc=t0,
            symbol="A.SIM",
            trade_id="O-parent",
            client_order_id="O-parent",
            payload=OrderPartiallyFilledPayload(
                last_px=Decimal("84.40"), last_qty=Decimal("4")
            ),
        ),
        EventEnvelope(
            seq=13,
            run_id="r1",
            mission_id="m1",
            event_type=EventType.ORDER_FILLED,
            timestamp_utc=t0,
            symbol="A.SIM",
            trade_id="O-parent",
            client_order_id="O-parent",
            payload=OrderFilledPayload(
                last_px=Decimal("84.42"),
                last_qty=Decimal("5"),
                avg_px=Decimal("84.41"),
                total_qty=Decimal("9"),
                commission=Decimal("1"),
            ),
        ),
        # Child stop order (lives ~2h46m then canceled)
        EventEnvelope(
            seq=14,
            run_id="r1",
            mission_id="m1",
            event_type=EventType.ORDER_CREATED,
            timestamp_utc=t0,
            symbol="A.SIM",
            trade_id="O-parent",
            client_order_id="O-child",
            payload=OrderCreatedPayload(
                order_role="child",
                order_side="SELL",
                order_type="STOP_MARKET",
                quantity=Decimal("9"),
                trigger_price=Decimal("83.92"),
                parent_order_id="O-parent",
            ),
        ),
        EventEnvelope(
            seq=15,
            run_id="r1",
            mission_id="m1",
            event_type=EventType.ORDER_ACCEPTED,
            timestamp_utc=t0,
            symbol="A.SIM",
            trade_id="O-parent",
            client_order_id="O-child",
            payload=OrderAcceptedPayload(venue_order_id="SIM-1-002"),
        ),
        EventEnvelope(
            seq=16,
            run_id="r1",
            mission_id="m1",
            event_type=EventType.POSITION_OPENED,
            timestamp_utc=t0,
            symbol="A.SIM",
            trade_id="O-parent",
            client_order_id="O-parent",
            position_id="POS-001",
            payload=PositionOpenedPayload(
                opening_order_id="O-parent",
                side="LONG",
                entry_px=Decimal("84.41"),
                quantity=Decimal("9"),
            ),
        ),
        EventEnvelope(
            seq=20,
            run_id="r1",
            mission_id="m1",
            event_type=EventType.ORDER_CANCELED,
            timestamp_utc=t1,
            symbol="A.SIM",
            trade_id="O-parent",
            client_order_id="O-child",
            payload=OrderCanceledPayload(reason="forced_close"),
        ),
        # Forced close order
        EventEnvelope(
            seq=21,
            run_id="r1",
            mission_id="m1",
            event_type=EventType.ORDER_CREATED,
            timestamp_utc=t1,
            symbol="A.SIM",
            trade_id="O-parent",
            client_order_id="O-close",
            payload=OrderCreatedPayload(
                order_role="forced_close",
                order_side="SELL",
                order_type="MARKET",
                quantity=Decimal("9"),
                parent_order_id="O-parent",
                is_forced_close=True,
            ),
        ),
        EventEnvelope(
            seq=22,
            run_id="r1",
            mission_id="m1",
            event_type=EventType.ORDER_FILLED,
            timestamp_utc=t1,
            symbol="A.SIM",
            trade_id="O-parent",
            client_order_id="O-close",
            payload=OrderFilledPayload(
                last_px=Decimal("85.13"),
                last_qty=Decimal("9"),
                avg_px=Decimal("85.13"),
                total_qty=Decimal("9"),
                commission=Decimal("1"),
            ),
        ),
        EventEnvelope(
            seq=23,
            run_id="r1",
            mission_id="m1",
            event_type=EventType.POSITION_CLOSED,
            timestamp_utc=t1,
            symbol="A.SIM",
            trade_id="O-parent",
            client_order_id="O-parent",
            position_id="POS-001",
            payload=PositionClosedPayload(
                opening_order_id="O-parent",
                closing_order_id="O-close",
                entry_px=Decimal("84.41"),
                exit_px=Decimal("85.13"),
                quantity=Decimal("0"),
                realized_pnl=Decimal("4.48"),
                mae=Decimal("-0.18"),
                mfe=Decimal("7.47"),
                duration_s=9962.0,
            ),
        ),
        # Rejected order on another symbol
        EventEnvelope(
            seq=30,
            run_id="r1",
            mission_id="m1",
            event_type=EventType.ORDER_CREATED,
            timestamp_utc=t2,
            symbol="AAPL.SIM",
            trade_id="O-rej",
            client_order_id="O-rej",
            payload=OrderCreatedPayload(
                order_role="parent",
                order_side="BUY",
                order_type="LIMIT",
                quantity=Decimal("5"),
                price=Decimal("150.00"),
            ),
        ),
        EventEnvelope(
            seq=31,
            run_id="r1",
            mission_id="m1",
            event_type=EventType.ORDER_REJECTED,
            timestamp_utc=t2,
            symbol="AAPL.SIM",
            trade_id="O-rej",
            client_order_id="O-rej",
            payload=OrderRejectedPayload(reason="insufficient_funds"),
        ),
    ]


class TestOrderSummariesAndLifetime(unittest.TestCase):
    def test_format_duration(self) -> None:
        self.assertEqual(format_duration(0.0), "0.0s")
        self.assertEqual(format_duration(12.34), "12.3s")
        self.assertEqual(format_duration(125.0), "2m 05s")
        self.assertEqual(format_duration(9962.0), "2h 46m 02s")
        self.assertEqual(format_duration(90060.0), "1d 01h 01m")

    def test_build_and_filter_order_summaries(self) -> None:
        orders, positions_by_trade = build_order_summaries(_sample_bracket_envelopes())
        self.assertEqual(len(orders), 4)
        self.assertIn("O-parent", positions_by_trade)
        self.assertEqual(len(positions_by_trade["O-parent"]), 1)
        pos = positions_by_trade["O-parent"][0]
        self.assertEqual(pos.realized_pnl, "4.48")
        self.assertEqual(pos.position_id, "POS-001")
        self.assertEqual(pos.quantity, "9")
        self.assertEqual(pos.status, "CLOSED")
        self.assertEqual(pos.opening_order_id, "O-parent")
        self.assertEqual(pos.closing_order_id, "O-close")

        by_id = {o.client_order_id: o for o in orders}
        parent = by_id["O-parent"]
        self.assertEqual(parent.terminal_status, "FILLED")
        self.assertEqual(parent.avg_fill_px, "84.41")
        self.assertEqual(parent.filled_qty, "9")
        self.assertEqual(parent.lifetime_s, 0.0)
        self.assertEqual(parent.lifetime_label, "0.0s")
        self.assertEqual(parent.event_count, 4)
        self.assertEqual(parent.position_id, "POS-001")
        self.assertEqual(parent.position_role, "opens")
        self.assertEqual(parent.position_status, "CLOSED")
        self.assertEqual(parent.position_pnl, "4.48")

        child = by_id["O-child"]
        self.assertEqual(child.terminal_status, "CANCELED")
        self.assertEqual(child.venue_order_id, "SIM-1-002")
        self.assertEqual(child.reason, "forced_close")
        self.assertEqual(child.lifetime_s, 9962.0)
        self.assertEqual(child.lifetime_label, "2h 46m 02s")
        self.assertEqual(child.position_role, "protects")

        closer = by_id["O-close"]
        self.assertEqual(closer.position_role, "closes")
        self.assertEqual(closer.position_status, "CLOSED")
        self.assertEqual(closer.position_pnl, "4.48")

        rejected = by_id["O-rej"]
        self.assertEqual(rejected.terminal_status, "REJECTED")
        self.assertEqual(rejected.reason, "insufficient_funds")
        self.assertEqual(rejected.position_role, "none")
        self.assertIsNone(rejected.position_status)

        # Connected lifecycle steps include Position Opened/Closed for filled opening order
        connected = build_connected_lifecycle_steps(parent, positions_by_trade["O-parent"])
        self.assertEqual(
            [s.event_type for s in connected],
            [
                "order_created",
                "order_submitted",
                "order_partially_filled",
                "order_filled",
                "position_opened",
                "position_closed",
            ],
        )
        # Unfilled/rejected order stays untouched
        self.assertEqual(
            len(build_connected_lifecycle_steps(rejected, positions_by_trade["O-parent"])),
            2,
        )

        # Filters
        self.assertEqual(
            len(filter_order_summaries(orders, symbol="A.SIM", status="FILLED")), 2
        )
        self.assertEqual(
            len(filter_order_summaries(orders, role="child", side="SELL")), 1
        )
        self.assertEqual(
            len(filter_order_summaries(orders, search_query="insufficient_funds")), 1
        )

    def test_build_order_lifetime_figure_states(self) -> None:
        # Unselected state
        empty_fig = build_order_lifetime_figure(None).to_dict()
        self.assertEqual(len(empty_fig["data"]), 0)
        self.assertTrue(empty_fig["layout"].get("annotations"))

        orders, positions_by_trade = build_order_summaries(_sample_bracket_envelopes())
        by_id = {o.client_order_id: o for o in orders}
        siblings = [o for o in orders if o.trade_id == "O-parent"]

        # Single-order mode without position_spans (4 steps at same timestamp)
        single_fig = build_order_lifetime_figure(by_id["O-parent"]).to_dict()
        self.assertEqual(len(single_fig["data"]), 1)
        self.assertEqual(len(single_fig["data"][0]["x"]), 4)

        # Single-order mode WITH position_spans auto-connects Order + Position + handoff connector
        connected_fig = build_order_lifetime_figure(
            by_id["O-parent"],
            position_spans=positions_by_trade["O-parent"],
            show_trade_group=False,
        ).to_dict()
        self.assertEqual(len(connected_fig["layout"]["yaxis"]["categoryarray"]), 2)
        # 1 order trace + 1 position trace + 1 dotted handoff connector trace = 3
        self.assertEqual(len(connected_fig["data"]), 3)
        # Generous height, vertical padding, and merged non-overlapping annotation for co-located steps
        self.assertGreaterEqual(connected_fig["layout"]["height"], 300)
        self.assertGreaterEqual(connected_fig["layout"]["margin"]["t"], 44)
        ann_texts = [a["text"] for a in connected_fig["layout"]["annotations"]]
        self.assertIn(
            "Created → Submitted → Partially Filled → Filled",
            ann_texts,
        )
        self.assertIn("Opened", ann_texts)
        self.assertIn("Closed (4.48)", ann_texts)

        # Full trade group mode (3 orders + 1 position lane = 4 y categories, plus 2 handoff connectors)
        group_fig = build_order_lifetime_figure(
            by_id["O-child"],
            sibling_orders=siblings,
            position_spans=positions_by_trade["O-parent"],
            show_trade_group=True,
        ).to_dict()
        y_cats = group_fig["layout"]["yaxis"]["categoryarray"]
        self.assertEqual(len(y_cats), 4)
        self.assertGreaterEqual(len(group_fig["data"]), 7)
