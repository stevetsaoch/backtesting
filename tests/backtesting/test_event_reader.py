import datetime
import unittest
from decimal import Decimal

import pandas as pd

from event.manager import EventManager
from event.reader import EventReader
from event.schemas import (
    EntrySignalTriggeredPayload,
    EventType,
    OpportunityDroppedPayload,
    OpportunityDropStage,
    OrderFilledPayload,
    PositionClosedPayload,
    PositionOpenedPayload,
    PostOrderValidatedPayload,
    PreOrderValidatedPayload,
    WatchlistCreatedPayload,
)
from event.store import InMemoryEventStore


class TestEventReader(unittest.TestCase):
    def test_funnel_missed_opportunities_and_trade_ledger(self) -> None:
        store = InMemoryEventStore()
        mgr = EventManager(run_id="run-1", mission_id="swing-1", store=store)
        mgr.save_reference(
            "universe",
            pd.DataFrame({"symbol": ["AAPL.XNAS", "MSFT.XNAS", "NVDA.XNAS"]}),
        )

        t0 = datetime.datetime(2025, 3, 14, 13, 40, 0)
        t1 = datetime.datetime(2025, 3, 14, 14, 0, 0)
        t2 = datetime.datetime(2025, 3, 17, 15, 0, 0)

        mgr.emit(
            event_type=EventType.WATCHLIST_CREATED,
            timestamp_utc=t0,
            payload=WatchlistCreatedPayload(universe_size=10000, passed_count=80),
        )
        for sym in ("AAPL.XNAS", "MSFT.XNAS"):
            mgr.emit(
                event_type=EventType.ENTRY_SIGNAL_TRIGGERED,
                timestamp_utc=t1,
                symbol=sym,
                payload=EntrySignalTriggeredPayload(signal_name="orb"),
            )
        mgr.emit(
            event_type=EventType.PRE_ORDER_VALIDATED,
            timestamp_utc=t1,
            symbol="AAPL.XNAS",
            payload=PreOrderValidatedPayload(passed=True, rules={"kill_switch": True}),
        )
        mgr.emit(
            event_type=EventType.PRE_ORDER_VALIDATED,
            timestamp_utc=t1,
            symbol="MSFT.XNAS",
            payload=PreOrderValidatedPayload(
                passed=False,
                rules={"remaining_trade": False},
                failed_rules=["remaining_trade"],
            ),
        )
        mgr.emit(
            event_type=EventType.OPPORTUNITY_DROPPED,
            timestamp_utc=t1,
            symbol="MSFT.XNAS",
            payload=OpportunityDroppedPayload(
                stage=OpportunityDropStage.PRE_VALIDATION,
                reasons=["remaining_trade"],
                rank=2,
            ),
        )
        mgr.emit(
            event_type=EventType.POST_ORDER_VALIDATED,
            timestamp_utc=t1,
            symbol="AAPL.XNAS",
            trade_id="O-1",
            client_order_id="O-1",
            payload=PostOrderValidatedPayload(passed=True, rules={"min_risk": True}),
        )
        mgr.emit(
            event_type=EventType.ORDER_FILLED,
            timestamp_utc=t1,
            symbol="AAPL.XNAS",
            trade_id="O-1",
            client_order_id="O-1",
            payload=OrderFilledPayload(
                last_px=Decimal("150.00"),
                last_qty=Decimal("100"),
                commission=Decimal("1.00"),
            ),
        )
        mgr.emit(
            event_type=EventType.POSITION_OPENED,
            timestamp_utc=t1,
            symbol="AAPL.XNAS",
            trade_id="O-1",
            client_order_id="O-1",
            position_id="P-1",
            payload=PositionOpenedPayload(
                opening_order_id="O-1",
                side="LONG",
                entry_px=Decimal("150.00"),
                quantity=Decimal("100"),
                initial_stop_px=Decimal("147.00"),
            ),
        )
        # Swing trade closed 3 days later
        mgr.emit(
            event_type=EventType.POSITION_CLOSED,
            timestamp_utc=t2,
            symbol="AAPL.XNAS",
            trade_id="O-1",
            client_order_id="O-1",
            position_id="P-1",
            payload=PositionClosedPayload(
                opening_order_id="O-1",
                closing_order_id="O-2",
                entry_px=Decimal("150.00"),
                exit_px=Decimal("158.00"),
                quantity=Decimal("100"),
                realized_pnl=Decimal("800.00"),
                commission_total=Decimal("2.00"),
                mae=Decimal("-100.00"),
                mfe=Decimal("900.00"),
                exit_reason="exit_signal",
                duration_s=262800.0,
                holding_days=3,
            ),
        )
        mgr.save_and_reset()

        reader = EventReader(store, run_id="run-1", mission_id="swing-1")
        self.assertEqual(reader.load_universe(), ["AAPL.XNAS", "MSFT.XNAS", "NVDA.XNAS"])

        funnel = reader.funnel_summary()
        self.assertEqual(len(funnel), 2)  # Mar 14 + Mar 17
        day1 = funnel.iloc[0]
        self.assertEqual(day1["universe_size"], 10000)
        self.assertEqual(day1["watchlist_passed"], 80)
        self.assertEqual(day1["signals_triggered"], 2)
        self.assertEqual(day1["pre_validated_passed"], 1)
        self.assertEqual(day1["pre_validated_rejected"], 1)
        self.assertEqual(day1["opportunities_dropped"], 1)
        self.assertEqual(day1["positions_opened"], 1)

        missed = reader.missed_opportunities()
        self.assertEqual(len(missed), 1)
        self.assertEqual(missed.iloc[0]["symbol"], "MSFT.XNAS")
        self.assertEqual(missed.iloc[0]["stage"], "pre_validation")
        self.assertEqual(missed.iloc[0]["reasons"], ["remaining_trade"])

        ledger = reader.trade_ledger()
        self.assertEqual(len(ledger), 1)
        trade = ledger.iloc[0]
        self.assertEqual(trade["trade_id"], "O-1")
        self.assertEqual(trade["status"], "closed")
        self.assertEqual(trade["holding_days"], 3)
        self.assertEqual(trade["realized_pnl"], Decimal("800.00"))


if __name__ == "__main__":
    unittest.main()
