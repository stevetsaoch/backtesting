from __future__ import annotations

import datetime
import tempfile
import unittest
from pathlib import Path
from typing import Any

import pandas as pd
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit

from market_data.data.auditor import (
    AlpacaRateLimiter,
    BarDataAuditor,
    bars_match_first_and_last,
    canonical_filename,
    parse_timeframe,
)
from market_data.schemas import BarIndexRecord
from schemas import DataAuditConfig


class _FakeBarSet:
    def __init__(self, df: pd.DataFrame) -> None:
        self.df = df


def _make_month_bars(
    symbol: str,
    year: int,
    month: int,
    *,
    open_price: float = 100.0,
    close_price: float = 101.0,
    extra_bar: bool = False,
) -> pd.DataFrame:
    ts1 = pd.Timestamp(year=year, month=month, day=2, hour=14, minute=30, tz="UTC")
    ts2 = pd.Timestamp(year=year, month=month, day=20, hour=19, minute=59, tz="UTC")
    rows = [
        {
            "symbol": symbol,
            "timestamp": ts1,
            "open": open_price,
            "high": open_price + 2.0,
            "low": open_price - 1.0,
            "close": open_price + 1.0,
            "volume": 1000.0,
            "trade_count": 10.0,
            "vwap": open_price + 0.5,
        },
        {
            "symbol": symbol,
            "timestamp": ts2,
            "open": close_price - 1.0,
            "high": close_price + 1.0,
            "low": close_price - 2.0,
            "close": close_price,
            "volume": 2000.0,
            "trade_count": 20.0,
            "vwap": close_price - 0.25,
        },
    ]
    if extra_bar:
        ts_mid = pd.Timestamp(year=year, month=month, day=10, hour=15, minute=0, tz="UTC")
        rows.insert(
            1,
            {
                "symbol": symbol,
                "timestamp": ts_mid,
                "open": open_price,
                "high": open_price + 1.0,
                "low": open_price - 1.0,
                "close": open_price,
                "volume": 500.0,
                "trade_count": 5.0,
                "vwap": open_price,
            },
        )
    return pd.DataFrame(rows).set_index(["symbol", "timestamp"])


class _FakeHistoricalClient:
    def __init__(
        self,
        bars_by_sym_month: dict[str, dict[tuple[int, int], pd.DataFrame]],
        *,
        fail_symbols: set[str] | None = None,
    ) -> None:
        self._bars = bars_by_sym_month
        self._fail_symbols = fail_symbols or set()
        self.calls: list[tuple[str, str, int, int]] = []

    def get_stock_bars(self, request: Any) -> _FakeBarSet:
        sym = str(request.symbol_or_symbols)
        if sym in self._fail_symbols:
            raise RuntimeError(f"Simulated Alpaca error for {sym}")
        tf_str = str(request.timeframe)
        sym_months = self._bars.get(sym, {})

        if request.timeframe.unit == TimeFrameUnit.Month:
            rows = []
            req_start = (
                pd.Timestamp(request.start).tz_localize(None)
                if request.start is not None
                else None
            )
            req_end = (
                pd.Timestamp(request.end).tz_localize(None)
                if request.end is not None
                else None
            )
            for (y, m) in sorted(sym_months.keys()):
                ts_naive = pd.Timestamp(year=y, month=m, day=1)
                if req_start is not None and ts_naive < req_start:
                    continue
                if req_end is not None and ts_naive >= req_end:
                    continue
                ts = pd.Timestamp(year=y, month=m, day=1, tz="UTC")
                rows.append(
                    {
                        "symbol": sym,
                        "timestamp": ts,
                        "open": 100.0,
                        "high": 105.0,
                        "low": 95.0,
                        "close": 102.0,
                        "volume": 10000.0,
                        "trade_count": 100.0,
                        "vwap": 101.0,
                    }
                )
            if not rows:
                return _FakeBarSet(pd.DataFrame())
            return _FakeBarSet(pd.DataFrame(rows).set_index(["symbol", "timestamp"]))

        if request.timeframe.unit == TimeFrameUnit.Day:
            return _FakeBarSet(pd.DataFrame())

        ym = (request.start.year, request.start.month)
        self.calls.append((sym, tf_str, ym[0], ym[1]))
        df = sym_months.get(ym, pd.DataFrame())
        return _FakeBarSet(df)


