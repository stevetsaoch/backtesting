from __future__ import annotations

import datetime
import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import pandas as pd
from nautilus_trader.model import InstrumentId

from event.manager import EventManager
from event.schemas import Event, EventPayload, EventType


class _DummyEvent(Event):
    event_type: EventType = EventType.COMPOSE_ORDER_TICKET


class _SignalRawEvent(Event):
    event_type: EventType = EventType.CREATE_SIGNAL_RAW_DATA


class TestEventManager(unittest.TestCase):
    def test_save_and_reset_serializes_datetime_decimal_and_clears_buffer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manager = EventManager(root_path=root, backtesting_name="1")
            created_at = datetime.datetime(2025, 1, 6, 15, 0, 0)
            ref_df = pd.DataFrame({"a": [1, 2]})

            ev = _DummyEvent(
                created_at=created_at,
                payload=EventPayload(
                    result={
                        "dt": datetime.datetime(2025, 1, 6, 14, 30, 0),
                        "d": datetime.date(2025, 1, 6),
                        "t": datetime.time(14, 30, 0),
                        "price": Decimal("123.45"),
                    },
                    reference_file_name="ref_one",
                    reference_data=ref_df,
                ),
            )
            manager.add(ev)
            manager.save_and_reset()

            # Payload on original event is not mutated in place
            self.assertEqual(ev.payload.reference_file_name, "ref_one")
            self.assertIsNotNone(ev.payload.reference_data)

            # Buffer is cleared after save_and_reset
            self.assertEqual(len(manager._events), 0)

            event_file = root / "1" / "events" / "2025-01-06.parquet"
            self.assertTrue(event_file.exists())
            df = pd.read_parquet(event_file)
            self.assertEqual(len(df), 1)
            payload = json.loads(df.iloc[0]["payload"])
            self.assertEqual(payload["result"]["dt"], "2025-01-06T14:30:00")
            self.assertEqual(payload["result"]["d"], "2025-01-06")
            self.assertEqual(payload["result"]["t"], "14:30:00")
            self.assertEqual(payload["result"]["price"], "123.45")
            self.assertEqual(payload["reference_file_name"], "2025-01-06_ref_one")
            self.assertIsNone(payload["reference_data"])

            # Second save on the same date appends instead of overwriting
            ev2 = _DummyEvent(
                created_at=datetime.datetime(2025, 1, 6, 16, 0, 0),
                payload=EventPayload(
                    result={
                        InstrumentId.from_str("AAPL.SIM"): {"tags": {"a", "b"}},
                    },
                    reference_file_name="ref_one",
                    reference_data=pd.DataFrame({"a": [3]}),
                ),
            )
            manager.add(ev2)
            manager.save_and_reset()
            df2 = pd.read_parquet(event_file)
            self.assertEqual(len(df2), 2)
            # Reference file also merged instead of overwritten
            ref_file = root / "1" / "references" / "2025-01-06_ref_one.parquet"
            ref_out = pd.read_parquet(ref_file)
            self.assertEqual(list(ref_out["a"]), [1, 2, 3])

    def test_signal_raw_data_ignores_none_frames(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manager = EventManager(root_path=root, backtesting_name="1")
            manager.add(
                _SignalRawEvent(
                    created_at=datetime.datetime(2025, 1, 6, 15, 0, 0),
                    payload=EventPayload(result={}, reference_data=None),
                )
            )
            manager.save_and_reset()
            self.assertEqual(len(manager._events), 0)


if __name__ == "__main__":
    unittest.main()
