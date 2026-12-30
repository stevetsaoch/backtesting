from __future__ import annotations

import datetime
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from pydantic import ValidationError

from market_data.provider import (
    CatalogBarLoader,
    CatalogCoverageError,
    CoarsePreFilterUniverseProvider,
    CorporateActionIndex,
    LookbackWindow,
    MissingSummaryDataError,
    PostgresUniverseProvider,
    StaticUniverseProvider,
    TradingCalendarService,
    TrailingLookbackConfig,
    et_datetime_to_naive_utc,
    local_datetime_to_naive_utc,
    resolve_trailing_lookback,
    utc_to_ny_time,
)
from market_data.schemas import (
    CorporateActionFields,
    MarketCalendarFields,
    NautilusBarIndexRecord,
)
from market_data.summary.protocol import BAR_SUMMARY_ARROW_SCHEMA
from market_data.summary.screener import clear_summary_caches
from market_data.summary.screener_models import (
    FilterRule,
    ScreenerFilterSpec,
    ScreenerFunnelStage,
    ScreenerResult,
    ScreenerSymbolRow,
)
from market_data.summary.screeners.protocol import (
    ScreenerContext,
    ScreenerMetricFormatKind,
)
from market_data.summary.screeners.registry import (
    register_metric,
    register_screener,
    reset_screener_plugin_registry,
)
from market_data.transformer.transformer import (
    CatalogDataTransformer,
    build_bar_type,
    build_equity_instrument,
)
from schemas import WarmupDataDatetimeDeltaPreset


class _FakeCalendarRepo:
    def __init__(self, rows: list[MarketCalendarFields]) -> None:
        self._rows = rows
        self.calls: list[tuple[datetime.date, datetime.date]] = []

    def get_range(
        self, start_date: datetime.date, end_date: datetime.date
    ) -> list[MarketCalendarFields]:
        self.calls.append((start_date, end_date))
        return [r for r in self._rows if start_date <= r.date <= end_date]


class _FakeAssetRepo:
    def __init__(
        self,
        symbols: list[str],
        *,
        status_by_symbol: dict[str, str] | None = None,
    ) -> None:
        self._symbols = symbols
        self._status_by_symbol = status_by_symbol
        self.last_statuses: Sequence[str] | None = None

    def get_symbols(self, exchanges=None, status=None, statuses=None, asset_class=None):
        _ = (exchanges, status, asset_class)
        self.last_statuses = statuses
        if self._status_by_symbol is None or statuses is None:
            return list(self._symbols)
        allowed = set(statuses)
        return [s for s in self._symbols if self._status_by_symbol.get(s, "active") in allowed]


class _FakeNautilusIndexRepo:
    def __init__(
        self, records: dict[tuple[str, str, int, int], NautilusBarIndexRecord]
    ) -> None:
        self._records = records

    def get_by_symbols(self, symbols, bar_type_suffix=None):
        out = {}
        sym_set = set(symbols)
        for k, v in self._records.items():
            if k[0] not in sym_set:
                continue
            if bar_type_suffix is not None and not k[1].endswith(f"-{bar_type_suffix}"):
                continue
            out[k] = v
        return out


class _FakeCorporateActionsRepo:
    def __init__(self, rows: list[CorporateActionFields]) -> None:
        self._rows = rows

    def get_by_symbols_in_range(
        self, symbols, start_date, end_date, action_types=None
    ):
        sym_set = set(symbols)
        type_set = set(action_types) if action_types else None
        out = []
        for r in self._rows:
            if r.symbol not in sym_set:
                continue
            if type_set is not None and r.corporate_action_type not in type_set:
                continue
            d = r.ex_date or r.effective_date or r.process_date
            if d is not None and start_date <= d <= end_date:
                out.append(r)
        return out


def _make_cal_row(
    d: datetime.date,
    close_t: datetime.time = datetime.time(16, 0),
) -> MarketCalendarFields:
    open_et = datetime.datetime.combine(d, datetime.time(9, 30))
    close_et = datetime.datetime.combine(d, close_t)
    s_open_et = datetime.datetime.combine(d, datetime.time(4, 0))
    s_close_et = datetime.datetime.combine(d, datetime.time(20, 0))
    return MarketCalendarFields(
        date=d,
        open=open_et,
        close=close_et,
        open_utc=et_datetime_to_naive_utc(d, datetime.time(9, 30)),
        close_utc=et_datetime_to_naive_utc(d, close_t),
        session_open=s_open_et,
        session_close=s_close_et,
        session_open_utc=et_datetime_to_naive_utc(d, datetime.time(4, 0)),
        session_close_utc=et_datetime_to_naive_utc(d, datetime.time(20, 0)),
        settlement_date=d,
    )