class _InMemoryAssetRepo:
    def __init__(self, symbols: list[str]) -> None:
        self._symbols = symbols

    def get_symbols(self, **kwargs: Any) -> list[str]:
        return list(self._symbols)


class _InMemoryBarIndexRepo:
    def __init__(self) -> None:
        self.records: dict[tuple[str, str, int, int], BarIndexRecord] = {}

    def get_by_symbol(self, symbol: str, timeframe: str) -> dict[tuple[int, int], BarIndexRecord]:
        return {
            (y, m): rec
            for (s, tf, y, m), rec in self.records.items()
            if s == symbol and tf == timeframe
        }

    def upsert_checked(
        self,
        *,
        symbol: str,
        timeframe: str,
        year: int,
        month: int,
        started_at: datetime.datetime,
        ended_at: datetime.datetime,
        file_path: str,
        checked_at: datetime.datetime | None = None,
    ) -> None:
        key = (symbol, timeframe, year, month)
        prev = self.records.get(key)
        self.records[key] = BarIndexRecord(
            symbol=symbol,
            timeframe=timeframe,
            year=year,
            month=month,
            started_at=started_at,
            ended_at=ended_at,
            file_path=file_path,
            is_checked=True,
            checked_date=checked_at,
            is_audited=prev.is_audited if prev else False,
            audited_date=prev.audited_date if prev else None,
        )

    def upsert_audited(
        self,
        *,
        symbol: str,
        timeframe: str,
        year: int,
        month: int,
        started_at: datetime.datetime,
        ended_at: datetime.datetime,
        file_path: str,
        checked_at: datetime.datetime | None = None,
        audited_at: datetime.datetime | None = None,
    ) -> None:
        key = (symbol, timeframe, year, month)
        self.records[key] = BarIndexRecord(
            symbol=symbol,
            timeframe=timeframe,
            year=year,
            month=month,
            started_at=started_at,
            ended_at=ended_at,
            file_path=file_path,
            is_checked=True,
            checked_date=checked_at,
            is_audited=True,
            audited_date=audited_at,
        )


class HelperFunctionTest(unittest.TestCase):
    def test_parse_timeframe_and_canonical_filename(self) -> None:
        self.assertEqual(str(parse_timeframe("1Min")), "1Min")
        self.assertEqual(str(parse_timeframe("5Min")), "5Min")
        self.assertEqual(str(parse_timeframe("1Hour")), "1Hour")
        self.assertEqual(str(parse_timeframe("1Day")), "1Day")
        self.assertEqual(str(parse_timeframe(TimeFrame(1, TimeFrameUnit.Minute))), "1Min")  # type: ignore[arg-type]

        self.assertEqual(
            canonical_filename(2018, 3),
            "2018-03-01_00:00:00|2018-04-01_00:00:00.parquet",
        )
        self.assertEqual(
            canonical_filename(2026, 12),
            "2026-12-01_00:00:00|2027-01-01_00:00:00.parquet",
        )

    def test_bars_match_first_and_last(self) -> None:
        df1 = _make_month_bars("AAA", 2026, 1, open_price=10.0, close_price=12.0)
        df2 = _make_month_bars("AAA", 2026, 1, open_price=10.0, close_price=12.0)
        ok, reason = bars_match_first_and_last(df1, df2)
        self.assertTrue(ok, reason)

        df_bad_open = _make_month_bars("AAA", 2026, 1, open_price=10.5, close_price=12.0)
        ok, reason = bars_match_first_and_last(df1, df_bad_open)
        self.assertFalse(ok)
        self.assertIn("first bar", reason)

        df_bad_close = _make_month_bars("AAA", 2026, 1, open_price=10.0, close_price=12.5)
        ok, reason = bars_match_first_and_last(df1, df_bad_close)
        self.assertFalse(ok)
        self.assertIn("last bar", reason)

        df_extra = _make_month_bars("AAA", 2026, 1, open_price=10.0, close_price=12.0, extra_bar=True)
        ok, reason = bars_match_first_and_last(df1, df_extra)
        self.assertFalse(ok)
        self.assertIn("row count", reason)


