"""End-to-end integration test for extensible multi-timezone summary timeframes (Plan 02)."""

from __future__ import annotations

import datetime
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from gui.components.summary_charts import (
    build_coverage_heatmap_figure,
    build_symbol_summary_figure,
)
from gui.summary.symbol_loader import load_symbol_summary
from market_data.provider import (
    CoarsePreFilterUniverseProvider,
    StaticUniverseProvider,
    TrailingLookbackConfig,
)
from market_data.schemas import (
    BarIndexRecord,
    MarketCalendarFields,
    SummaryIndexRecord,
)
from market_data.summary import (
    ScreenerFilterSpec,
    clear_summary_caches,
    discover_summary_months,
    discover_summary_timezones,
    read_month_with_sidecar,
    run_screener,
)
from market_data.summary.runner import MarketDataSummaryRunner
from market_data.summary.timezones import local_datetime_to_naive_utc
from schemas import SummaryConfig

NY_TZ = ZoneInfo("America/New_York")
UTC_TZ = datetime.timezone.utc


def _write_raw(path: Path, rows: Sequence[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pandas(pd.DataFrame(rows), preserve_index=False), path)


def _ny_cal_day(d: datetime.date) -> MarketCalendarFields:
    return MarketCalendarFields(
        timezone="America/New_York",
        date=d,
        open=datetime.datetime.combine(d, datetime.time(9, 30)),
        close=datetime.datetime.combine(d, datetime.time(16, 0)),
        open_utc=local_datetime_to_naive_utc(d, datetime.time(9, 30), "America/New_York"),
        close_utc=local_datetime_to_naive_utc(d, datetime.time(16, 0), "America/New_York"),
        session_open=datetime.datetime.combine(d, datetime.time(4, 0)),
        session_close=datetime.datetime.combine(d, datetime.time(20, 0)),
        session_open_utc=local_datetime_to_naive_utc(d, datetime.time(4, 0), "America/New_York"),
        session_close_utc=local_datetime_to_naive_utc(d, datetime.time(20, 0), "America/New_York"),
    )


def _tokyo_cal_day(d: datetime.date) -> MarketCalendarFields:
    return MarketCalendarFields(
        timezone="Asia/Tokyo",
        date=d,
        open=datetime.datetime.combine(d, datetime.time(9, 0)),
        close=datetime.datetime.combine(d, datetime.time(15, 0)),
        open_utc=local_datetime_to_naive_utc(d, datetime.time(9, 0), "Asia/Tokyo"),
        close_utc=local_datetime_to_naive_utc(d, datetime.time(15, 0), "Asia/Tokyo"),
        session_open=datetime.datetime.combine(d, datetime.time(9, 0)),
        session_close=datetime.datetime.combine(d, datetime.time(15, 0)),
        session_open_utc=local_datetime_to_naive_utc(d, datetime.time(9, 0), "Asia/Tokyo"),
        session_close_utc=local_datetime_to_naive_utc(d, datetime.time(15, 0), "Asia/Tokyo"),
    )


class _StubBarIndexRepo:
    def __init__(self, records: Sequence[BarIndexRecord]) -> None:
        self._records = list(records)

    def get_audited(
        self,
        *,
        timeframe: str | None = None,
        symbols: Sequence[str] | None = None,
        exchanges: Sequence[str] | None = None,
        statuses: Sequence[str] | None = None,
    ) -> list[BarIndexRecord]:
        out = [r for r in self._records if r.is_audited]
        if timeframe is not None:
            out = [r for r in out if r.timeframe == timeframe]
        if symbols is not None:
            sym_set = set(symbols)
            out = [r for r in out if r.symbol in sym_set]
        return out


class _StubCalendarRepo:
    def __init__(self, days: Sequence[MarketCalendarFields]) -> None:
        self._days = sorted(days, key=lambda c: c.date)

    def get_range(
        self,
        start_date: datetime.date,
        end_date: datetime.date,
        *,
        timezone: str = "America/New_York",
    ) -> list[MarketCalendarFields]:
        return [
            c
            for c in self._days
            if c.timezone == timezone and start_date <= c.date <= end_date
        ]


class _StubSummaryIndexRepo:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, str, int, int], SummaryIndexRecord] = {}
        self.symbols: dict[tuple[str, str, int, int], dict[str, int]] = {}

    def get_by_month(
        self,
        year: int,
        month: int,
        *,
        timeframes: Sequence[str] | None = None,
        timezone: str = "America/New_York",
    ) -> dict[str, SummaryIndexRecord]:
        out: dict[str, SummaryIndexRecord] = {}
        for (tz, tf, y, m), rec in self.rows.items():
            if tz == timezone and y == year and m == month:
                if timeframes is None or tf in timeframes:
                    out[tf] = rec
        return out

    def upsert(
        self,
        record: SummaryIndexRecord,
        *,
        symbol_row_counts: Sequence[tuple[str, int]] | None = None,
    ) -> None:
        key = (record.timezone, record.timeframe, record.year, record.month)
        self.rows[key] = record
        if symbol_row_counts is not None:
            self.symbols[key] = {s: c for s, c in symbol_row_counts}