def _make_nb_rec(
    sym: str, bar_type: str, year: int, month: int, status: str = "transformed"
) -> NautilusBarIndexRecord:
    return NautilusBarIndexRecord(
        symbol=sym,
        timeframe="1Min",
        venue="NASDAQ",
        bar_type=bar_type,
        year=year,
        month=month,
        status=status,  # type: ignore[arg-type]
        source_file_path=f"/tmp/{sym}.parquet",
    )


class TestTradingCalendarService(unittest.TestCase):
    def test_dst_and_early_close(self) -> None:
        winter = datetime.date(2025, 1, 15)  # EST (-05:00)
        summer = datetime.date(2025, 7, 15)  # EDT (-04:00)
        early = datetime.date(2025, 11, 28)  # Day after Thanksgiving, 13:00 ET
        repo = _FakeCalendarRepo(
            [
                _make_cal_row(winter),
                _make_cal_row(summer),
                _make_cal_row(early, close_t=datetime.time(13, 0)),
            ]
        )
        svc = TradingCalendarService(repo)
        svc.preload(datetime.date(2025, 1, 1), datetime.date(2025, 12, 31))

        w = svc.get_session_bounds_utc(winter)
        self.assertIsNotNone(w)
        assert w is not None
        self.assertEqual(w.open_utc, datetime.datetime(2025, 1, 15, 14, 30))
        self.assertEqual(w.close_utc, datetime.datetime(2025, 1, 15, 21, 0))
        self.assertFalse(w.is_early_close)

        s = svc.get_session_bounds_utc(summer)
        assert s is not None
        self.assertEqual(s.open_utc, datetime.datetime(2025, 7, 15, 13, 30))
        self.assertEqual(s.close_utc, datetime.datetime(2025, 7, 15, 20, 0))

        e = svc.get_session_bounds_utc(early)
        assert e is not None
        self.assertTrue(e.is_early_close)
        self.assertEqual(e.close_utc, datetime.datetime(2025, 11, 28, 18, 0))
        # Clamp 15:30 ET forced close to 13:00 ET (18:00 UTC)
        self.assertEqual(
            svc.resolve_et_time_utc(early, datetime.time(15, 30), clamp_to_close=True),
            datetime.datetime(2025, 11, 28, 18, 0),
        )
        self.assertEqual(
            utc_to_ny_time(datetime.datetime(2025, 1, 15, 14, 30)),
            datetime.time(9, 30),
        )
        # Cached: no extra repo calls
        self.assertEqual(len(repo.calls), 1)

    def test_shift_trading_days(self) -> None:
        days = [
            datetime.date(2025, 1, 2),
            datetime.date(2025, 1, 3),
            datetime.date(2025, 1, 6),
            datetime.date(2025, 1, 7),
        ]
        svc = TradingCalendarService(_FakeCalendarRepo([_make_cal_row(d) for d in days]))
        self.assertEqual(
            svc.shift_trading_days(datetime.date(2025, 1, 6), -2),
            datetime.date(2025, 1, 2),
        )
        self.assertEqual(
            svc.shift_trading_days(datetime.date(2025, 1, 2), 2),
            datetime.date(2025, 1, 6),
        )

    def test_multi_timezone_local_datetime_and_calendar_service(self) -> None:
        day = datetime.date(2025, 1, 15)
        # Asia/Tokyo is UTC+9 (no DST): 09:00 JST -> 00:00 UTC
        self.assertEqual(
            local_datetime_to_naive_utc(day, datetime.time(9, 0), "Asia/Tokyo"),
            datetime.datetime(2025, 1, 15, 0, 0),
        )
        # Default matches et_datetime_to_naive_utc
        self.assertEqual(
            local_datetime_to_naive_utc(day, datetime.time(9, 30)),
            et_datetime_to_naive_utc(day, datetime.time(9, 30)),
        )

        ny_row = _make_cal_row(day)
        tokyo_row = MarketCalendarFields(
            timezone="Asia/Tokyo",
            date=day,
            open=datetime.datetime(2025, 1, 15, 9, 0),
            close=datetime.datetime(2025, 1, 15, 15, 0),
            open_utc=datetime.datetime(2025, 1, 15, 0, 0),
            close_utc=datetime.datetime(2025, 1, 15, 6, 0),
        )
        repo = _FakeCalendarRepo([ny_row, tokyo_row])
        tokyo_svc = TradingCalendarService(repo, timezone="tokyo")
        self.assertEqual(tokyo_svc.timezone, "Asia/Tokyo")
        bounds = tokyo_svc.get_session_bounds_utc(day)
        self.assertIsNotNone(bounds)
        assert bounds is not None
        self.assertEqual(bounds.open_utc, datetime.datetime(2025, 1, 15, 0, 0))
        self.assertEqual(bounds.close_utc, datetime.datetime(2025, 1, 15, 6, 0))
        # Clamp 16:00 JST to 15:00 JST close (06:00 UTC)
        self.assertEqual(
            tokyo_svc.resolve_local_time_utc(
                day, datetime.time(16, 0), clamp_to_close=True
            ),
            datetime.datetime(2025, 1, 15, 6, 0),
        )


