from __future__ import annotations

import datetime
import unittest
from typing import Any
from uuid import uuid4

from config import POSTGRES_CONFIG
from market_data.calendar.manager import (
    MarketCalendarManager,
    parse_calendar_item,
)
from market_data.calendar.repository import MarketCalendarRepository
from market_data.corporate_actions.manager import (
    CorporateActionsManager,
    parse_corporate_action_item,
    parse_corporate_action_items,
)
from market_data.corporate_actions.repository import CorporateActionsRepository
from market_data.data.auditor import AlpacaRateLimiter
from market_data.db import DatabasePool, init_schema
from market_data.schemas import (
    CorporateActionFields,
    CorporateActionsSyncResult,
    MarketCalendarFields,
    SummaryIndexRecord,
)
from market_data.summary.repository import SummaryIndexRepository


class CalendarParsingTest(unittest.TestCase):
    def test_winter_est_and_summer_edt_and_early_close_utc_conversion(self) -> None:
        now = datetime.datetime(2026, 12, 26, 12, 0, 0)

        # Winter EST (-05:00): 09:30-16:00 ET -> 14:30-21:00 UTC; 0400-2000 ET -> 09:00-01:00+1d UTC
        winter = parse_calendar_item(
            {
                "date": "2026-12-21",
                "open": "09:30",
                "close": "16:00",
                "session_open": "0400",
                "session_close": "2000",
                "settlement_date": "2026-12-22",
            },
            now_naive=now,
        )
        self.assertEqual(winter.open, datetime.datetime(2026, 12, 21, 9, 30))
        self.assertEqual(winter.close, datetime.datetime(2026, 12, 21, 16, 0))
        self.assertEqual(winter.open_utc, datetime.datetime(2026, 12, 21, 14, 30))
        self.assertEqual(winter.close_utc, datetime.datetime(2026, 12, 21, 21, 0))
        self.assertEqual(winter.session_open_utc, datetime.datetime(2026, 12, 21, 9, 0))
        self.assertEqual(winter.session_close_utc, datetime.datetime(2026, 12, 22, 1, 0))
        self.assertIsNone(winter.open_utc.tzinfo)
        self.assertIsNone(winter.close_utc.tzinfo)

        # Summer EDT (-04:00): 09:30-16:00 ET -> 13:30-20:00 UTC; 0400-2000 ET -> 08:00-00:00+1d UTC
        summer = parse_calendar_item(
            {
                "date": "2026-07-01",
                "open": "09:30",
                "close": "16:00",
                "session_open": "0400",
                "session_close": "2000",
                "settlement_date": "2026-07-02",
            },
            now_naive=now,
        )
        self.assertEqual(summer.open_utc, datetime.datetime(2026, 7, 1, 13, 30))
        self.assertEqual(summer.close_utc, datetime.datetime(2026, 7, 1, 20, 0))
        self.assertEqual(summer.session_open_utc, datetime.datetime(2026, 7, 1, 8, 0))
        self.assertEqual(summer.session_close_utc, datetime.datetime(2026, 7, 2, 0, 0))

        # Early close (Christmas Eve): 09:30-13:00 ET -> 14:30-18:00 UTC
        early = parse_calendar_item(
            {
                "date": "2026-12-24",
                "open": "09:30",
                "close": "13:00",
                "session_open": "0400",
                "session_close": "1700",
                "settlement_date": "2026-12-28",
            },
            now_naive=now,
        )
        self.assertEqual(early.close, datetime.datetime(2026, 12, 24, 13, 0))
        self.assertEqual(early.close_utc, datetime.datetime(2026, 12, 24, 18, 0))


