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
    OrderFilledPayload,
    PositionClosedPayload,
    PositionOpenedPayload,
    PreOrderValidatedPayload,
    WatchlistCreatedPayload,
)
from event.store import ParquetEventStore
from gui.components.event_funnel import build_event_funnel_figure
from gui.event_loader import (
    discover_missions,
    filter_event_rows,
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