class TestUniverseAndCorporateActions(unittest.TestCase):
    def test_static_universe(self) -> None:
        u = StaticUniverseProvider(["msft", "aapl", "AAPL"])
        self.assertEqual(
            u.get_symbols(datetime.date(2025, 1, 1), datetime.date(2025, 1, 31)),
            ["AAPL", "MSFT"],
        )

    def test_postgres_universe_coverage_and_corporate_action_exclusion(self) -> None:
        bt_aapl = "AAPL.NASDAQ-1-MINUTE-LAST-EXTERNAL"
        bt_msft = "MSFT.NASDAQ-1-MINUTE-LAST-EXTERNAL"
        bt_bad = "BAD.NASDAQ-1-MINUTE-LAST-EXTERNAL"
        records = {
            ("AAPL", bt_aapl, 2025, 1): _make_nb_rec("AAPL", bt_aapl, 2025, 1, "transformed"),
            ("AAPL", bt_aapl, 2025, 2): _make_nb_rec("AAPL", bt_aapl, 2025, 2, "audited_match"),
            ("MSFT", bt_msft, 2025, 1): _make_nb_rec("MSFT", bt_msft, 2025, 1, "replaced"),
            ("MSFT", bt_msft, 2025, 2): _make_nb_rec("MSFT", bt_msft, 2025, 2, "transformed"),
            ("BAD", bt_bad, 2025, 1): _make_nb_rec("BAD", bt_bad, 2025, 1, "transformed"),
            ("BAD", bt_bad, 2025, 2): _make_nb_rec("BAD", bt_bad, 2025, 2, "failed"),
        }
        ca_repo = _FakeCorporateActionsRepo(
            [
                CorporateActionFields(
                    id=uuid4(),
                    symbol="MSFT",
                    corporate_action_type="forward_splits",
                    ex_date=datetime.date(2025, 2, 10),
                    payload={"symbol": "MSFT"},
                )
            ]
        )
        provider = PostgresUniverseProvider(
            asset_repo=_FakeAssetRepo(["AAPL", "MSFT", "BAD"]),
            nautilus_index_repo=_FakeNautilusIndexRepo(records),
            venue="NASDAQ",
            require_complete_months=True,
            corporate_action_index=CorporateActionIndex(ca_repo),
            exclude_action_types=["forward_splits"],
        )
        syms = provider.get_symbols(
            datetime.datetime(2025, 1, 1),
            datetime.datetime(2025, 2, 28, 23, 59, 59),
        )
        self.assertEqual(syms, ["AAPL"])