class CorporateActionsParsingAndSyncTest(unittest.TestCase):
    def test_parse_multiple_types_and_unknown_type(self) -> None:
        now = datetime.datetime(2026, 12, 26, 12, 0, 0)

        div = parse_corporate_action_item(
            "cash_dividends",
            {
                "id": str(uuid4()),
                "symbol": "AAPL",
                "cusip": "037833100",
                "rate": 0.25,
                "special": False,
                "process_date": "2026-11-14",
                "ex_date": "2026-11-08",
                "payable_date": "2026-11-14",
            },
            now_naive=now,
        )
        self.assertEqual(div.symbol, "AAPL")
        self.assertEqual(div.corporate_action_type, "cash_dividends")
        self.assertEqual(div.payload["rate"], 0.25)

        rename_rows = parse_corporate_action_items(
            "name_changes",
            {
                "id": str(uuid4()),
                "old_symbol": "FB",
                "new_symbol": "META",
                "old_cusip": "30303M102",
                "process_date": "2022-06-09",
            },
            now_naive=now,
        )
        self.assertEqual(sorted(r.symbol for r in rename_rows), ["FB", "META"])
        self.assertEqual(rename_rows[0].id, rename_rows[1].id)
        self.assertEqual(rename_rows[0].payload["new_symbol"], "META")

        merger = parse_corporate_action_item(
            "cash_mergers",
            {
                "id": str(uuid4()),
                "acquiree_symbol": "ATVI",
                "acquiree_cusip": "00507V109",
                "rate": 95.0,
                "process_date": "2023-10-13",
            },
            now_naive=now,
        )
        self.assertEqual(merger.symbol, "ATVI")

        future_type = parse_corporate_action_item(
            "capital_gains_distributions",
            {
                "id": str(uuid4()),
                "symbol": "VTI",
                "process_date": "2026-12-20",
                "short_term_rate": 0.12,
            },
            now_naive=now,
        )
        self.assertEqual(future_type.corporate_action_type, "capital_gains_distributions")
        self.assertEqual(future_type.payload["short_term_rate"], 0.12)

    def test_incremental_lookback_uses_max_process_date_minus_7_days(self) -> None:
        seen_ranges: list[tuple[datetime.date, datetime.date]] = []

        class _FakeCAClient:
            def get_corporate_actions(self, req: Any) -> dict[str, Any]:
                assert req.limit is None, "limit must be None so alpaca-py paginates all pages"
                seen_ranges.append((req.start, req.end))
                return {}

        class _FakeCARepo:
            def get_max_process_date(self) -> datetime.date | None:
                return datetime.date(2026, 12, 20)

            def upsert_many(
                self,
                records: list[CorporateActionFields],
                *,
                start_date: datetime.date,
                end_date: datetime.date,
            ) -> CorporateActionsSyncResult:
                return CorporateActionsSyncResult(
                    start_date=start_date,
                    end_date=end_date,
                    total_fetched=len(records),
                    inserted=0,
                    updated=0,
                    unchanged=0,
                )

        mgr = CorporateActionsManager(
            client=_FakeCAClient(),  # type: ignore[arg-type]
            repository=_FakeCARepo(),  # type: ignore[arg-type]
            rate_limiter=AlpacaRateLimiter(requests_per_minute=60000, sleep_fn=lambda _s: None),
        )
        res = mgr.sync(end_date=datetime.date(2026, 12, 26), lookback_days=7)
        self.assertEqual(res.start_date, datetime.date(2026, 12, 13))
        self.assertEqual(seen_ranges, [(datetime.date(2026, 12, 13), datetime.date(2026, 12, 26))])