class TestExtensibleMultiTimezoneSummaryE2E(unittest.TestCase):
    def setUp(self) -> None:
        clear_summary_caches()

    def test_full_pipeline_1sec_and_1min_multi_timezone_to_screener_prefilter_and_gui(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw_dir = root / "raw"
            summary_dir = root / "summary"

            # Calendar spanning Jan 29..Feb 2 (cross-month week) + Feb 5..Feb 9
            ny_days = [
                _ny_cal_day(d)
                for d in (
                    datetime.date(2024, 1, 29),
                    datetime.date(2024, 1, 31),
                    datetime.date(2024, 2, 2),
                    datetime.date(2024, 2, 5),
                    datetime.date(2024, 2, 9),
                )
            ]
            tokyo_days = [
                _tokyo_cal_day(d)
                for d in (
                    datetime.date(2024, 1, 29),
                    datetime.date(2024, 2, 2),
                    datetime.date(2024, 2, 5),
                    datetime.date(2024, 2, 9),
                )
            ]
            cal_repo = _StubCalendarRepo([*ny_days, *tokyo_days])
            idx_repo = _StubSummaryIndexRepo()

            # Synthetic 1Sec raw file for AAPL (Feb 2, 2024 RTH)
            sec_feb = raw_dir / "1Sec" / "AAPL_2024-02.parquet"
            t_rth_open = local_datetime_to_naive_utc(
                datetime.date(2024, 2, 2), datetime.time(9, 30), "America/New_York"
            )
            _write_raw(
                sec_feb,
                [
                    {
                        "timestamp": t_rth_open + datetime.timedelta(seconds=1),
                        "open": 185.0,
                        "high": 185.4,
                        "low": 184.9,
                        "close": 185.2,
                        "volume": 200.0,
                        "trade_count": 4.0,
                        "vwap": 185.1,
                    },
                    {
                        "timestamp": t_rth_open + datetime.timedelta(seconds=12),
                        "open": 185.2,
                        "high": 185.8,
                        "low": 185.1,
                        "close": 185.7,
                        "volume": 300.0,
                        "trade_count": 6.0,
                        "vwap": 185.5,
                    },
                ],
            )

            # Synthetic 1Min raw files for AAPL (Jan + Feb) and 7203 (Jan + Feb)
            aapl_jan = raw_dir / "1Min" / "AAPL_2024-01.parquet"
            aapl_feb = raw_dir / "1Min" / "AAPL_2024-02.parquet"
            jp_jan = raw_dir / "1Min" / "7203_2024-01.parquet"
            jp_feb = raw_dir / "1Min" / "7203_2024-02.parquet"
            _write_raw(
                aapl_jan,
                [
                    {
                        "timestamp": local_datetime_to_naive_utc(
                            datetime.date(2024, 1, 29), datetime.time(10, 0), "America/New_York"
                        ),
                        "open": 180.0,
                        "high": 182.0,
                        "low": 179.0,
                        "close": 181.0,
                        "volume": 1000.0,
                        "trade_count": 20.0,
                        "vwap": 180.8,
                    },
                ],
            )
            _write_raw(
                aapl_feb,
                [
                    {
                        "timestamp": local_datetime_to_naive_utc(
                            datetime.date(2024, 2, 2), datetime.time(14, 0), "America/New_York"
                        ),
                        "open": 181.0,
                        "high": 186.0,
                        "low": 180.5,
                        "close": 185.0,
                        "volume": 2000.0,
                        "trade_count": 40.0,
                        "vwap": 184.0,
                    },
                    {
                        "timestamp": local_datetime_to_naive_utc(
                            datetime.date(2024, 2, 9), datetime.time(11, 0), "America/New_York"
                        ),
                        "open": 185.0,
                        "high": 190.0,
                        "low": 184.0,
                        "close": 189.0,
                        "volume": 2500.0,
                        "trade_count": 50.0,
                        "vwap": 188.0,
                    },
                ],
            )
            _write_raw(
                jp_jan,
                [
                    {
                        "timestamp": local_datetime_to_naive_utc(
                            datetime.date(2024, 1, 29), datetime.time(10, 0), "Asia/Tokyo"
                        ),
                        "open": 3000.0,
                        "high": 3050.0,
                        "low": 2990.0,
                        "close": 3040.0,
                        "volume": 500.0,
                        "trade_count": 10.0,
                        "vwap": 3025.0,
                    },
                ],
            )
            _write_raw(
                jp_feb,
                [
                    {
                        "timestamp": local_datetime_to_naive_utc(
                            datetime.date(2024, 2, 2), datetime.time(11, 0), "Asia/Tokyo"
                        ),
                        "open": 3040.0,
                        "high": 3120.0,
                        "low": 3030.0,
                        "close": 3100.0,
                        "volume": 800.0,
                        "trade_count": 15.0,
                        "vwap": 3080.0,
                    },
                ],
            )

            t_audit = datetime.datetime(2024, 2, 10, 8, 0)
            bar_repo = _StubBarIndexRepo(
                [
                    BarIndexRecord(
                        symbol="AAPL", timeframe="1Sec", year=2024, month=2,
                        started_at=datetime.datetime(2024, 2, 1),
                        ended_at=datetime.datetime(2024, 3, 1),
                        file_path=str(sec_feb), is_audited=True, audited_at=t_audit,
                    ),
                    BarIndexRecord(
                        symbol="AAPL", timeframe="1Min", year=2024, month=1,
                        started_at=datetime.datetime(2024, 1, 1),
                        ended_at=datetime.datetime(2024, 2, 1),
                        file_path=str(aapl_jan), is_audited=True, audited_at=t_audit,
                    ),
                    BarIndexRecord(
                        symbol="AAPL", timeframe="1Min", year=2024, month=2,
                        started_at=datetime.datetime(2024, 2, 1),
                        ended_at=datetime.datetime(2024, 3, 1),
                        file_path=str(aapl_feb), is_audited=True, audited_at=t_audit,
                    ),
                    BarIndexRecord(
                        symbol="7203", timeframe="1Min", year=2024, month=1,
                        started_at=datetime.datetime(2024, 1, 1),
                        ended_at=datetime.datetime(2024, 2, 1),
                        file_path=str(jp_jan), is_audited=True, audited_at=t_audit,
                    ),
                    BarIndexRecord(
                        symbol="7203", timeframe="1Min", year=2024, month=2,
                        started_at=datetime.datetime(2024, 2, 1),
                        ended_at=datetime.datetime(2024, 3, 1),
                        file_path=str(jp_feb), is_audited=True, audited_at=t_audit,
                    ),
                ]
            )

            # 1) Config-driven multi-source run in America/New_York
            ny_cfg = SummaryConfig.model_validate(
                {
                    "market_timezone": "new_york",
                    "assignments": {
                        "1s": ["5s", "15s"],
                        "1m": ["5m", "1h", "1d", "1w", "1mo"],
                    },
                }
            )
            ny_runner = MarketDataSummaryRunner(
                summary_dir=summary_dir,
                bar_index_repo=bar_repo,
                calendar_repo=cal_repo,
                summary_index_repo=idx_repo,
                market_timezone=ny_cfg.market_timezone,
            )
            ny_rep = ny_runner.run(assignments=ny_cfg.iter_assignments(), max_workers=1)
            self.assertEqual(ny_rep.months_failed, 0)

            # 2) Config-driven run in Asia/Tokyo
            tokyo_cfg = SummaryConfig.model_validate(
                {
                    "market_timezone": "jst",
                    "assignments": {"1Min": ["1Day", "1Week", "1Month"]},
                }
            )
            tokyo_runner = MarketDataSummaryRunner(
                summary_dir=summary_dir,
                bar_index_repo=bar_repo,
                calendar_repo=cal_repo,
                summary_index_repo=idx_repo,
                market_timezone=tokyo_cfg.market_timezone,
            )
            tokyo_rep = tokyo_runner.run(
                assignments=tokyo_cfg.iter_assignments(), max_workers=1
            )
            self.assertEqual(tokyo_rep.months_failed, 0)

            # 3) Discovery across both timezones
            tzs = discover_summary_timezones(summary_dir)
            self.assertEqual([t.slug for t in tzs], ["new_york", "tokyo"])
            self.assertEqual(
                len(discover_summary_months(summary_dir, "5Sec", timezone="America/New_York")),
                1,
            )
            self.assertEqual(
                len(discover_summary_months(summary_dir, "1Week", timezone="Asia/Tokyo")),
                1,
            )

            # 4) Verify started_at_utc sidecar join on 5Sec
            sc_5s = summary_dir / "new_york" / "indicators_5Sec" / "2024-02.parquet"
            sc_5s.parent.mkdir(parents=True, exist_ok=True)
            pq.write_table(
                pa.table(
                    {
                        "symbol": ["AAPL"],
                        "started_at_utc": [t_rth_open],
                        "session": ["rth"],
                        "micro_alpha": [0.95],
                    }
                ),
                sc_5s,
            )
            m5s = discover_summary_months(summary_dir, "5Sec", timezone="America/New_York")[0]
            df5s, ex5s = read_month_with_sidecar(
                summary_dir, m5s, columns=None, filters=None
            )
            self.assertEqual(ex5s, ["micro_alpha"])
            self.assertAlmostEqual(float(df5s.iloc[0]["micro_alpha"]), 0.95)

            # 5) Screener & CoarsePreFilterUniverseProvider (zero-lookahead 1Week + Tokyo 1Day)
            scr_ny = run_screener(
                summary_dir,
                ScreenerFilterSpec(
                    timezone="new_york",
                    timeframe="1Week",
                    sessions=["rth"],
                    min_close=150.0,
                ),
                start_date=datetime.date(2024, 2, 1),
                end_date=datetime.date(2024, 2, 9),
                include_custom_metrics=False,
            )
            self.assertEqual([r.symbol for r in scr_ny.rows if r.passed], ["AAPL"])

            tokyo_pf = CoarsePreFilterUniverseProvider(
                base_provider=StaticUniverseProvider(["7203"]),
                summary_dir=summary_dir,
                spec=ScreenerFilterSpec(
                    timezone="tokyo",
                    timeframe="1Day",
                    sessions=["rth"],
                    min_close=3000.0,
                ),
                lookback=TrailingLookbackConfig(value=10, unit="trading_days"),
            )
            self.assertEqual(
                tokyo_pf.get_symbols(
                    datetime.date(2024, 2, 5), datetime.date(2024, 2, 9)
                ),
                ["7203"],
            )

            # 6) GUI symbol loader & Plotly chart builders across 5Sec NY & 1Week Tokyo
            res_5s = load_symbol_summary(
                summary_dir,
                "AAPL",
                "5Sec",
                "2024-02",
                "2024-02",
                ["rth"],
                timezone="America/New_York",
            )
            fig_5s = build_symbol_summary_figure(
                res_5s.display_df,
                timeframe="5Sec",
                combined_daily=False,
                timezone=res_5s.timezone,
            )
            self.assertIn("1s Bars", str(fig_5s.to_dict()["data"][0]["text"][0]))

            res_jp = load_symbol_summary(
                summary_dir,
                "7203",
                "1Week",
                "2024-02",
                "2024-02",
                ["rth"],
                timezone="Asia/Tokyo",
            )
            fig_jp = build_symbol_summary_figure(
                res_jp.display_df,
                timeframe="1Week",
                combined_daily=False,
                timezone=res_jp.timezone,
            )
            self.assertIn(
                "Tokyo (Asia/Tokyo)", str(fig_jp.to_dict()["data"][0]["text"][0])
            )
            hm_jp = build_coverage_heatmap_figure(
                discover_summary_months(summary_dir, timezone="Asia/Tokyo"),
                {},
                "1Week",
                timezone="Asia/Tokyo",
            )
            self.assertEqual(len(hm_jp.to_dict()["data"]), 1)

            # 7) Fail-fast checks
            with self.assertRaises(ValueError):
                SummaryConfig.model_validate({"assignments": {"1Tick": ["5Sec"]}})
            with self.assertRaises(ValueError):
                SummaryConfig.model_validate({"assignments": {"5Min": ["1Hour"]}})
            with self.assertRaises(ValueError):
                SummaryConfig.model_validate({"market_timezone": "Mars/Olympus"})


if __name__ == "__main__":
    unittest.main()