class TestCatalogBarLoader(unittest.TestCase):
    def test_fast_load_matches_nautilus_catalog_bars(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cat_path = Path(tmp) / "catalog"
            bar_type, bar_step = build_bar_type("AAPL", "NASDAQ", "1Min")
            instrument = build_equity_instrument("AAPL", "NASDAQ")

            raw_df = pd.DataFrame(
                {
                    "timestamp": pd.to_datetime(
                        [
                            "2025-01-02 14:30:00",
                            "2025-01-02 14:31:00",
                            "2025-01-02 14:32:00",
                        ]
                    ),
                    "open": [100.12, 100.50, 101.00],
                    "high": [100.60, 101.20, 101.40],
                    "low": [100.00, 100.40, 100.80],
                    "close": [100.50, 101.00, 101.25],
                    "volume": [1000.0, 1500.0, 2000.0],
                }
            )
            transformer = CatalogDataTransformer(cat_path)
            outcome = transformer.transform_and_audit_month(
                raw_df,
                year=2025,
                month=1,
                bar_type=bar_type,
                instrument=instrument,
                bar_step=bar_step,
            )
            self.assertEqual(outcome.status, "transformed")

            idx_repo = _FakeNautilusIndexRepo(
                {("AAPL", str(bar_type), 2025, 1): _make_nb_rec("AAPL", str(bar_type), 2025, 1)}
            )
            loader = CatalogBarLoader(
                cat_path, nautilus_index_repo=idx_repo, strict_coverage=True
            )
            start = datetime.datetime(2025, 1, 2, 14, 0, 0)
            end = datetime.datetime(2025, 1, 2, 15, 0, 0)

            res = loader.load(
                instrument_ids=[str(instrument.id)],
                bar_types_by_instrument={instrument.id: [bar_type]},
                start=start,
                end=end,
            )
            self.assertEqual(len(res.instruments), 1)
            self.assertEqual(res.missing_months, [])

            expected = loader.catalog.bars(
                bar_types=[str(bar_type)],
                instrument_ids=[str(instrument.id)],
                start=start,
                end=end,
            )
            self.assertEqual(len(res.bars), len(expected))
            for got, exp in zip(res.bars, expected):
                self.assertEqual(got.ts_event, exp.ts_event)
                self.assertEqual(got.ts_init, exp.ts_init)
                self.assertEqual(got.open, exp.open)
                self.assertEqual(got.high, exp.high)
                self.assertEqual(got.low, exp.low)
                self.assertEqual(got.close, exp.close)
                self.assertEqual(got.volume, exp.volume)

    def test_strict_coverage_raises_on_missing_month(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cat_path = Path(tmp) / "catalog"
            bar_type, _ = build_bar_type("AAPL", "NASDAQ", "1Min")
            loader = CatalogBarLoader(
                cat_path,
                nautilus_index_repo=_FakeNautilusIndexRepo({}),
                strict_coverage=True,
            )
            with self.assertRaises(CatalogCoverageError):
                loader.verify_coverage(
                    [bar_type],
                    datetime.datetime(2025, 1, 1),
                    datetime.datetime(2025, 1, 31),
                )


def _make_summary_row(
    *,
    symbol: str,
    day: datetime.date,
    close: float = 50.0,
    volume: float = 100_000.0,
    trade_count: int = 200,
) -> dict[str, object]:
    start_et = datetime.datetime(day.year, day.month, day.day, 9, 30)
    end_et = datetime.datetime(day.year, day.month, day.day, 16, 0)
    return {
        "symbol": symbol,
        "date": day,
        "started_at_local": start_et,
        "ended_at_local": end_et,
        "started_at_utc": start_et + datetime.timedelta(hours=5),
        "ended_at_utc": end_et + datetime.timedelta(hours=5),
        "session": "rth",
        "open": close,
        "high": close * 1.02,
        "low": close * 0.98,
        "close": close,
        "volume": volume,
        "vwap": close,
        "dollar_volume": close * volume,
        "trade_count": trade_count,
        "bar_count": 390,
    }


def _write_summary_month(path: Path, rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pylist(rows, schema=BAR_SUMMARY_ARROW_SCHEMA), path)


def _weekday_calendar(
    start: datetime.date,
    end: datetime.date,
    *,
    holidays: set[datetime.date] | None = None,
) -> TradingCalendarService:
    hols = holidays or set()
    rows: list[MarketCalendarFields] = []
    cur = start
    while cur <= end:
        if cur.weekday() < 5 and cur not in hols:
            rows.append(_make_cal_row(cur))
        cur += datetime.timedelta(days=1)
    return TradingCalendarService(_FakeCalendarRepo(rows))


class TestTrailingLookbackResolver(unittest.TestCase):
    def test_trading_days_across_weekend_and_holiday(self) -> None:
        # Good Friday 2024-03-29 is a holiday; Monday 2024-04-01's prior trading day is Thu 2024-03-28
        cal = _weekday_calendar(
            datetime.date(2024, 3, 1),
            datetime.date(2024, 4, 15),
            holidays={datetime.date(2024, 3, 29)},
        )
        lb = resolve_trailing_lookback(
            datetime.date(2024, 4, 1),
            TrailingLookbackConfig(value=3, unit="trading_days"),
            cal,
        )
        self.assertEqual(lb.reference_start_date, datetime.date(2024, 4, 1))
        self.assertEqual(lb.end_date, datetime.date(2024, 3, 28))
        # 3 trading days ending 2024-03-28: Mar 26, Mar 27, Mar 28
        self.assertEqual(lb.start_date, datetime.date(2024, 3, 26))
        self.assertLess(lb.end_date, lb.reference_start_date)

    def test_months_lookback_leap_and_non_leap_year(self) -> None:
        cal_2024 = _weekday_calendar(datetime.date(2024, 1, 1), datetime.date(2024, 3, 31))
        lb_leap = resolve_trailing_lookback(
            datetime.date(2024, 3, 1),
            TrailingLookbackConfig(value=1, unit="months"),
            cal_2024,
        )
        self.assertEqual(lb_leap.start_date, datetime.date(2024, 2, 1))
        self.assertEqual(lb_leap.end_date, datetime.date(2024, 2, 29))

        cal_2023 = _weekday_calendar(datetime.date(2023, 1, 1), datetime.date(2023, 3, 31))
        lb_non_leap = resolve_trailing_lookback(
            datetime.date(2023, 3, 1),
            TrailingLookbackConfig(value=1, unit="months"),
            cal_2023,
        )
        self.assertEqual(lb_non_leap.start_date, datetime.date(2023, 2, 1))
        self.assertEqual(lb_non_leap.end_date, datetime.date(2023, 2, 28))

    def test_utc_to_et_date_conversion_edge_cases(self) -> None:
        cal = _weekday_calendar(datetime.date(2024, 2, 1), datetime.date(2024, 3, 15))
        cfg = TrailingLookbackConfig(value=5, unit="trading_days")
        # 2024-03-01 14:30 UTC (9:30 EST) and 2024-03-02 00:30 UTC (19:30 EST on Mar 1)
        # both map to ET trading date 2024-03-01 and must NOT include 2024-03-01.
        lb_open = resolve_trailing_lookback(datetime.datetime(2024, 3, 1, 14, 30), cfg, cal)
        lb_late = resolve_trailing_lookback(datetime.datetime(2024, 3, 2, 0, 30), cfg, cal)
        self.assertEqual(lb_open.reference_start_date, datetime.date(2024, 3, 1))
        self.assertEqual(lb_late.reference_start_date, datetime.date(2024, 3, 1))
        self.assertEqual(lb_open.end_date, datetime.date(2024, 2, 29))
        self.assertEqual(lb_late.end_date, datetime.date(2024, 2, 29))

    def test_validators_reject_invalid_config_and_lookahead_bounds(self) -> None:
        with self.assertRaises(ValidationError):
            TrailingLookbackConfig(value=0, unit="trading_days")
        with self.assertRaises(ValidationError):
            LookbackWindow(
                start_date=datetime.date(2024, 3, 1),
                end_date=datetime.date(2024, 3, 5),
                reference_start_date=datetime.date(2024, 3, 5),
            )
        with self.assertRaises(ValidationError):
            LookbackWindow(
                start_date=datetime.date(2024, 3, 6),
                end_date=datetime.date(2024, 3, 5),
                reference_start_date=datetime.date(2024, 3, 10),
            )


class TestCoarsePreFilterUniverseProvider(unittest.TestCase):
    def setUp(self) -> None:
        clear_summary_caches()
        reset_screener_plugin_registry()

    def tearDown(self) -> None:
        reset_screener_plugin_registry()

    def test_zero_lookahead_and_consecutive_windows_and_empty_short_circuit(self) -> None:
        cal = _weekday_calendar(datetime.date(2024, 1, 1), datetime.date(2024, 4, 30))
        with tempfile.TemporaryDirectory() as tmp:
            summary_dir = Path(tmp) / "summary"
            # Jan: PASS_LB is liquid ($10M/day), SPIKE_IN_WIN is illiquid ($5K/day)
            jan_rows = [
                _make_summary_row(symbol="PASS_LB", day=datetime.date(2024, 1, d), close=100.0, volume=100_000.0)
                for d in (25, 26, 29, 30, 31)
            ] + [
                _make_summary_row(symbol="SPIKE_IN_WIN", day=datetime.date(2024, 1, d), close=5.0, volume=1_000.0)
                for d in (25, 26, 29, 30, 31)
            ]
            # Feb (IS window): roles reverse! SPIKE_IN_WIN explodes to $50M/day, PASS_LB drops to $5K/day
            feb_rows = [
                _make_summary_row(symbol="PASS_LB", day=datetime.date(2024, 2, d), close=5.0, volume=1_000.0)
                for d in (1, 2, 26, 27, 28, 29)
            ] + [
                _make_summary_row(symbol="SPIKE_IN_WIN", day=datetime.date(2024, 2, d), close=100.0, volume=500_000.0)
                for d in (1, 2, 26, 27, 28, 29)
            ]
            _write_summary_month(summary_dir / "1Day" / "2024-01.parquet", jan_rows)
            _write_summary_month(summary_dir / "1Day" / "2024-02.parquet", feb_rows)

            spec = ScreenerFilterSpec(
                timeframe="1Day",
                start_month="2020-01",  # baked-in GUI month range must be ignored for trailing lookback
                end_month="2020-02",
                sessions=["rth"],
                min_avg_dollar_volume=1_000_000.0,
            )
            provider = CoarsePreFilterUniverseProvider(
                base_provider=StaticUniverseProvider(["PASS_LB", "SPIKE_IN_WIN"]),
                summary_dir=summary_dir,
                spec=spec,
                lookback=TrailingLookbackConfig(value=5, unit="trading_days"),
                calendar_service=cal,
            )

            # Window 1 (IS: Feb 2024) screens strictly on late Jan 2024 -> PASS_LB only
            is_syms, is_diag = provider.resolve_with_diagnostics(
                datetime.datetime(2024, 2, 1, 14, 30),
                datetime.datetime(2024, 2, 29, 21, 0),
            )
            self.assertEqual(is_syms, ["PASS_LB"])
            self.assertEqual(is_diag.lookback.end_date, datetime.date(2024, 1, 31))
            self.assertEqual(is_diag.base_count, 2)
            self.assertEqual(is_diag.passed_count, 1)

            # Window 2 (OOS: Mar 2024) screens strictly on late Feb 2024 -> SPIKE_IN_WIN only
            oos_syms, oos_diag = provider.resolve_with_diagnostics(
                datetime.datetime(2024, 3, 1, 14, 30),
                datetime.datetime(2024, 3, 28, 20, 0),
            )
            self.assertEqual(oos_syms, ["SPIKE_IN_WIN"])
            self.assertEqual(oos_diag.lookback.end_date, datetime.date(2024, 2, 29))

            # Empty base provider short-circuits without touching missing summary_dir
            empty_provider = CoarsePreFilterUniverseProvider(
                base_provider=StaticUniverseProvider([]),
                summary_dir=Path(tmp) / "does_not_exist",
                spec=spec,
                lookback=TrailingLookbackConfig(value=5, unit="trading_days"),
                calendar_service=cal,
                on_missing_summary="raise",
            )
            syms_empty, diag_empty = empty_provider.resolve_with_diagnostics(
                datetime.date(2024, 2, 1), datetime.date(2024, 2, 29)
            )
            self.assertEqual(syms_empty, [])
            self.assertEqual(diag_empty.base_count, 0)

    def test_strict_any_missing_month_policies(self) -> None:
        cal = _weekday_calendar(datetime.date(2015, 12, 1), datetime.date(2016, 2, 15))
        with tempfile.TemporaryDirectory() as tmp:
            summary_dir = Path(tmp) / "summary"
            # Only 2016-01 exists; 2015-12 is MISSING for a 20-trading-day lookback before 2016-01-20
            _write_summary_month(
                summary_dir / "1Day" / "2016-01.parquet",
                [_make_summary_row(symbol="AAPL", day=datetime.date(2016, 1, 15))],
            )
            spec = ScreenerFilterSpec(timeframe="1Day", sessions=["rth"], min_close=10.0)
            lb_cfg = TrailingLookbackConfig(value=20, unit="trading_days")
            base = StaticUniverseProvider(["AAPL", "MSFT"])

            # 1. raise (default)
            p_raise = CoarsePreFilterUniverseProvider(
                base_provider=base,
                summary_dir=summary_dir,
                spec=spec,
                lookback=lb_cfg,
                calendar_service=cal,
                on_missing_summary="raise",
            )
            with self.assertRaises(MissingSummaryDataError) as ctx:
                p_raise.get_symbols(datetime.date(2016, 1, 20), datetime.date(2016, 1, 29))
            self.assertIn("2015-12", str(ctx.exception))
            self.assertEqual(ctx.exception.missing_months, ("2015-12",))

            # 2. empty
            p_empty = CoarsePreFilterUniverseProvider(
                base_provider=base,
                summary_dir=summary_dir,
                spec=spec,
                lookback=lb_cfg,
                calendar_service=cal,
                on_missing_summary="empty",
            )
            syms_e, diag_e = p_empty.resolve_with_diagnostics(
                datetime.date(2016, 1, 20), datetime.date(2016, 1, 29)
            )
            self.assertEqual(syms_e, [])
            self.assertEqual(diag_e.missing_summary_months, ["2015-12"])
            self.assertFalse(diag_e.bypassed)

            # 3. bypass
            p_bypass = CoarsePreFilterUniverseProvider(
                base_provider=base,
                summary_dir=summary_dir,
                spec=spec,
                lookback=lb_cfg,
                calendar_service=cal,
                on_missing_summary="bypass",
            )
            syms_b, diag_b = p_bypass.resolve_with_diagnostics(
                datetime.date(2016, 1, 20), datetime.date(2016, 1, 29)
            )
            self.assertEqual(syms_b, ["AAPL", "MSFT"])
            self.assertEqual(diag_b.missing_summary_months, ["2015-12"])
            self.assertTrue(diag_b.bypassed)

    def test_custom_metric_and_custom_screener_execute_through_prefilter(self) -> None:
        @register_metric
        class _DvPerTrade:
            key: str = "prefilter_dv_per_trade"
            label: str = "$ Vol / Trade"
            unit: str = "$"
            format_kind: ScreenerMetricFormatKind = "currency"

            def compute(self, rows: Sequence[ScreenerSymbolRow]) -> dict[str, float]:
                return {
                    r.symbol: r.avg_daily_dollar_volume / max(r.avg_trade_count, 1.0)
                    for r in rows
                }

        @register_screener
        class _TopOneCloseScreener:
            name: str = "prefilter_top_close"
            description: str = "Top-K by last_close"
            default_params: dict[str, Any] = {"top_k": 1}

            def screen(
                self, context: ScreenerContext, params: dict[str, Any]
            ) -> ScreenerResult:
                top_k = int(params["top_k"])
                ordered = sorted(context.rows, key=lambda r: (-r.last_close, r.symbol))
                winners = {r.symbol for r in ordered[:top_k]}
                evaluated = [
                    r.model_copy(update={"passed": r.symbol in winners})
                    for r in context.rows
                ]
                return ScreenerResult(
                    spec=context.spec,
                    total_symbols=len(context.rows),
                    passed_symbols=len(winners),
                    rows=evaluated,
                    funnel=[
                        ScreenerFunnelStage(
                            label="Universe", remaining=len(context.rows), eliminated=0
                        ),
                        ScreenerFunnelStage(
                            label=f"Top {top_k} Close",
                            remaining=len(winners),
                            eliminated=len(context.rows) - len(winners),
                        ),
                    ],
                )

        cal = _weekday_calendar(datetime.date(2024, 1, 1), datetime.date(2024, 2, 29))
        with tempfile.TemporaryDirectory() as tmp:
            summary_dir = Path(tmp) / "summary"
            _write_summary_month(
                summary_dir / "1Day" / "2024-01.parquet",
                [
                    _make_summary_row(symbol="HIGH_DPT", day=datetime.date(2024, 1, 31), close=80.0, volume=100_000.0, trade_count=100),
                    _make_summary_row(symbol="HIGH_PX", day=datetime.date(2024, 1, 31), close=200.0, volume=1_000.0, trade_count=100),
                ],
            )
            base = StaticUniverseProvider(["HIGH_DPT", "HIGH_PX"])
            lb = TrailingLookbackConfig(value=1, unit="trading_days")

            # Declarative spec using CustomMetricPlugin in extra_rules
            p_decl = CoarsePreFilterUniverseProvider(
                base_provider=base,
                summary_dir=summary_dir,
                spec=ScreenerFilterSpec(
                    timeframe="1Day",
                    sessions=["rth"],
                    extra_rules=[
                        FilterRule(field="prefilter_dv_per_trade", operator=">=", threshold=50_000.0)
                    ],
                ),
                lookback=lb,
                calendar_service=cal,
            )
            self.assertEqual(
                p_decl.get_symbols(datetime.date(2024, 2, 1), datetime.date(2024, 2, 29)),
                ["HIGH_DPT"],
            )

            # Named CustomScreenerPlugin via spec.screener_name
            p_custom = CoarsePreFilterUniverseProvider(
                base_provider=base,
                summary_dir=summary_dir,
                spec=ScreenerFilterSpec(
                    timeframe="1Day",
                    sessions=["rth"],
                    screener_name="prefilter_top_close",
                    screener_params={"top_k": 1},
                ),
                lookback=lb,
                calendar_service=cal,
            )
            syms_c, diag_c = p_custom.resolve_with_diagnostics(
                datetime.date(2024, 2, 1), datetime.date(2024, 2, 29)
            )
            self.assertEqual(syms_c, ["HIGH_PX"])
            self.assertEqual(diag_c.screener_name, "prefilter_top_close")


class TestWarmupCoverageAlignmentAndStatuses(unittest.TestCase):
    def test_warmup_crossing_prior_month_and_configurable_statuses(self) -> None:
        cal = _weekday_calendar(datetime.date(2025, 1, 1), datetime.date(2025, 2, 28))
        bt_full = "FULL.NASDAQ-1-MINUTE-LAST-EXTERNAL"
        bt_feb_only = "FEB_ONLY.NASDAQ-1-MINUTE-LAST-EXTERNAL"
        bt_inactive = "OLD_CO.NASDAQ-1-MINUTE-LAST-EXTERNAL"
        records = {
            ("FULL", bt_full, 2025, 1): _make_nb_rec("FULL", bt_full, 2025, 1),
            ("FULL", bt_full, 2025, 2): _make_nb_rec("FULL", bt_full, 2025, 2),
            ("FEB_ONLY", bt_feb_only, 2025, 2): _make_nb_rec("FEB_ONLY", bt_feb_only, 2025, 2),
            ("OLD_CO", bt_inactive, 2025, 1): _make_nb_rec("OLD_CO", bt_inactive, 2025, 1),
            ("OLD_CO", bt_inactive, 2025, 2): _make_nb_rec("OLD_CO", bt_inactive, 2025, 2),
        }
        asset_repo = _FakeAssetRepo(
            ["FULL", "FEB_ONLY", "OLD_CO"],
            status_by_symbol={"FULL": "active", "FEB_ONLY": "active", "OLD_CO": "inactive"},
        )
        # Mission starts on 2nd trading day of Feb 2025 (2025-02-04) with -5 trading-day warmup -> crosses into Jan 2025
        warmup = WarmupDataDatetimeDeltaPreset(unit="day", value=-5)

        # Default statuses=("active",) excludes inactive OLD_CO and warmup excludes FEB_ONLY
        p_active = PostgresUniverseProvider(
            asset_repo=asset_repo,
            nautilus_index_repo=_FakeNautilusIndexRepo(records),
            venue="NASDAQ",
            warmup_delta_preset=warmup,
            calendar_service=cal,
        )
        self.assertEqual(
            p_active.get_symbols(
                datetime.datetime(2025, 2, 4, 14, 30),
                datetime.datetime(2025, 2, 28, 21, 0),
            ),
            ["FULL"],
        )
        self.assertEqual(asset_repo.last_statuses, ["active"])

        # Explicit statuses=("active", "inactive") includes both FULL and OLD_CO
        p_both = PostgresUniverseProvider(
            asset_repo=asset_repo,
            nautilus_index_repo=_FakeNautilusIndexRepo(records),
            venue="NASDAQ",
            statuses=("active", "inactive"),
            warmup_delta_preset=warmup,
            calendar_service=cal,
        )
        self.assertEqual(
            p_both.get_symbols(
                datetime.datetime(2025, 2, 4, 14, 30),
                datetime.datetime(2025, 2, 28, 21, 0),
            ),
            ["FULL", "OLD_CO"],
        )

        # CoarsePreFilterUniverseProvider forwards coverage_start_dt for warmup while anchoring lookback to data_start
        with tempfile.TemporaryDirectory() as tmp:
            summary_dir = Path(tmp) / "summary"
            _write_summary_month(
                summary_dir / "1Day" / "2025-02.parquet",
                [_make_summary_row(symbol="FULL", day=datetime.date(2025, 2, 3), close=100.0)],
            )
            p_no_warmup = PostgresUniverseProvider(
                asset_repo=asset_repo,
                nautilus_index_repo=_FakeNautilusIndexRepo(records),
                venue="NASDAQ",
            )
            prefilter = CoarsePreFilterUniverseProvider(
                base_provider=p_no_warmup,
                summary_dir=summary_dir,
                spec=ScreenerFilterSpec(timeframe="1Day", sessions=["rth"], min_close=10.0),
                lookback=TrailingLookbackConfig(value=1, unit="trading_days"),
                calendar_service=cal,
            )
            # coverage_start_dt in Jan excludes FEB_ONLY, while 1-day lookback before 2025-02-04 is 2025-02-03 (in Feb only!)
            syms, diag = prefilter.resolve_with_diagnostics(
                datetime.datetime(2025, 2, 4, 14, 30),
                datetime.datetime(2025, 2, 28, 21, 0),
                coverage_start_dt=datetime.datetime(2025, 1, 28, 14, 30),
            )
            self.assertEqual(syms, ["FULL"])
            self.assertEqual(diag.lookback.start_date, datetime.date(2025, 2, 3))
            self.assertEqual(diag.lookback.end_date, datetime.date(2025, 2, 3))
            self.assertEqual(diag.lookback.reference_start_date, datetime.date(2025, 2, 4))

    def test_prefilter_multi_timezone_tokyo_and_weekly_and_error_context(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            summary_dir = Path(tmp) / "summary"
            _write_summary_month(
                summary_dir / "tokyo" / "1Day" / "2025-01.parquet",
                [
                    _make_summary_row(symbol="7203", day=datetime.date(2025, 1, 10), close=3000.0),
                    _make_summary_row(symbol="6758", day=datetime.date(2025, 1, 10), close=50.0),
                ],
            )
            _write_summary_month(
                summary_dir / "new_york" / "1Week" / "2025-01.parquet",
                [
                    _make_summary_row(symbol="AAPL", day=datetime.date(2025, 1, 10), close=200.0),
                ],
            )

            tokyo_pf = CoarsePreFilterUniverseProvider(
                base_provider=StaticUniverseProvider(["7203", "6758"]),
                summary_dir=summary_dir,
                spec=ScreenerFilterSpec(
                    timezone="tokyo",
                    timeframe="1Day",
                    sessions=["rth"],
                    min_close=1000.0,
                ),
                lookback=TrailingLookbackConfig(value=5, unit="trading_days"),
            )
            syms, diag = tokyo_pf.resolve_with_diagnostics(
                datetime.date(2025, 1, 14),
                datetime.date(2025, 1, 20),
            )
            self.assertEqual(syms, ["7203"])
            self.assertEqual(diag.spec.timezone, "Asia/Tokyo")

            ny_week_pf = CoarsePreFilterUniverseProvider(
                base_provider=StaticUniverseProvider(["AAPL"]),
                summary_dir=summary_dir,
                spec=ScreenerFilterSpec(
                    timezone="new_york",
                    timeframe="1wk",  # type: ignore[arg-type]
                    sessions=["rth"],
                    min_close=100.0,
                ),
                lookback=TrailingLookbackConfig(value=5, unit="trading_days"),
            )
            w_syms = ny_week_pf.get_symbols(
                datetime.date(2025, 1, 14),
                datetime.date(2025, 1, 20),
            )
            self.assertEqual(w_syms, ["AAPL"])

            # Missing summary error includes timezone + timeframe context
            with self.assertRaises(MissingSummaryDataError) as ctx:
                tokyo_pf.resolve_with_diagnostics(
                    datetime.date(2025, 3, 5),
                    datetime.date(2025, 3, 10),
                )
            self.assertIn("Asia/Tokyo", str(ctx.exception))
            self.assertIn("1Day", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