class BarDataAuditorTest(unittest.TestCase):
    def _make_auditor(
        self,
        root: Path,
        client: _FakeHistoricalClient,
        bar_repo: _InMemoryBarIndexRepo,
        symbols: list[str],
        now_utc: datetime.datetime,
    ) -> BarDataAuditor:
        cfg = DataAuditConfig(
            exchanges=["AMEX", "NASDAQ", "NYSE"],
            statuses=["active", "inactive"],
            timeframe="1Min",
            feed="sip",
            adjustment="raw",
            start_date=datetime.date(2016, 1, 1),
            audit_every_n=4,
            requests_per_minute=60000,
            rate_limit_burst=100,
            rate_limit_safety_buffer=5,
            sip_delay_minutes=20,
        )
        return BarDataAuditor(
            client=client,  # type: ignore[arg-type]
            root_directory=root,
            asset_repository=_InMemoryAssetRepo(symbols),  # type: ignore[arg-type]
            bar_index_repository=bar_repo,  # type: ignore[arg-type]
            audit_config=cfg,
            now_fn=lambda: now_utc,
            sleep_fn=lambda _s: None,
            max_retries=1,
        )

    def test_symbol_with_no_data_is_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            client = _FakeHistoricalClient({})
            bar_repo = _InMemoryBarIndexRepo()
            now = datetime.datetime(2026, 12, 25, 20, 0, tzinfo=datetime.timezone.utc)
            auditor = self._make_auditor(root, client, bar_repo, ["GHOST"], now)

            res = auditor.audit_symbol("GHOST")
            self.assertTrue(res.skipped_no_data)
            self.assertEqual(res.downloaded, 0)
            self.assertEqual(len(bar_repo.records), 0)

    def test_fresh_symbol_downloads_all_active_months(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bars = {
                "AAA": {
                    (2026, 10): _make_month_bars("AAA", 2026, 10),
                    (2026, 11): _make_month_bars("AAA", 2026, 11),
                    (2026, 12): _make_month_bars("AAA", 2026, 12),
                }
            }
            client = _FakeHistoricalClient(bars)
            bar_repo = _InMemoryBarIndexRepo()
            now = datetime.datetime(2026, 12, 25, 20, 0, tzinfo=datetime.timezone.utc)
            auditor = self._make_auditor(root, client, bar_repo, ["AAA"], now)

            res = auditor.audit_symbol("AAA")
            self.assertEqual(res.downloaded, 3)
            for m in (10, 11, 12):
                p = root / "AAA" / "1Min" / canonical_filename(2026, m)
                self.assertTrue(p.is_file())
                rec = bar_repo.records[("AAA", "1Min", 2026, m)]
                self.assertTrue(rec.is_checked)
                self.assertTrue(rec.is_audited)
                self.assertIsNotNone(rec.checked_date)
                self.assertIsNotNone(rec.audited_date)
                # Verify all bar_index timestamps are timezone-naive UTC
                self.assertIsNone(rec.started_at.tzinfo)
                self.assertIsNone(rec.ended_at.tzinfo)
                assert rec.checked_date is not None and rec.audited_date is not None
                self.assertIsNone(rec.checked_date.tzinfo)
                self.assertIsNone(rec.audited_date.tzinfo)

    def test_progressive_4_count_audit_across_two_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sym_dir = root / "AAA" / "1Min"
            sym_dir.mkdir(parents=True)

            # Create 10 existing historical months (2026-01..2026-10) + current month (2026-11)
            bars: dict[tuple[int, int], pd.DataFrame] = {}
            for m in range(1, 12):
                df = _make_month_bars("AAA", 2026, m, open_price=100.0 + m)
                bars[(2026, m)] = df
                if m <= 10:
                    df.reset_index().assign(
                        timestamp=lambda d: pd.to_datetime(d["timestamp"]).dt.tz_localize(None)
                    ).to_parquet(sym_dir / canonical_filename(2026, m), index=False)

            client = _FakeHistoricalClient({"AAA": bars})
            bar_repo = _InMemoryBarIndexRepo()
            now = datetime.datetime(2026, 11, 20, 20, 0, tzinfo=datetime.timezone.utc)
            auditor = self._make_auditor(root, client, bar_repo, ["AAA"], now)

            # Run 1:
            # M1 (oldest): audited (counter=1)
            # M2, M3: checked only (counter=2, 3)
            # M4: audited (counter=4)
            # M5, M6, M7: checked only (counter=5, 6, 7)
            # M8: audited (counter=8)
            # M9: checked only (counter=9)
            # M10 (last existing != current): re-downloaded
            # M11 (current month): downloaded
            r1 = auditor.audit_symbol("AAA")
            self.assertEqual(r1.audited, 3)  # M1, M4, M8
            self.assertEqual(r1.checked, 6)  # M2, M3, M5, M6, M7, M9
            self.assertEqual(r1.downloaded, 2)  # M10, M11
            self.assertEqual(r1.skipped_already_audited, 0)

            fetched_months_r1 = [c[3] for c in client.calls]
            self.assertEqual(fetched_months_r1, [1, 4, 8, 10, 11])

            for m in (1, 4, 8, 10, 11):
                self.assertTrue(bar_repo.records[("AAA", "1Min", 2026, m)].is_audited)
            for m in (2, 3, 5, 6, 7, 9):
                self.assertTrue(bar_repo.records[("AAA", "1Min", 2026, m)].is_checked)
                self.assertFalse(bar_repo.records[("AAA", "1Min", 2026, m)].is_audited)

            # Run 2 (still in month 11, now M11 also exists on disk):
            # M1 (is_audited=T): counter=1, skip
            # M2 (is_audited=F): counter=2, check
            # M3 (is_audited=F): counter=3, check
            # M4 (is_audited=T): counter=4 -> arms audit_next_unaudited, skip
            # M5 (is_audited=F): counter=5 -> AUDITED! (clears audit_next_unaudited)
            # M6 (is_audited=F): counter=6, check
            # M7 (is_audited=F): counter=7, check
            # M8 (is_audited=T): counter=8 -> arms audit_next_unaudited, skip
            # M9 (is_audited=F): counter=9 -> AUDITED! (clears audit_next_unaudited)
            # M10 (is_audited=T): counter=10, skip
            # M11 (current month): re-downloaded
            client.calls.clear()
            r2 = auditor.audit_symbol("AAA")
            self.assertEqual(r2.skipped_already_audited, 4)  # M1, M4, M8, M10
            self.assertEqual(r2.audited, 2)  # M5, M9
            self.assertEqual(r2.checked, 4)  # M2, M3, M6, M7
            self.assertEqual(r2.downloaded, 1)  # M11

            fetched_months_r2 = [c[3] for c in client.calls]
            self.assertEqual(fetched_months_r2, [5, 9, 11])
            self.assertTrue(bar_repo.records[("AAA", "1Min", 2026, 5)].is_audited)
            self.assertTrue(bar_repo.records[("AAA", "1Min", 2026, 9)].is_audited)

    def test_mismatch_auto_replaces_and_stale_partial_last_file_cleaned(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sym_dir = root / "BBB" / "1Min"
            sym_dir.mkdir(parents=True)

            # Oldest month (2026-09) has corrupted open price locally
            local_sep = _make_month_bars("BBB", 2026, 9, open_price=999.0)
            local_sep.reset_index().assign(
                timestamp=lambda d: pd.to_datetime(d["timestamp"]).dt.tz_localize(None)
            ).to_parquet(sym_dir / canonical_filename(2026, 9), index=False)

            # Last existing file (2026-10) has an old partial-month filename
            stale_oct_path = sym_dir / "2026-10-01_00:00:00|2026-10-15_00:00:00.parquet"
            local_oct = _make_month_bars("BBB", 2026, 10, open_price=50.0)
            local_oct.reset_index().assign(
                timestamp=lambda d: pd.to_datetime(d["timestamp"]).dt.tz_localize(None)
            ).to_parquet(stale_oct_path, index=False)

            remote_bars = {
                "BBB": {
                    (2026, 9): _make_month_bars("BBB", 2026, 9, open_price=100.0),
                    (2026, 10): _make_month_bars("BBB", 2026, 10, open_price=105.0),
                    (2026, 11): _make_month_bars("BBB", 2026, 11, open_price=110.0),
                    (2026, 12): _make_month_bars("BBB", 2026, 12, open_price=115.0),
                }
            }
            client = _FakeHistoricalClient(remote_bars)
            bar_repo = _InMemoryBarIndexRepo()
            now = datetime.datetime(2026, 12, 25, 20, 0, tzinfo=datetime.timezone.utc)
            auditor = self._make_auditor(root, client, bar_repo, ["BBB"], now)

            res = auditor.audit_symbol("BBB")
            self.assertEqual(res.audited, 1)
            self.assertEqual(res.replaced_on_mismatch, 1)
            self.assertEqual(res.downloaded, 3)  # Oct (last existing), Nov (missing), Dec (current)

            # Verify Sep was replaced with remote open=100.0
            sep_df = pd.read_parquet(sym_dir / canonical_filename(2026, 9))
            self.assertAlmostEqual(float(sep_df.iloc[0]["open"]), 100.0)

            # Verify stale partial Oct file was deleted and canonical Oct file exists
            self.assertFalse(stale_oct_path.exists())
            self.assertTrue((sym_dir / canonical_filename(2026, 10)).is_file())

    def test_run_isolates_per_symbol_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bars = {"GOOD": {(2026, 12): _make_month_bars("GOOD", 2026, 12)}}
            client = _FakeHistoricalClient(bars, fail_symbols={"BAD"})
            bar_repo = _InMemoryBarIndexRepo()
            now = datetime.datetime(2026, 12, 25, 20, 0, tzinfo=datetime.timezone.utc)
            auditor = self._make_auditor(root, client, bar_repo, ["BAD", "GOOD"], now)

            summary = auditor.run()
            self.assertEqual(summary.symbols_total, 2)
            self.assertEqual(summary.symbols_failed, 1)
            self.assertEqual(summary.failed_symbols, ["BAD"])
            self.assertEqual(summary.symbols_processed, 1)
            self.assertEqual(summary.files_downloaded, 1)


class AlpacaRateLimiterTest(unittest.TestCase):
    def test_token_bucket_burst_then_exact_refill_sleep(self) -> None:
        clock = [0.0]
        sleeps: list[float] = []

        def fake_sleep(dt: float) -> None:
            sleeps.append(dt)
            clock[0] += dt

        limiter = AlpacaRateLimiter(
            requests_per_minute=120,  # 2 req/sec -> 0.5s per token
            burst=2,
            monotonic_fn=lambda: clock[0],
            sleep_fn=fake_sleep,
        )
        # First 2 calls consume burst with zero sleep
        self.assertEqual(limiter.acquire(), 0.0)
        self.assertEqual(limiter.acquire(), 0.0)
        self.assertEqual(sleeps, [])

        # 3rd call sleeps exactly 0.5s
        slept = limiter.acquire()
        self.assertAlmostEqual(slept, 0.5, places=6)
        self.assertEqual(len(sleeps), 1)

    def test_response_hook_sleeps_until_reset_when_remaining_low(self) -> None:
        sleeps: list[float] = []
        limiter = AlpacaRateLimiter(
            requests_per_minute=190,
            safety_buffer=5,
            wall_time_fn=lambda: 1000.0,
            sleep_fn=lambda dt: sleeps.append(dt),
        )

        class _Resp:
            def __init__(self, headers: dict[str, str]) -> None:
                self.headers = headers

        # Plenty remaining -> no sleep
        limiter.on_response(_Resp({"X-RateLimit-Remaining": "50", "X-RateLimit-Reset": "1010"}))
        self.assertEqual(sleeps, [])

        # At safety buffer -> sleeps until reset + 0.15s
        limiter.on_response(_Resp({"X-RateLimit-Remaining": "5", "X-RateLimit-Reset": "1010"}))
        self.assertEqual(len(sleeps), 1)
        self.assertAlmostEqual(sleeps[0], 10.15, places=2)


if __name__ == "__main__":
    unittest.main()
