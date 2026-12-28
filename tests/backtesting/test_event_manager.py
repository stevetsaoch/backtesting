import datetime
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import pandas as pd

from event.manager import EventManager
from event.schemas import (
    EntrySignalTriggeredPayload,
    EventRecordLevel,
    EventType,
    MissionStartedPayload,
    OpportunityDroppedPayload,
    OpportunityDropStage,
    OrderFilledPayload,
    WatchlistCreatedPayload,
)
from event.store import InMemoryEventStore, ParquetEventStore


class TestEventManagerAndStores(unittest.TestCase):
    def test_parquet_and_inmemory_stores_round_trip_and_filter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stores = [
                ParquetEventStore(Path(tmp)),
                InMemoryEventStore(),
            ]
            for store in stores:
                mgr = EventManager(
                    run_id="run-1",
                    mission_id="mission-a",
                    store=store,
                    record_level=EventRecordLevel.STANDARD,
                )
                ts1 = datetime.datetime(2025, 3, 14, 14, 30, 0)
                ts2 = datetime.datetime(2025, 3, 14, 14, 35, 0)

                mgr.emit(
                    event_type=EventType.ENTRY_SIGNAL_TRIGGERED,
                    timestamp_utc=ts1,
                    symbol="AAPL.XNAS",
                    payload=EntrySignalTriggeredPayload(
                        signal_name="orb", metrics={"score": 0.9}
                    ),
                )
                mgr.emit(
                    event_type=EventType.ORDER_FILLED,
                    timestamp_utc=ts2,
                    symbol="MSFT.XNAS",
                    trade_id="T-1",
                    client_order_id="O-1",
                    payload=OrderFilledPayload(
                        last_px=Decimal("400.50"),
                        last_qty=Decimal("10"),
                        commission=Decimal("0.50"),
                    ),
                )
                mgr.save_and_reset()

                all_events = store.read_events("run-1", "mission-a")
                self.assertEqual([e.seq for e in all_events], [1, 2])

                only_fills = store.read_events(
                    "run-1", "mission-a", event_types=[EventType.ORDER_FILLED]
                )
                self.assertEqual(len(only_fills), 1)
                self.assertEqual(only_fills[0].symbol, "MSFT.XNAS")

                only_aapl = store.read_events("run-1", "mission-a", symbol="AAPL.XNAS")
                self.assertEqual(len(only_aapl), 1)
                self.assertEqual(
                    only_aapl[0].event_type, EventType.ENTRY_SIGNAL_TRIGGERED
                )

    def test_record_level_summary_filters_funnel_noise_and_watchlist_table(self) -> None:
        store = InMemoryEventStore()
        mgr = EventManager(
            run_id="run-sum",
            mission_id="m-1",
            store=store,
            record_level=EventRecordLevel.SUMMARY,
        )
        ts = datetime.datetime(2025, 3, 14, 14, 30, 0)

        ev_sig = mgr.emit(
            event_type=EventType.ENTRY_SIGNAL_TRIGGERED,
            timestamp_utc=ts,
            symbol="AAPL.XNAS",
            payload=EntrySignalTriggeredPayload(signal_name="orb"),
        )
        self.assertIsNone(ev_sig)

        ev_wl = mgr.emit(
            event_type=EventType.WATCHLIST_CREATED,
            timestamp_utc=ts,
            payload=WatchlistCreatedPayload(universe_size=10000, passed_count=25),
            reference_name="2025-03-14_watchlist",
            reference_data=pd.DataFrame({"symbol": ["AAPL.XNAS"]}),
        )
        self.assertIsNotNone(ev_wl)
        assert ev_wl is not None
        self.assertIsNone(ev_wl.reference_file)

        mgr.save_and_reset()
        events = store.read_events("run-sum", "m-1")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].event_type, EventType.WATCHLIST_CREATED)

    def test_auto_flush_on_max_buffer_size_and_chunk_ordering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ParquetEventStore(Path(tmp))
            mgr = EventManager(
                run_id="run-chunk",
                mission_id="m-1",
                store=store,
                max_buffer_size=3,
            )
            ts = datetime.datetime(2025, 3, 14, 14, 30, 0)
            for i in range(7):
                mgr.emit(
                    event_type=EventType.OPPORTUNITY_DROPPED,
                    timestamp_utc=ts + datetime.timedelta(seconds=i),
                    symbol=f"SYM{i}.XNAS",
                    payload=OpportunityDroppedPayload(
                        stage=OpportunityDropStage.PRE_VALIDATION,
                        reasons=["remaining_trade"],
                    ),
                )
            # 3 + 3 auto-flushed, 1 remaining in buffer
            self.assertEqual(mgr.buffered_count, 1)
            mgr.save_and_reset()
            self.assertEqual(mgr.buffered_count, 0)

            chunk_files = sorted(
                store.events_dir("run-chunk", "m-1").glob("events_*.parquet")
            )
            self.assertEqual(len(chunk_files), 3)

            events = store.read_events("run-chunk", "m-1")
            self.assertEqual([e.seq for e in events], list(range(1, 8)))

    def test_run_id_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ParquetEventStore(Path(tmp))
            ts = datetime.datetime(2025, 3, 14, 14, 30, 0)
            for run_id in ("run-A", "run-B"):
                mgr = EventManager(run_id=run_id, mission_id="same-m", store=store)
                mgr.emit(
                    event_type=EventType.ORDER_FILLED,
                    timestamp_utc=ts,
                    symbol="AAPL.XNAS",
                    payload=OrderFilledPayload(
                        last_px=Decimal("150"), last_qty=Decimal("10")
                    ),
                )
                mgr.save_and_reset()

            self.assertEqual(len(store.read_events("run-A", "same-m")), 1)
            self.assertEqual(len(store.read_events("run-B", "same-m")), 1)

    def test_signal_factor_buffering_saves_reference_parquet(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ParquetEventStore(Path(tmp))
            mgr = EventManager(run_id="run-f", mission_id="m-1", store=store)
            day = datetime.date(2025, 3, 14)
            mgr.buffer_signal_factors(
                day, pd.DataFrame([{"symbol": "AAPL.XNAS", "clv": 0.9}])
            )
            mgr.buffer_signal_factors(
                day, pd.DataFrame([{"symbol": "MSFT.XNAS", "clv": 0.8}])
            )
            mgr.save_and_reset()

            df = store.read_reference("run-f", "m-1", "2025-03-14_signal_factors")
            self.assertEqual(len(df), 2)
            self.assertListEqual(df["symbol"].tolist(), ["AAPL.XNAS", "MSFT.XNAS"])

    def test_10000_symbol_synthetic_storage_footprint(self) -> None:
        """Verify 10,000-symbol universe + passed-only watchlist stays compact on disk."""
        with tempfile.TemporaryDirectory() as tmp:
            store = ParquetEventStore(Path(tmp))
            mgr = EventManager(
                run_id="run-10k",
                mission_id="swing-us",
                store=store,
                record_level=EventRecordLevel.STANDARD,
            )
            ts = datetime.datetime(2025, 3, 14, 13, 30, 0)

            universe_df = pd.DataFrame(
                {"symbol": [f"SYM{i:05d}.XNAS" for i in range(10_000)]}
            )
            universe_ref = mgr.save_reference("universe", universe_df)
            mgr.emit(
                event_type=EventType.MISSION_STARTED,
                timestamp_utc=ts,
                reference_file=universe_ref,
                payload=MissionStartedPayload(
                    preset_name="swing_v1",
                    universe_size=10_000,
                    starting_balance=Decimal("100000"),
                ),
            )
            # Only 120 symbols passed watchlist out of 10,000
            passed_df = pd.DataFrame(
                {
                    "symbol": [f"SYM{i:05d}.XNAS" for i in range(120)],
                    "atr_pct": [0.03] * 120,
                }
            )
            mgr.emit(
                event_type=EventType.WATCHLIST_CREATED,
                timestamp_utc=ts,
                payload=WatchlistCreatedPayload(
                    universe_size=10_000,
                    passed_count=120,
                    passed_symbols_preview=[f"SYM{i:05d}.XNAS" for i in range(20)],
                ),
                reference_name="2025-03-14_watchlist",
                reference_data=passed_df,
            )
            mgr.save_and_reset()

            mission_dir = Path(tmp) / "run-10k" / "swing-us"
            total_bytes = sum(
                p.stat().st_size for p in mission_dir.rglob("*.parquet")
            )
            # 10,000-symbol universe + watchlist + events should be well under 500 KB
            self.assertLess(total_bytes, 500_000)

            loaded_universe = store.read_reference("run-10k", "swing-us", "universe")
            self.assertEqual(len(loaded_universe), 10_000)


if __name__ == "__main__":
    unittest.main()