class LivePostgresCalendarAndCorporateActionsTest(unittest.TestCase):
    db: DatabasePool

    @classmethod
    def setUpClass(cls) -> None:
        cls.db = DatabasePool(POSTGRES_CONFIG)
        cls.db.open()
        init_schema(cls.db)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.db.close()

    def test_calendar_repository_upsert_and_update(self) -> None:
        test_date = datetime.date(1999, 12, 31)
        repo = MarketCalendarRepository(self.db)

        class _FakeCalClient:
            def __init__(self, close_time: str) -> None:
                self._close_time = close_time

            def get_calendar(self, _req: Any) -> list[dict[str, Any]]:
                return [
                    {
                        "date": test_date.isoformat(),
                        "open": "09:30",
                        "close": self._close_time,
                        "session_open": "0400",
                        "session_close": "2000",
                        "settlement_date": "2000-01-03",
                    }
                ]

        try:
            mgr1 = MarketCalendarManager(
                client=_FakeCalClient("16:00"),  # type: ignore[arg-type]
                repository=repo,
            )
            r1 = mgr1.sync(start_date=test_date, end_date=test_date)
            self.assertEqual(r1.inserted, 1)
            self.assertEqual(r1.updated, 0)

            # Re-sync identical -> unchanged
            r2 = mgr1.sync(start_date=test_date, end_date=test_date)
            self.assertEqual(r2.unchanged, 1)

            # Change close time -> updated & edited_at populated
            mgr2 = MarketCalendarManager(
                client=_FakeCalClient("13:00"),  # type: ignore[arg-type]
                repository=repo,
            )
            r3 = mgr2.sync(start_date=test_date, end_date=test_date)
            self.assertEqual(r3.updated, 1)

            rows = repo.get_range(test_date, test_date)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].close_utc, datetime.datetime(1999, 12, 31, 18, 0))
            self.assertIsNotNone(rows[0].edited_at)
            assert rows[0].edited_at is not None
            self.assertIsNone(rows[0].edited_at.tzinfo)
        finally:
            with self.db.transaction() as conn:
                conn.execute(
                    "DELETE FROM market_data.market_calendar WHERE date = %s",
                    (test_date,),
                )

    def test_calendar_and_summary_repositories_coexist_across_timezones(self) -> None:
        test_date = datetime.date(1999, 12, 30)
        cal_repo = MarketCalendarRepository(self.db)
        sum_repo = SummaryIndexRepository(self.db)
        now = datetime.datetime(2026, 12, 26, 12, 0, 0)

        ny_cal = MarketCalendarFields(
            timezone="America/New_York",
            date=test_date,
            open=datetime.datetime(1999, 12, 30, 9, 30),
            close=datetime.datetime(1999, 12, 30, 16, 0),
            open_utc=datetime.datetime(1999, 12, 30, 14, 30),
            close_utc=datetime.datetime(1999, 12, 30, 21, 0),
            created_at=now,
        )
        tokyo_cal = MarketCalendarFields(
            timezone="Asia/Tokyo",
            date=test_date,
            open=datetime.datetime(1999, 12, 30, 9, 0),
            close=datetime.datetime(1999, 12, 30, 15, 0),
            open_utc=datetime.datetime(1999, 12, 30, 0, 0),
            close_utc=datetime.datetime(1999, 12, 30, 6, 0),
            created_at=now,
        )

        ny_sum = SummaryIndexRecord(
            timezone="America/New_York",
            timeframe="1Day",
            source_timeframe="1Min",
            year=1999,
            month=12,
            started_at_local=datetime.datetime(1999, 12, 1, 0, 0),
            ended_at_local=datetime.datetime(2000, 1, 1, 0, 0),
            started_at_utc=datetime.datetime(1999, 12, 1, 5, 0),
            ended_at_utc=datetime.datetime(2000, 1, 1, 5, 0),
            output_file_path="/tmp/summary/new_york/1Day/1999-12.parquet",
            row_count=10,
            symbol_count=1,
            built_at=now,
            updated_at=now,
        )
        tokyo_sum = SummaryIndexRecord(
            timezone="Asia/Tokyo",
            timeframe="1Day",
            source_timeframe="1Min",
            year=1999,
            month=12,
            started_at_local=datetime.datetime(1999, 12, 1, 0, 0),
            ended_at_local=datetime.datetime(2000, 1, 1, 0, 0),
            started_at_utc=datetime.datetime(1999, 11, 30, 15, 0),
            ended_at_utc=datetime.datetime(1999, 12, 31, 15, 0),
            output_file_path="/tmp/summary/tokyo/1Day/1999-12.parquet",
            row_count=20,
            symbol_count=1,
            built_at=now,
            updated_at=now,
        )

        try:
            res = cal_repo.upsert_many(
                [ny_cal, tokyo_cal],
                start_date=test_date,
                end_date=test_date,
            )
            self.assertEqual(res.inserted, 2)

            # Default timezone returns America/New_York
            ny_row = cal_repo.get_by_date(test_date)
            self.assertIsNotNone(ny_row)
            assert ny_row is not None
            self.assertEqual(ny_row.timezone, "America/New_York")
            self.assertEqual(ny_row.open_utc, datetime.datetime(1999, 12, 30, 14, 30))

            tokyo_row = cal_repo.get_by_date(test_date, timezone="tokyo")
            self.assertIsNotNone(tokyo_row)
            assert tokyo_row is not None
            self.assertEqual(tokyo_row.timezone, "Asia/Tokyo")
            self.assertEqual(tokyo_row.open_utc, datetime.datetime(1999, 12, 30, 0, 0))

            self.assertEqual(len(cal_repo.get_range(test_date, test_date)), 1)
            self.assertEqual(
                len(cal_repo.get_range(test_date, test_date, timezone="Asia/Tokyo")),
                1,
            )

            # summary_index + summary_symbols coexist across timezones for same (timeframe, year, month)
            sum_repo.upsert(ny_sum, symbol_row_counts=[("AAPL", 10)])
            sum_repo.upsert(tokyo_sum, symbol_row_counts=[("7203", 20)])

            ny_by_month = sum_repo.get_by_month(1999, 12, timeframes=["1Day"])
            self.assertEqual(ny_by_month["1Day"].timezone, "America/New_York")
            self.assertEqual(ny_by_month["1Day"].row_count, 10)

            tokyo_by_month = sum_repo.get_by_month(
                1999, 12, timeframes=["1Day"], timezone="tokyo"
            )
            self.assertEqual(tokyo_by_month["1Day"].timezone, "Asia/Tokyo")
            self.assertEqual(tokyo_by_month["1Day"].row_count, 20)

            ny_syms = sum_repo.get_symbols_by_month(1999, 12, timeframe="1Day")
            self.assertEqual([(s.timezone, s.symbol) for s in ny_syms], [("America/New_York", "AAPL")])

            tokyo_syms = sum_repo.get_symbols_by_month(
                1999, 12, timeframe="1Day", timezone="Asia/Tokyo"
            )
            self.assertEqual([(s.timezone, s.symbol) for s in tokyo_syms], [("Asia/Tokyo", "7203")])
        finally:
            with self.db.transaction() as conn:
                conn.execute(
                    "DELETE FROM market_data.market_calendar WHERE date = %s",
                    (test_date,),
                )
                conn.execute(
                    "DELETE FROM market_data.summary_index WHERE year = 1999 AND month = 12 AND timeframe = '1Day'"
                )

    def test_corporate_actions_repository_upsert_and_jsonb_roundtrip(self) -> None:
        test_id = uuid4()
        repo = CorporateActionsRepository(self.db)
        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)

        try:
            rec1 = parse_corporate_action_item(
                "forward_splits",
                {
                    "id": str(test_id),
                    "symbol": "__TEST_SPLIT__",
                    "cusip": "000000000",
                    "old_rate": 1,
                    "new_rate": 4,
                    "process_date": "2026-06-01",
                    "ex_date": "2026-06-01",
                },
                now_naive=now,
            )
            r1 = repo.upsert_many(
                [rec1],
                start_date=datetime.date(2026, 6, 1),
                end_date=datetime.date(2026, 6, 1),
            )
            self.assertEqual(r1.inserted, 1)

            # Identical re-upsert -> unchanged
            r2 = repo.upsert_many(
                [rec1],
                start_date=datetime.date(2026, 6, 1),
                end_date=datetime.date(2026, 6, 1),
            )
            self.assertEqual(r2.unchanged, 1)

            # Updated payload -> updated & edited_at populated
            rec2 = rec1.model_copy(
                update={"payload": {**rec1.payload, "new_rate": 10}}
            )
            r3 = repo.upsert_many(
                [rec2],
                start_date=datetime.date(2026, 6, 1),
                end_date=datetime.date(2026, 6, 1),
            )
            self.assertEqual(r3.updated, 1)

            fetched = repo.get_by_symbol("__TEST_SPLIT__", action_types=["forward_splits"])
            self.assertEqual(len(fetched), 1)
            self.assertEqual(fetched[0].symbol, "__TEST_SPLIT__")
            self.assertEqual(fetched[0].payload["new_rate"], 10)
            self.assertIsNotNone(fetched[0].edited_at)

            # Verify multi-symbol name_change writes 2 rows under composite PK (id, symbol)
            rename_id = uuid4()
            rename_rows = parse_corporate_action_items(
                "name_changes",
                {
                    "id": str(rename_id),
                    "old_symbol": "__TEST_OLD__",
                    "new_symbol": "__TEST_NEW__",
                    "process_date": "2026-06-02",
                },
                now_naive=now,
            )
            r_ren = repo.upsert_many(
                rename_rows,
                start_date=datetime.date(2026, 6, 2),
                end_date=datetime.date(2026, 6, 2),
            )
            self.assertEqual(r_ren.inserted, 2)
            self.assertEqual(len(repo.get_by_symbol("__TEST_OLD__")), 1)
            self.assertEqual(len(repo.get_by_symbol("__TEST_NEW__")), 1)
        finally:
            with self.db.transaction() as conn:
                conn.execute(
                    "DELETE FROM market_data.corporate_actions WHERE symbol IN ('__TEST_SPLIT__', '__TEST_OLD__', '__TEST_NEW__')"
                )


if __name__ == "__main__":
    unittest.main()
