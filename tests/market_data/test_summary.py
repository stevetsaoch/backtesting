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

from market_data.provider.calendar import et_datetime_to_naive_utc
from market_data.schemas import (
    BarIndexRecord,
    MarketCalendarFields,
    MarketSession,
    SummaryIndexRecord,
)
from market_data.summary.bar_aggregator import (
    JOB_BAR_1DAY_ET,
    JOB_BAR_1HOUR_ET,
    ETBarSummaryBundle,
    MarketBarSummaryBundle,
    aggregate_symbol_bars,
    build_calendar_month_segments,
    build_calendar_month_weeks,
    build_calendar_week_segments,
    local_month_bounds,
)
from market_data.summary.protocol import (
    BAR_SUMMARY_ARROW_SCHEMA,
    ET_TIMEZONE,
    MonthSummaryContext,
    SummaryJobOutput,
    write_parquet_atomic,
)
from market_data.summary.repository import SummaryIndexRepository
from market_data.summary.timeframes import validate_summary_assignment
from market_data.summary.runner import MarketDataSummaryRunner, parse_year_month
from schemas import MarketDataConfig

NY_TZ = ZoneInfo(ET_TIMEZONE)
UTC_TZ = datetime.timezone.utc


def _make_cal_day(
    d: datetime.date,
    *,
    open_t: datetime.time = datetime.time(9, 30),
    close_t: datetime.time = datetime.time(16, 0),
    sess_open_t: datetime.time = datetime.time(4, 0),
    sess_close_t: datetime.time = datetime.time(20, 0),
) -> MarketCalendarFields:
    return MarketCalendarFields(
        date=d,
        open=datetime.datetime.combine(d, open_t),
        close=datetime.datetime.combine(d, close_t),
        open_utc=et_datetime_to_naive_utc(d, open_t),
        close_utc=et_datetime_to_naive_utc(d, close_t),
        session_open=datetime.datetime.combine(d, sess_open_t),
        session_close=datetime.datetime.combine(d, sess_close_t),
        session_open_utc=et_datetime_to_naive_utc(d, sess_open_t),
        session_close_utc=et_datetime_to_naive_utc(d, sess_close_t),
    )


def _et_to_utc(d: datetime.date, h: int, m: int, *, fold: int = 0) -> datetime.datetime:
    dt_et = datetime.datetime(d.year, d.month, d.day, h, m, tzinfo=NY_TZ, fold=fold)
    return dt_et.astimezone(UTC_TZ).replace(tzinfo=None)


def _write_raw_1min_parquet(path: Path, rows: Sequence[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pandas(pd.DataFrame(rows), preserve_index=False), path)


class _FakeBarIndexRepo:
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


class _FakeCalendarRepo:
    def __init__(self, days: Sequence[MarketCalendarFields]) -> None:
        self._days = sorted(days, key=lambda c: c.date)

    def get_range(
        self,
        start_date: datetime.date,
        end_date: datetime.date,
    ) -> list[MarketCalendarFields]:
        return [c for c in self._days if start_date <= c.date <= end_date]


class _InMemorySummaryIndexRepo:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, int, int], SummaryIndexRecord] = {}
        self.symbols: dict[tuple[str, int, int], dict[str, int]] = {}
        self.upsert_calls: int = 0

    def get_by_month(
        self,
        year: int,
        month: int,
        *,
        timeframes: Sequence[str] | None = None,
    ) -> dict[str, SummaryIndexRecord]:
        out: dict[str, SummaryIndexRecord] = {}
        for (tf, y, m), rec in self.rows.items():
            if y == year and m == month:
                if timeframes is None or tf in timeframes:
                    out[tf] = rec
        return out

    def upsert(
        self,
        record: SummaryIndexRecord,
        *,
        symbol_row_counts: Sequence[tuple[str, int]] | None = None,
    ) -> None:
        self.upsert_calls += 1
        key = (record.timeframe, record.year, record.month)
        self.rows[key] = record
        if symbol_row_counts is not None:
            self.symbols[key] = {sym: cnt for sym, cnt in symbol_row_counts}


class _CountingBundle(ETBarSummaryBundle):
    def __init__(self) -> None:
        super().__init__(source_timeframe="1Min")
        self.batch_calls: list[tuple[int, int, tuple[str, ...]]] = []

    def run_month_batch(
        self,
        context: MonthSummaryContext,
        target_names: Sequence[str],
    ) -> dict[str, SummaryJobOutput]:
        self.batch_calls.append((context.year, context.month, tuple(target_names)))
        return super().run_month_batch(context, target_names)


class _CustomStandaloneJob:
    def __init__(self, *, should_fail: bool = False) -> None:
        self._should_fail = should_fail

    @property
    def name(self) -> str:
        return "custom_test_summary"

    @property
    def source_timeframe(self) -> str:
        return "1Min"

    def run_month(self, context: MonthSummaryContext) -> SummaryJobOutput:
        if self._should_fail:
            raise RuntimeError("boom in custom job")
        t = pa.table(
            {
                "symbol": pa.array(["AAPL"], type=pa.string()),
                "score": pa.array([1.5], type=pa.float64()),
            }
        )
        return SummaryJobOutput(
            timeframe=self.name,
            table=t,
            started_at_utc=datetime.datetime(context.year, context.month, 1, 13, 30),
            ended_at_utc=datetime.datetime(context.year, context.month, 1, 20, 0),
            row_count=1,
            symbol_count=1,
            symbol_row_counts=(("AAPL", 1),),
        )


class TestMarketDataSummaryAggregation(unittest.TestCase):
    def test_session_pure_1hour_and_1day_aggregation_with_vwap_and_unsorted_input(
        self,
    ) -> None:
        prev_day = _make_cal_day(datetime.date(2024, 1, 12))  # Friday
        mon = _make_cal_day(datetime.date(2024, 1, 15))  # Monday (simulated trading day)
        segments = build_calendar_month_segments(2024, 1, [prev_day, mon])
        self.assertIsNotNone(segments)
        assert segments is not None

        # Unsorted input spanning Sunday overnight, pre (09:05, 09:29), rth (09:30, 09:59, 10:15), post (16:05)
        rows = [
            # RTH 09:30-10:00 (intentionally out of order)
            {
                "timestamp": _et_to_utc(datetime.date(2024, 1, 15), 9, 59),
                "open": 102.0,
                "high": 105.0,
                "low": 101.0,
                "close": 104.0,
                "volume": 200.0,
                "trade_count": 20.0,
                "vwap": 103.0,
            },
            {
                "timestamp": _et_to_utc(datetime.date(2024, 1, 15), 9, 30),
                "open": 100.0,
                "high": 103.0,
                "low": 99.0,
                "close": 102.0,
                "volume": 100.0,
                "trade_count": 10.0,
                "vwap": 101.0,
            },
            # RTH 10:00-11:00 with NaN vwap -> falls back to close (106.0)
            {
                "timestamp": _et_to_utc(datetime.date(2024, 1, 15), 10, 15),
                "open": 104.0,
                "high": 107.0,
                "low": 103.5,
                "close": 106.0,
                "volume": 50.0,
                "trade_count": 5.0,
                "vwap": float("nan"),
            },
            # PRE 09:00-09:30 (session-pure 30-min bucket, must NOT merge with 09:30 RTH)
            {
                "timestamp": _et_to_utc(datetime.date(2024, 1, 15), 9, 10),
                "open": 98.0,
                "high": 99.5,
                "low": 97.5,
                "close": 99.0,
                "volume": 40.0,
                "trade_count": 4.0,
                "vwap": 98.5,
            },
            # OVERNIGHT Sunday 21:00 ET -> must attach to Monday 2024-01-15!
            {
                "timestamp": _et_to_utc(datetime.date(2024, 1, 14), 21, 15),
                "open": 97.0,
                "high": 97.5,
                "low": 96.5,
                "close": 97.2,
                "volume": 10.0,
                "trade_count": 2.0,
                "vwap": 97.1,
            },
            # POST 16:00-17:00 with 0 volume -> vwap should be None/null
            {
                "timestamp": _et_to_utc(datetime.date(2024, 1, 15), 16, 5),
                "open": 106.0,
                "high": 106.0,
                "low": 106.0,
                "close": 106.0,
                "volume": 0.0,
                "trade_count": 0.0,
                "vwap": 0.0,
            },
        ]
        df = pd.DataFrame(rows)
        agg = aggregate_symbol_bars(
            df, symbol="AAPL", segments=segments, target_timeframes=("1Hour", "1Day")
        )
        hourly, daily = agg["1Hour"], agg["1Day"]
        self.assertEqual(hourly.schema, BAR_SUMMARY_ARROW_SCHEMA)
        self.assertEqual(daily.schema, BAR_SUMMARY_ARROW_SCHEMA)

        # Verify hourly rows (5 buckets: Sun 21:00 overnight, Mon 09:00-09:30 pre,
        # Mon 09:30-10:00 rth, Mon 10:00-11:00 rth, Mon 16:00-17:00 post)
        h_df = hourly.to_pandas()
        self.assertEqual(len(h_df), 5)
        for ts_col in ("started_at_local", "ended_at_local", "started_at_utc", "ended_at_utc"):
            self.assertIsNone(h_df[ts_col].dt.tz)
            self.assertEqual(hourly.schema.field(ts_col).type, pa.timestamp("us"))
        self.assertTrue((h_df["date"] == datetime.date(2024, 1, 15)).all())

        # Check Sunday overnight row
        ov = h_df[h_df["session"] == MarketSession.OVERNIGHT.value].iloc[0]
        self.assertEqual(ov["date"], datetime.date(2024, 1, 15))
        self.assertEqual(ov["started_at_local"], pd.Timestamp(2024, 1, 14, 21, 0))
        self.assertEqual(ov["ended_at_local"], pd.Timestamp(2024, 1, 14, 22, 0))
        self.assertEqual(ov["started_at_utc"], pd.Timestamp(2024, 1, 15, 2, 0))
        self.assertEqual(ov["ended_at_utc"], pd.Timestamp(2024, 1, 15, 3, 0))

        # Check PRE 09:00-09:30 clamped at 09:30
        pre = h_df[h_df["session"] == MarketSession.PRE.value].iloc[0]
        self.assertEqual((pre["started_at_local"].hour, pre["started_at_local"].minute), (9, 0))
        self.assertEqual((pre["ended_at_local"].hour, pre["ended_at_local"].minute), (9, 30))
        self.assertEqual((pre["started_at_utc"].hour, pre["started_at_utc"].minute), (14, 0))
        self.assertEqual((pre["ended_at_utc"].hour, pre["ended_at_utc"].minute), (14, 30))

        # Check RTH 09:30-10:00 (chronological open/close & exact VWAP)
        rth_rows = h_df[h_df["session"] == MarketSession.RTH.value].sort_values("started_at_utc")
        self.assertEqual(len(rth_rows), 2)
        rth0 = rth_rows.iloc[0]
        self.assertEqual((rth0["started_at_local"].hour, rth0["started_at_local"].minute), (9, 30))
        self.assertEqual((rth0["ended_at_local"].hour, rth0["ended_at_local"].minute), (10, 0))
        self.assertEqual((rth0["started_at_utc"].hour, rth0["started_at_utc"].minute), (14, 30))
        self.assertEqual((rth0["ended_at_utc"].hour, rth0["ended_at_utc"].minute), (15, 0))
        self.assertAlmostEqual(rth0["open"], 100.0)
        self.assertAlmostEqual(rth0["high"], 105.0)
        self.assertAlmostEqual(rth0["low"], 99.0)
        self.assertAlmostEqual(rth0["close"], 104.0)
        self.assertAlmostEqual(rth0["volume"], 300.0)
        expected_dv = 100.0 * 101.0 + 200.0 * 103.0
        self.assertAlmostEqual(rth0["dollar_volume"], expected_dv)
        self.assertAlmostEqual(rth0["vwap"], expected_dv / 300.0)
        self.assertEqual(rth0["trade_count"], 30)
        self.assertEqual(rth0["bar_count"], 2)

        # Check POST 0-volume vwap is NaN/null
        post = h_df[h_df["session"] == MarketSession.POST.value].iloc[0]
        self.assertTrue(pd.isna(post["vwap"]))

        # Verify daily rows (4 normalized sessions: overnight, pre, rth, post)
        d_df = daily.to_pandas()
        self.assertEqual(len(d_df), 4)
        self.assertEqual(
            set(d_df["session"]),
            {"overnight", "pre", "rth", "post"},
        )
        d_rth = d_df[d_df["session"] == "rth"].iloc[0]
        self.assertEqual((d_rth["started_at_local"].hour, d_rth["started_at_local"].minute), (9, 30))
        self.assertEqual((d_rth["ended_at_local"].hour, d_rth["ended_at_local"].minute), (16, 0))
        self.assertEqual((d_rth["started_at_utc"].hour, d_rth["started_at_utc"].minute), (14, 30))
        self.assertEqual((d_rth["ended_at_utc"].hour, d_rth["ended_at_utc"].minute), (21, 0))
        self.assertAlmostEqual(d_rth["open"], 100.0)
        self.assertAlmostEqual(d_rth["close"], 106.0)
        self.assertAlmostEqual(d_rth["volume"], 350.0)
        self.assertEqual(d_rth["bar_count"], 3)

        # 100% volume conservation across raw, hourly, and daily
        self.assertAlmostEqual(df["volume"].sum(), h_df["volume"].sum())
        self.assertAlmostEqual(df["volume"].sum(), d_df["volume"].sum())

    def test_early_close_and_dst_fallback_distinct_overnight_hours(self) -> None:
        # Early close day: 2024-07-03 closes at 13:00 ET
        early_day = _make_cal_day(
            datetime.date(2024, 7, 3), close_t=datetime.time(13, 0)
        )
        segs_jul = build_calendar_month_segments(2024, 7, [early_day])
        assert segs_jul is not None
        df_jul = pd.DataFrame(
            [
                {
                    "timestamp": _et_to_utc(datetime.date(2024, 7, 3), 12, 45),
                    "open": 10.0,
                    "high": 11.0,
                    "low": 9.5,
                    "close": 10.5,
                    "volume": 100.0,
                },
                {
                    "timestamp": _et_to_utc(datetime.date(2024, 7, 3), 13, 15),
                    "open": 10.5,
                    "high": 10.8,
                    "low": 10.4,
                    "close": 10.7,
                    "volume": 50.0,
                },
            ]
        )
        agg_jul = aggregate_symbol_bars(df_jul, symbol="SPY", segments=segs_jul)
        d_jul = agg_jul["1Day"]
        d_jul_df = d_jul.to_pandas()
        rth_row = d_jul_df[d_jul_df["session"] == "rth"].iloc[0]
        post_row = d_jul_df[d_jul_df["session"] == "post"].iloc[0]
        self.assertEqual(rth_row["ended_at_local"].hour, 13)
        self.assertEqual(rth_row["ended_at_utc"].hour, 17)  # EDT = UTC-4
        self.assertEqual(post_row["started_at_local"].hour, 13)
        self.assertEqual(post_row["ended_at_local"].hour, 20)
        self.assertEqual(post_row["ended_at_utc"], pd.Timestamp(2024, 7, 4, 0, 0))

        # DST Fall-Back on 2024-11-03: 01:30 EDT (fold=0) vs 01:30 EST (fold=1)
        fri_nov1 = _make_cal_day(datetime.date(2024, 11, 1))
        mon_nov4 = _make_cal_day(datetime.date(2024, 11, 4))
        segs_nov = build_calendar_month_segments(2024, 11, [fri_nov1, mon_nov4])
        assert segs_nov is not None

        ts_edt = _et_to_utc(datetime.date(2024, 11, 3), 1, 30, fold=0)  # 05:30 UTC
        ts_est = _et_to_utc(datetime.date(2024, 11, 3), 1, 30, fold=1)  # 06:30 UTC
        self.assertEqual((ts_est - ts_edt).total_seconds(), 3600)

        df_nov = pd.DataFrame(
            [
                {
                    "timestamp": ts_edt,
                    "open": 50.0,
                    "high": 51.0,
                    "low": 49.0,
                    "close": 50.5,
                    "volume": 10.0,
                },
                {
                    "timestamp": ts_est,
                    "open": 50.5,
                    "high": 52.0,
                    "low": 50.0,
                    "close": 51.5,
                    "volume": 20.0,
                },
            ]
        )
        agg_nov = aggregate_symbol_bars(df_nov, symbol="SPY", segments=segs_nov)
        h_nov, d_nov = agg_nov["1Hour"], agg_nov["1Day"]
        h_nov_df = h_nov.to_pandas()
        # The two 01:00-02:00 hours across fall-back MUST remain two distinct 1-hour bars!
        self.assertEqual(len(h_nov_df), 2)
        self.assertEqual(list(h_nov_df["volume"]), [10.0, 20.0])
        self.assertEqual(
            list(h_nov_df["started_at_local"]),
            [pd.Timestamp(2024, 11, 3, 1, 0), pd.Timestamp(2024, 11, 3, 1, 0)],
        )
        self.assertEqual(
            list(h_nov_df["started_at_utc"]),
            [pd.Timestamp(2024, 11, 3, 5, 0), pd.Timestamp(2024, 11, 3, 6, 0)],
        )
        # Both roll into Monday 2024-11-04 overnight in 1Day.
        d_nov_df = d_nov.to_pandas()
        self.assertEqual(len(d_nov_df), 1)
        self.assertEqual(d_nov_df.iloc[0]["date"], datetime.date(2024, 11, 4))
        self.assertEqual(d_nov_df.iloc[0]["session"], "overnight")
        self.assertAlmostEqual(d_nov_df.iloc[0]["volume"], 30.0)

    def test_subminute_1sec_and_intraday_multi_timeframe_single_pass(self) -> None:
        day = _make_cal_day(datetime.date(2024, 1, 16))
        segments = build_calendar_month_segments(2024, 1, [day])
        assert segments is not None

        # Synthetic 1Sec UTC bars spanning 09:29:56..09:30:24 ET (crosses PRE -> RTH boundary!)
        base_pre = _et_to_utc(datetime.date(2024, 1, 16), 9, 29)
        sec_rows: list[dict[str, Any]] = []
        for sec_offset, price, vol in (
            (56, 99.0, 10.0),
            (58, 99.5, 20.0),
            (60, 100.0, 30.0),  # 09:30:00 ET (RTH)
            (64, 101.0, 40.0),  # 09:30:04 ET (same 5Sec bucket)
            (67, 102.0, 50.0),  # 09:30:07 ET (next 5Sec bucket, same 10Sec/15Sec/30Sec)
            (72, 103.0, 60.0),  # 09:30:12 ET
            (78, 104.0, 70.0),  # 09:30:18 ET
        ):
            sec_rows.append(
                {
                    "timestamp": base_pre + datetime.timedelta(seconds=sec_offset),
                    "open": price,
                    "high": price + 0.5,
                    "low": price - 0.5,
                    "close": price + 0.25,
                    "volume": vol,
                    "trade_count": 2.0,
                    "vwap": price + 0.1,
                }
            )
        sec_df = pd.DataFrame(sec_rows)
        sub_out = aggregate_symbol_bars(
            sec_df,
            symbol="NVDA",
            segments=segments,
            target_timeframes=("5Sec", "10Sec", "15Sec", "30Sec"),
        )
        self.assertEqual(set(sub_out.keys()), {"5Sec", "10Sec", "15Sec", "30Sec"})
        for tf, tbl in sub_out.items():
            self.assertEqual(tbl.schema, BAR_SUMMARY_ARROW_SCHEMA)
            pdf = tbl.to_pandas()
            self.assertAlmostEqual(pdf["volume"].sum(), sec_df["volume"].sum(), msg=tf)

        # 5Sec: 1 PRE bar (09:29:55..09:30:00) + 4 RTH bars (00..05, 05..10, 10..15, 15..20)
        df_5s = sub_out["5Sec"].to_pandas()
        self.assertEqual(len(df_5s), 5)
        pre_5s = df_5s[df_5s["session"] == "pre"].iloc[0]
        self.assertEqual(pre_5s["started_at_local"], pd.Timestamp(2024, 1, 16, 9, 29, 55))
        self.assertEqual(pre_5s["ended_at_local"], pd.Timestamp(2024, 1, 16, 9, 30, 0))
        self.assertAlmostEqual(pre_5s["volume"], 30.0)
        self.assertEqual(pre_5s["bar_count"], 2)

        # 30Sec: 1 PRE bar (09:29:30..09:30:00) + 1 RTH bar (09:30:00..09:30:30)
        df_30s = sub_out["30Sec"].to_pandas()
        self.assertEqual(len(df_30s), 2)
        self.assertEqual(list(df_30s["session"]), ["pre", "rth"])

        # Synthetic 1Min UTC bars -> 5Min, 10Min, 15Min, 30Min, 1Hour, 1Day in one pass
        min_rows: list[dict[str, Any]] = []
        for minute_offset in (0, 3, 6, 12, 18, 35):
            ts = _et_to_utc(datetime.date(2024, 1, 16), 9, 30) + datetime.timedelta(
                minutes=minute_offset
            )
            min_rows.append(
                {
                    "timestamp": ts,
                    "open": 100.0 + minute_offset,
                    "high": 101.0 + minute_offset,
                    "low": 99.0 + minute_offset,
                    "close": 100.5 + minute_offset,
                    "volume": 10.0,
                    "trade_count": 1.0,
                    "vwap": 100.2 + minute_offset,
                }
            )
        min_df = pd.DataFrame(min_rows)
        intraday_tfs = ("5Min", "10Min", "15Min", "30Min", "1Hour", "1Day")
        intraday_out = aggregate_symbol_bars(
            min_df,
            symbol="NVDA",
            segments=segments,
            target_timeframes=intraday_tfs,
        )
        self.assertEqual(intraday_out["5Min"].num_rows, 5)
        self.assertEqual(intraday_out["10Min"].num_rows, 3)
        self.assertEqual(intraday_out["15Min"].num_rows, 3)
        self.assertEqual(intraday_out["30Min"].num_rows, 2)
        self.assertEqual(intraday_out["1Hour"].num_rows, 2)
        self.assertEqual(intraday_out["1Day"].num_rows, 1)
        for tf in intraday_tfs:
            self.assertAlmostEqual(
                intraday_out[tf].to_pandas()["volume"].sum(), 60.0, msg=tf
            )

    def test_tokyo_timezone_aggregation_and_bundle_fail_fast(self) -> None:
        # Asia/Tokyo (UTC+9, no DST): trading day 2024-01-16 09:00-15:00 JST = 00:00-06:00 UTC
        tokyo_day = MarketCalendarFields(
            timezone="Asia/Tokyo",
            date=datetime.date(2024, 1, 16),
            open=datetime.datetime(2024, 1, 16, 9, 0),
            close=datetime.datetime(2024, 1, 16, 15, 0),
            open_utc=datetime.datetime(2024, 1, 16, 0, 0),
            close_utc=datetime.datetime(2024, 1, 16, 6, 0),
            session_open=datetime.datetime(2024, 1, 16, 9, 0),
            session_close=datetime.datetime(2024, 1, 16, 15, 0),
            session_open_utc=datetime.datetime(2024, 1, 16, 0, 0),
            session_close_utc=datetime.datetime(2024, 1, 16, 6, 0),
        )
        s_loc, e_loc, s_utc, e_utc = local_month_bounds(2024, 1, "tokyo")
        self.assertEqual(s_loc, datetime.datetime(2024, 1, 1, 0, 0))
        self.assertEqual(e_loc, datetime.datetime(2024, 2, 1, 0, 0))
        self.assertEqual(s_utc, datetime.datetime(2023, 12, 31, 15, 0))
        self.assertEqual(e_utc, datetime.datetime(2024, 1, 31, 15, 0))

        segs = build_calendar_month_segments(
            2024, 1, [tokyo_day], market_timezone="Asia/Tokyo"
        )
        assert segs is not None
        df = pd.DataFrame(
            [
                {
                    "timestamp": datetime.datetime(2024, 1, 16, 0, 2),  # 09:02 JST
                    "open": 3000.0,
                    "high": 3010.0,
                    "low": 2995.0,
                    "close": 3005.0,
                    "volume": 100.0,
                },
                {
                    "timestamp": datetime.datetime(2024, 1, 16, 0, 4),  # 09:04 JST
                    "open": 3005.0,
                    "high": 3020.0,
                    "low": 3000.0,
                    "close": 3015.0,
                    "volume": 200.0,
                },
            ]
        )
        out = aggregate_symbol_bars(
            df,
            symbol="7203",
            segments=segs,
            target_timeframes=("5Min", "1Day"),
            market_timezone="Asia/Tokyo",
        )
        df_5m = out["5Min"].to_pandas()
        self.assertEqual(len(df_5m), 1)
        self.assertEqual(df_5m.iloc[0]["started_at_local"], pd.Timestamp(2024, 1, 16, 9, 0))
        self.assertEqual(df_5m.iloc[0]["ended_at_local"], pd.Timestamp(2024, 1, 16, 9, 5))
        self.assertEqual(df_5m.iloc[0]["started_at_utc"], pd.Timestamp(2024, 1, 16, 0, 0))
        self.assertEqual(df_5m.iloc[0]["ended_at_utc"], pd.Timestamp(2024, 1, 16, 0, 5))

        # Fail-fast validation on MarketBarSummaryBundle
        with self.assertRaises(ValueError):
            MarketBarSummaryBundle(source_timeframe="1Tick", target_timeframes=("5Sec",))
        with self.assertRaises(ValueError):
            MarketBarSummaryBundle(source_timeframe="1Sec", target_timeframes=("5Min",))
        with self.assertRaises(ValueError):
            MarketBarSummaryBundle(
                source_timeframe="1Min",
                target_timeframes=("1Day",),
                market_timezone="Mars/Olympus",
            )

    def test_weekly_cross_month_zero_lookahead_and_holiday_and_year_boundary(self) -> None:
        # Cross-month week: Mon Jan 29 .. Fri Feb 2, 2024 + earlier Jan week (Jan 22..26)
        cal_days = [
            _make_cal_day(datetime.date(2024, 1, 22)),
            _make_cal_day(datetime.date(2024, 1, 26)),
            _make_cal_day(datetime.date(2024, 1, 29)),
            _make_cal_day(datetime.date(2024, 1, 30)),
            _make_cal_day(datetime.date(2024, 1, 31)),
            _make_cal_day(datetime.date(2024, 2, 1)),
            _make_cal_day(datetime.date(2024, 2, 2)),
            _make_cal_day(datetime.date(2024, 2, 5)),
            _make_cal_day(datetime.date(2024, 2, 9)),
        ]
        jan_weeks = build_calendar_month_weeks(2024, 1, cal_days)
        self.assertEqual(len(jan_weeks), 1)
        self.assertEqual(jan_weeks[0].week_end_date, datetime.date(2024, 1, 26))

        feb_weeks = build_calendar_month_weeks(2024, 2, cal_days)
        self.assertEqual(len(feb_weeks), 2)
        self.assertEqual(feb_weeks[0].week_start_date, datetime.date(2024, 1, 29))
        self.assertEqual(feb_weeks[0].week_end_date, datetime.date(2024, 2, 2))
        self.assertEqual(feb_weeks[1].week_end_date, datetime.date(2024, 2, 9))

        # Holiday-shortened week (Good Friday 2024-03-29 closed -> Thu 2024-03-28 ends week)
        mar_days = [
            _make_cal_day(datetime.date(2024, 3, 25)),
            _make_cal_day(datetime.date(2024, 3, 26)),
            _make_cal_day(datetime.date(2024, 3, 27)),
            _make_cal_day(datetime.date(2024, 3, 28)),
            _make_cal_day(datetime.date(2024, 4, 1)),
        ]
        mar_weeks = build_calendar_month_weeks(2024, 3, mar_days)
        self.assertEqual(len(mar_weeks), 1)
        self.assertEqual(mar_weeks[0].week_end_date, datetime.date(2024, 3, 28))

        # Year-boundary week (Mon Dec 30, 2024 .. Fri Jan 3, 2025 -> owned by 2025-01)
        yb_days = [
            _make_cal_day(datetime.date(2024, 12, 30)),
            _make_cal_day(datetime.date(2024, 12, 31)),
            _make_cal_day(datetime.date(2025, 1, 2)),
            _make_cal_day(datetime.date(2025, 1, 3)),
        ]
        self.assertEqual(build_calendar_month_weeks(2024, 12, yb_days), ())
        jan25_weeks = build_calendar_month_weeks(2025, 1, yb_days)
        self.assertEqual(len(jan25_weeks), 1)
        self.assertEqual(jan25_weeks[0].week_start_date, datetime.date(2024, 12, 30))
        self.assertEqual(jan25_weeks[0].week_end_date, datetime.date(2025, 1, 3))

        # Single-pass mixed run (5Min, 1Hour, 1Day, 1Week, 1Month) via MarketBarSummaryBundle
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = Path(tmp) / "raw"
            jan_path = raw_dir / "AAPL_2024-01.parquet"
            feb_path = raw_dir / "AAPL_2024-02.parquet"
            _write_raw_1min_parquet(
                jan_path,
                [
                    {
                        "timestamp": _et_to_utc(datetime.date(2024, 1, 29), 10, 0),
                        "open": 100.0,
                        "high": 105.0,
                        "low": 99.0,
                        "close": 104.0,
                        "volume": 100.0,
                        "trade_count": 10.0,
                        "vwap": 102.0,
                    },
                    {
                        "timestamp": _et_to_utc(datetime.date(2024, 1, 31), 15, 0),
                        "open": 104.0,
                        "high": 108.0,
                        "low": 103.0,
                        "close": 107.0,
                        "volume": 150.0,
                        "trade_count": 15.0,
                        "vwap": 106.0,
                    },
                ],
            )
            _write_raw_1min_parquet(
                feb_path,
                [
                    {
                        "timestamp": _et_to_utc(datetime.date(2024, 2, 2), 14, 0),
                        "open": 107.0,
                        "high": 112.0,
                        "low": 106.0,
                        "close": 110.0,
                        "volume": 200.0,
                        "trade_count": 20.0,
                        "vwap": 109.0,
                    },
                    {
                        "timestamp": _et_to_utc(datetime.date(2024, 2, 9), 11, 0),
                        "open": 110.0,
                        "high": 115.0,
                        "low": 109.0,
                        "close": 114.0,
                        "volume": 300.0,
                        "trade_count": 30.0,
                        "vwap": 112.0,
                    },
                ],
            )
            jan_rec = BarIndexRecord(
                symbol="AAPL",
                timeframe="1Min",
                year=2024,
                month=1,
                started_at=datetime.datetime(2024, 1, 1),
                ended_at=datetime.datetime(2024, 2, 1),
                file_path=str(jan_path),
                is_audited=True,
            )
            feb_rec = BarIndexRecord(
                symbol="AAPL",
                timeframe="1Min",
                year=2024,
                month=2,
                started_at=datetime.datetime(2024, 2, 1),
                ended_at=datetime.datetime(2024, 3, 1),
                file_path=str(feb_path),
                is_audited=True,
            )
            bundle = MarketBarSummaryBundle(
                source_timeframe="1Min",
                target_timeframes=("5Min", "1Hour", "1Day", "1Week", "1Month"),
                market_timezone="America/New_York",
            )

            # Jan 2024: 1Week emits ZERO rows for Jan 29-31 (cross-month week belongs to Feb)
            jan_ctx = MonthSummaryContext(
                year=2024,
                month=1,
                source_timeframe="1Min",
                primary_records=(jan_rec,),
                prev_records=(),
                next_records=(feb_rec,),
                calendar_days=tuple(cal_days),
                market_timezone="America/New_York",
                max_workers=1,
            )
            jan_out = bundle.run_month_batch(
                jan_ctx, ("5Min", "1Hour", "1Day", "1Week", "1Month")
            )
            self.assertEqual(jan_out["1Week"].row_count, 0)
            self.assertEqual(jan_out["1Day"].row_count, 2)
            self.assertEqual(jan_out["1Month"].row_count, 1)

            # Feb 2024: 1Week peeks into Jan and emits complete week (Jan 29..Feb 2) + (Feb 5..9),
            # while 1Day / 1Hour / 1Month stay strictly scoped to Feb trading days!
            feb_ctx = MonthSummaryContext(
                year=2024,
                month=2,
                source_timeframe="1Min",
                primary_records=(feb_rec,),
                prev_records=(jan_rec,),
                next_records=(),
                calendar_days=tuple(cal_days),
                market_timezone="America/New_York",
                max_workers=1,
            )
            feb_out = bundle.run_month_batch(
                feb_ctx, ("5Min", "1Hour", "1Day", "1Week", "1Month")
            )
            w_df = feb_out["1Week"].table.to_pandas()
            self.assertEqual(len(w_df), 2)
            w0 = w_df.iloc[0]
            self.assertEqual(w0["date"], datetime.date(2024, 2, 2))
            self.assertEqual(w0["session"], "rth")
            self.assertEqual(w0["started_at_local"], pd.Timestamp(2024, 1, 29, 9, 30))
            self.assertEqual(w0["ended_at_local"], pd.Timestamp(2024, 2, 2, 16, 0))
            self.assertAlmostEqual(w0["open"], 100.0)
            self.assertAlmostEqual(w0["high"], 112.0)
            self.assertAlmostEqual(w0["low"], 99.0)
            self.assertAlmostEqual(w0["close"], 110.0)
            self.assertAlmostEqual(w0["volume"], 450.0)
            self.assertEqual(w0["bar_count"], 3)
            expected_w0_dv = 100.0 * 102.0 + 150.0 * 106.0 + 200.0 * 109.0
            self.assertAlmostEqual(w0["dollar_volume"], expected_w0_dv)
            self.assertAlmostEqual(w0["vwap"], expected_w0_dv / 450.0)

            # 1Day and 1Month in Feb strictly exclude Jan 29-31 bars
            d_feb = feb_out["1Day"].table.to_pandas()
            m_feb = feb_out["1Month"].table.to_pandas()
            self.assertEqual(len(d_feb), 2)
            self.assertEqual(len(m_feb), 1)
            self.assertEqual(m_feb.iloc[0]["date"], datetime.date(2024, 2, 9))
            self.assertAlmostEqual(m_feb.iloc[0]["volume"], d_feb["volume"].sum())
            self.assertAlmostEqual(
                m_feb.iloc[0]["dollar_volume"], d_feb["dollar_volume"].sum()
            )
            self.assertEqual(m_feb.iloc[0]["bar_count"], int(d_feb["bar_count"].sum()))

    def test_tokyo_weekly_and_monthly_aggregation(self) -> None:
        # Asia/Tokyo (UTC+9): Mon 2024-02-05 .. Tue 2024-02-06
        tokyo_days = [
            MarketCalendarFields(
                timezone="Asia/Tokyo",
                date=datetime.date(2024, 2, 5),
                open=datetime.datetime(2024, 2, 5, 9, 0),
                close=datetime.datetime(2024, 2, 5, 15, 0),
                open_utc=datetime.datetime(2024, 2, 5, 0, 0),
                close_utc=datetime.datetime(2024, 2, 5, 6, 0),
                session_open=datetime.datetime(2024, 2, 5, 9, 0),
                session_close=datetime.datetime(2024, 2, 5, 15, 0),
                session_open_utc=datetime.datetime(2024, 2, 5, 0, 0),
                session_close_utc=datetime.datetime(2024, 2, 5, 6, 0),
            ),
            MarketCalendarFields(
                timezone="Asia/Tokyo",
                date=datetime.date(2024, 2, 6),
                open=datetime.datetime(2024, 2, 6, 9, 0),
                close=datetime.datetime(2024, 2, 6, 15, 0),
                open_utc=datetime.datetime(2024, 2, 6, 0, 0),
                close_utc=datetime.datetime(2024, 2, 6, 6, 0),
                session_open=datetime.datetime(2024, 2, 6, 9, 0),
                session_close=datetime.datetime(2024, 2, 6, 15, 0),
                session_open_utc=datetime.datetime(2024, 2, 6, 0, 0),
                session_close_utc=datetime.datetime(2024, 2, 6, 6, 0),
            ),
        ]
        m_segs = build_calendar_month_segments(
            2024, 2, tokyo_days, market_timezone="Asia/Tokyo"
        )
        w_segs, weeks = build_calendar_week_segments(
            2024, 2, tokyo_days, market_timezone="Asia/Tokyo"
        )
        assert m_segs is not None and w_segs is not None

        df = pd.DataFrame(
            [
                {
                    "timestamp": datetime.datetime(2024, 2, 5, 1, 0),  # 10:00 JST
                    "open": 2000.0,
                    "high": 2050.0,
                    "low": 1990.0,
                    "close": 2040.0,
                    "volume": 50.0,
                },
                {
                    "timestamp": datetime.datetime(2024, 2, 6, 2, 0),  # 11:00 JST
                    "open": 2040.0,
                    "high": 2100.0,
                    "low": 2030.0,
                    "close": 2090.0,
                    "volume": 75.0,
                },
            ]
        )
        out = aggregate_symbol_bars(
            df,
            symbol="7203",
            segments=m_segs,
            target_timeframes=("1Day", "1Week", "1Month"),
            market_timezone="Asia/Tokyo",
            week_segments=w_segs,
            weeks=weeks,
        )
        w_df = out["1Week"].to_pandas()
        m_df = out["1Month"].to_pandas()
        self.assertEqual(len(w_df), 1)
        self.assertEqual(len(m_df), 1)
        self.assertEqual(w_df.iloc[0]["date"], datetime.date(2024, 2, 6))
        self.assertEqual(w_df.iloc[0]["started_at_local"], pd.Timestamp(2024, 2, 5, 9, 0))
        self.assertEqual(w_df.iloc[0]["ended_at_local"], pd.Timestamp(2024, 2, 6, 15, 0))
        self.assertAlmostEqual(w_df.iloc[0]["volume"], 125.0)
        self.assertAlmostEqual(m_df.iloc[0]["volume"], 125.0)


class TestMarketDataSummaryRunner(unittest.TestCase):
    def test_utc_month_boundary_spillover_and_incremental_skip_and_staleness(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw_dir = root / "raw"
            raw_dir.mkdir()
            summary_dir = root / "summary"

            # Jan 2024 ends Wed Jan 31 (post ends 20:00 EST = Feb 1 01:00 UTC!)
            # Feb 2024 starts Thu Feb 1 (overnight starts Jan 31 20:00 EST = Feb 1 01:00 UTC)
            jan31 = _make_cal_day(datetime.date(2024, 1, 31))
            feb01 = _make_cal_day(datetime.date(2024, 2, 1))
            cal_repo = _FakeCalendarRepo([jan31, feb01])

            jan_file = raw_dir / "AAPL_2024-01.parquet"
            feb_file = raw_dir / "AAPL_2024-02.parquet"

            # Jan raw UTC file has RTH bar on Jan 31
            pd.DataFrame(
                [
                    {
                        "symbol": "AAPL",
                        "timestamp": _et_to_utc(datetime.date(2024, 1, 31), 10, 0),
                        "open": 180.0,
                        "high": 182.0,
                        "low": 179.0,
                        "close": 181.0,
                        "volume": 1000.0,
                        "trade_count": 50.0,
                        "vwap": 180.5,
                    }
                ]
            ).to_parquet(jan_file, index=False)

            # Feb raw UTC file contains:
            # 1) Jan 31 19:30 EST (= Feb 1 00:30 UTC) -> belongs to JAN post-market!
            # 2) Feb 1 02:30 EST (= Feb 1 07:30 UTC) -> belongs to FEB overnight!
            # 3) Feb 1 09:35 EST (= Feb 1 14:35 UTC) -> belongs to FEB rth!
            pd.DataFrame(
                [
                    {
                        "symbol": "AAPL",
                        "timestamp": _et_to_utc(datetime.date(2024, 1, 31), 19, 30),
                        "open": 181.0,
                        "high": 181.5,
                        "low": 180.8,
                        "close": 181.2,
                        "volume": 200.0,
                        "trade_count": 10.0,
                        "vwap": 181.1,
                    },
                    {
                        "symbol": "AAPL",
                        "timestamp": _et_to_utc(datetime.date(2024, 2, 1), 2, 30),
                        "open": 181.3,
                        "high": 181.6,
                        "low": 181.1,
                        "close": 181.5,
                        "volume": 50.0,
                        "trade_count": 3.0,
                        "vwap": 181.4,
                    },
                    {
                        "symbol": "AAPL",
                        "timestamp": _et_to_utc(datetime.date(2024, 2, 1), 9, 35),
                        "open": 182.0,
                        "high": 183.0,
                        "low": 181.5,
                        "close": 182.5,
                        "volume": 500.0,
                        "trade_count": 25.0,
                        "vwap": 182.2,
                    },
                ]
            ).to_parquet(feb_file, index=False)

            t_audit_1 = datetime.datetime(2024, 2, 5, 12, 0)
            bar_records = [
                BarIndexRecord(
                    symbol="AAPL",
                    timeframe="1Min",
                    year=2024,
                    month=1,
                    started_at=datetime.datetime(2024, 1, 1),
                    ended_at=datetime.datetime(2024, 2, 1),
                    file_path=str(jan_file),
                    is_checked=True,
                    is_audited=True,
                    audited_at=t_audit_1,
                ),
                BarIndexRecord(
                    symbol="AAPL",
                    timeframe="1Min",
                    year=2024,
                    month=2,
                    started_at=datetime.datetime(2024, 2, 1),
                    ended_at=datetime.datetime(2024, 3, 1),
                    file_path=str(feb_file),
                    is_checked=True,
                    is_audited=True,
                    audited_at=t_audit_1,
                ),
            ]
            bar_repo = _FakeBarIndexRepo(bar_records)
            idx_repo = _InMemorySummaryIndexRepo()
            bundle = _CountingBundle()

            runner = MarketDataSummaryRunner(
                summary_dir=summary_dir,
                bar_index_repo=bar_repo,
                calendar_repo=cal_repo,
                summary_index_repo=idx_repo,
                bundles=[bundle],
            )

            # 1) First run builds both 1Hour & 1Day in ONE batch call per month!
            report1 = runner.run(max_workers=2)
            self.assertEqual(report1.months_built, 4)  # 2 months x 2 jobs
            self.assertEqual(report1.months_failed, 0)
            self.assertEqual(len(bundle.batch_calls), 2)  # single pass per month!

            # Verify Jan 2024 captured the 19:30 EST bar from Feb's UTC file!
            jan_day_path = summary_dir / "new_york" / JOB_BAR_1DAY_ET / "2024-01.parquet"
            feb_day_path = summary_dir / "new_york" / JOB_BAR_1DAY_ET / "2024-02.parquet"
            jan_df = pq.read_table(jan_day_path).to_pandas()
            feb_df = pq.read_table(feb_day_path).to_pandas()
            self.assertEqual(set(jan_df["session"]), {"rth", "post"})
            self.assertAlmostEqual(
                jan_df[jan_df["session"] == "post"].iloc[0]["volume"], 200.0
            )
            self.assertEqual(set(feb_df["session"]), {"overnight", "rth"})
            self.assertAlmostEqual(
                feb_df[feb_df["session"] == "overnight"].iloc[0]["volume"], 50.0
            )

            # Verify exact ET calendar month bounds & symbol mappings in summary_index!
            jan_idx = idx_repo.rows[(JOB_BAR_1DAY_ET, 2024, 1)]
            self.assertEqual(jan_idx.source_file_count, 2)
            self.assertEqual(
                idx_repo.symbols[(JOB_BAR_1DAY_ET, 2024, 1)],
                {"AAPL": 2},
            )
            self.assertEqual(
                jan_idx.started_at_local,
                datetime.datetime(2024, 1, 1, 0, 0),
            )
            self.assertEqual(
                jan_idx.ended_at_local,
                datetime.datetime(2024, 2, 1, 0, 0),
            )
            self.assertEqual(
                jan_idx.started_at_utc,
                datetime.datetime(2024, 1, 1, 5, 0),
            )
            self.assertEqual(
                jan_idx.ended_at_utc,
                datetime.datetime(2024, 2, 1, 5, 0),
            )
            self.assertEqual(jan_idx.row_count, 2)
            self.assertEqual(jan_idx.symbol_count, 1)

            # 2) Re-run without changes -> 100% skipped_up_to_date, zero bundle calls!
            report2 = runner.run(max_workers=2)
            self.assertEqual(report2.months_skipped_up_to_date, 4)
            self.assertEqual(report2.months_built, 0)
            self.assertEqual(len(bundle.batch_calls), 2)

            # 3) If output file is deleted, only that job rebuilds!
            jan_day_path.unlink()
            report3 = runner.run(start_ym=(2024, 1), end_ym=(2024, 1), max_workers=1)
            self.assertEqual(report3.months_built, 1)
            self.assertEqual(report3.months_skipped_up_to_date, 1)
            self.assertTrue(jan_day_path.is_file())

            # 4) If Feb file gets re-audited later, BOTH Jan (boundary spillover!) & Feb rebuild!
            bar_records[1] = bar_records[1].model_copy(
                update={"audited_at": datetime.datetime(2024, 2, 10, 8, 0)}
            )
            bar_repo_updated = _FakeBarIndexRepo(bar_records)
            runner2 = MarketDataSummaryRunner(
                summary_dir=summary_dir,
                bar_index_repo=bar_repo_updated,
                calendar_repo=cal_repo,
                summary_index_repo=idx_repo,
                bundles=[bundle],
            )
            report4 = runner2.run(max_workers=1)
            self.assertEqual(report4.months_built, 4)

    def test_dst_month_bounds_and_symbol_count_subset_protection(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw_dir = root / "raw"
            raw_dir.mkdir()
            summary_dir = root / "summary"

            mar01 = _make_cal_day(datetime.date(2024, 3, 1))
            cal_repo = _FakeCalendarRepo([mar01])

            aapl_file = raw_dir / "AAPL_2024-03.parquet"
            msft_file = raw_dir / "MSFT_2024-03.parquet"
            for sym, fpath, px in (
                ("AAPL", aapl_file, 180.0),
                ("MSFT", msft_file, 410.0),
            ):
                pd.DataFrame(
                    [
                        {
                            "symbol": sym,
                            "timestamp": _et_to_utc(datetime.date(2024, 3, 1), 10, 0),
                            "open": px,
                            "high": px + 1.0,
                            "low": px - 1.0,
                            "close": px + 0.5,
                            "volume": 100.0,
                            "trade_count": 5.0,
                            "vwap": px + 0.2,
                        }
                    ]
                ).to_parquet(fpath, index=False)

            t_audit_1 = datetime.datetime(2024, 4, 1, 10, 0)
            # Start with AAPL audited and MSFT unaudited
            records = [
                BarIndexRecord(
                    symbol="AAPL",
                    timeframe="1Min",
                    year=2024,
                    month=3,
                    started_at=datetime.datetime(2024, 3, 1),
                    ended_at=datetime.datetime(2024, 4, 1),
                    file_path=str(aapl_file),
                    is_checked=True,
                    is_audited=True,
                    audited_at=t_audit_1,
                ),
                BarIndexRecord(
                    symbol="MSFT",
                    timeframe="1Min",
                    year=2024,
                    month=3,
                    started_at=datetime.datetime(2024, 3, 1),
                    ended_at=datetime.datetime(2024, 4, 1),
                    file_path=str(msft_file),
                    is_checked=True,
                    is_audited=False,
                    audited_at=None,
                ),
            ]
            idx_repo = _InMemorySummaryIndexRepo()
            runner = MarketDataSummaryRunner(
                summary_dir=summary_dir,
                bar_index_repo=_FakeBarIndexRepo(records),
                calendar_repo=cal_repo,
                summary_index_repo=idx_repo,
            )

            # 1) Build 2024-03 (DST spring-forward month: EST -5 -> EDT -4) with 1 symbol
            r1 = runner.run(job_names=[JOB_BAR_1HOUR_ET, JOB_BAR_1DAY_ET], max_workers=1)
            self.assertEqual(r1.months_built, 2)
            for tf in (JOB_BAR_1HOUR_ET, JOB_BAR_1DAY_ET):
                rec = idx_repo.rows[(tf, 2024, 3)]
                self.assertEqual(rec.started_at_local, datetime.datetime(2024, 3, 1, 0, 0))
                self.assertEqual(rec.ended_at_local, datetime.datetime(2024, 4, 1, 0, 0))
                self.assertEqual(rec.started_at_utc, datetime.datetime(2024, 3, 1, 5, 0))
                self.assertEqual(rec.ended_at_utc, datetime.datetime(2024, 4, 1, 4, 0))
                self.assertEqual(rec.symbol_count, 1)
                self.assertEqual(idx_repo.symbols[(tf, 2024, 3)], {"AAPL": 1})

            # 2) Repeat unfiltered run -> skipped_up_to_date
            r2 = runner.run(job_names=[JOB_BAR_1DAY_ET], max_workers=1)
            self.assertEqual(r2.months_skipped_up_to_date, 1)

            # 3) MSFT finishes auditing -> full run rebuilds to symbol_count=2
            records[1] = records[1].model_copy(
                update={"is_audited": True, "audited_at": datetime.datetime(2024, 4, 2, 8, 0)}
            )
            runner_full = MarketDataSummaryRunner(
                summary_dir=summary_dir,
                bar_index_repo=_FakeBarIndexRepo(records),
                calendar_repo=cal_repo,
                summary_index_repo=idx_repo,
            )
            r3 = runner_full.run(job_names=[JOB_BAR_1DAY_ET], max_workers=1)
            self.assertEqual(r3.months_built, 1)
            rec_two = idx_repo.rows[(JOB_BAR_1DAY_ET, 2024, 3)]
            self.assertEqual(rec_two.symbol_count, 2)
            self.assertEqual(rec_two.source_file_count, 2)
            self.assertEqual(
                idx_repo.symbols[(JOB_BAR_1DAY_ET, 2024, 3)],
                {"AAPL": 1, "MSFT": 1},
            )

            # 4) Smaller subset (--symbols AAPL, 1 < 2) without --force MUST be skipped_protected!
            r4 = runner_full.run(
                job_names=[JOB_BAR_1DAY_ET], symbols=["AAPL"], max_workers=1
            )
            self.assertEqual(r4.months_skipped_protected, 1)
            self.assertEqual(r4.months_built, 0)
            self.assertEqual(idx_repo.rows[(JOB_BAR_1DAY_ET, 2024, 3)].symbol_count, 2)
            self.assertEqual(
                idx_repo.symbols[(JOB_BAR_1DAY_ET, 2024, 3)],
                {"AAPL": 1, "MSFT": 1},
            )

            # 5) Smaller subset WITH --force overrides protection and updates symbol_count=1
            r5 = runner_full.run(
                job_names=[JOB_BAR_1DAY_ET],
                symbols=["AAPL"],
                force=True,
                max_workers=1,
            )
            self.assertEqual(r5.months_built, 1)
            self.assertEqual(idx_repo.rows[(JOB_BAR_1DAY_ET, 2024, 3)].symbol_count, 1)
            self.assertEqual(idx_repo.symbols[(JOB_BAR_1DAY_ET, 2024, 3)], {"AAPL": 1})

            # 6) Equal-sized subset (--symbols MSFT, 1 == 1) rebuilds without --force!
            r6 = runner_full.run(
                job_names=[JOB_BAR_1DAY_ET], symbols=["MSFT"], max_workers=1
            )
            self.assertEqual(r6.months_built, 1)
            self.assertEqual(idx_repo.symbols[(JOB_BAR_1DAY_ET, 2024, 3)], {"MSFT": 1})

    def test_pluggable_standalone_job_and_failure_isolation_and_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            summary_dir = root / "summary"
            cal_repo = _FakeCalendarRepo([_make_cal_day(datetime.date(2024, 3, 1))])
            bar_repo = _FakeBarIndexRepo(
                [
                    BarIndexRecord(
                        symbol="AAPL",
                        timeframe="1Min",
                        year=2024,
                        month=3,
                        started_at=datetime.datetime(2024, 3, 1),
                        ended_at=datetime.datetime(2024, 4, 1),
                        file_path=str(root / "unused.parquet"),
                        is_checked=True,
                        is_audited=True,
                        audited_at=datetime.datetime(2024, 4, 2),
                    )
                ]
            )
            idx_repo = _InMemorySummaryIndexRepo()

            # Dry run does not write files or upsert index
            runner_ok = MarketDataSummaryRunner(
                summary_dir=summary_dir,
                bar_index_repo=bar_repo,
                calendar_repo=cal_repo,
                summary_index_repo=idx_repo,
                bundles=(),
                jobs=[_CustomStandaloneJob(should_fail=False)],
            )
            dry_report = runner_ok.run(job_names=["custom_test_summary"], dry_run=True)
            self.assertEqual(dry_report.months_built, 1)
            self.assertEqual(idx_repo.upsert_calls, 0)
            self.assertFalse(
                (summary_dir / "new_york" / "custom_test_summary" / "2024-03.parquet").exists()
            )

            # Failing job reports failure without writing broken rows to summary_index
            runner_fail = MarketDataSummaryRunner(
                summary_dir=summary_dir,
                bar_index_repo=bar_repo,
                calendar_repo=cal_repo,
                summary_index_repo=idx_repo,
                bundles=(),
                jobs=[_CustomStandaloneJob(should_fail=True)],
            )
            fail_report = runner_fail.run(job_names=["custom_test_summary"])
            self.assertEqual(fail_report.months_failed, 1)
            self.assertIn("boom in custom job", fail_report.failed_items[0])
            self.assertNotIn(("custom_test_summary", 2024, 3), idx_repo.rows)

    def test_multi_source_and_multi_timezone_layout_and_weekly_watermark(self) -> None:
        class _MultiTzCalendarRepo:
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

        class _MultiTzIndexRepo:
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

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw_dir = root / "raw"
            summary_dir = root / "summary"

            cal_days: list[MarketCalendarFields] = [
                _make_cal_day(datetime.date(2024, 1, 29)),
                _make_cal_day(datetime.date(2024, 1, 31)),
                _make_cal_day(datetime.date(2024, 2, 2)),
                MarketCalendarFields(
                    timezone="Asia/Tokyo",
                    date=datetime.date(2024, 1, 29),
                    open=datetime.datetime(2024, 1, 29, 9, 0),
                    close=datetime.datetime(2024, 1, 29, 15, 0),
                    open_utc=datetime.datetime(2024, 1, 29, 0, 0),
                    close_utc=datetime.datetime(2024, 1, 29, 6, 0),
                    session_open=datetime.datetime(2024, 1, 29, 9, 0),
                    session_close=datetime.datetime(2024, 1, 29, 15, 0),
                    session_open_utc=datetime.datetime(2024, 1, 29, 0, 0),
                    session_close_utc=datetime.datetime(2024, 1, 29, 6, 0),
                ),
                MarketCalendarFields(
                    timezone="Asia/Tokyo",
                    date=datetime.date(2024, 2, 2),
                    open=datetime.datetime(2024, 2, 2, 9, 0),
                    close=datetime.datetime(2024, 2, 2, 15, 0),
                    open_utc=datetime.datetime(2024, 2, 2, 0, 0),
                    close_utc=datetime.datetime(2024, 2, 2, 6, 0),
                    session_open=datetime.datetime(2024, 2, 2, 9, 0),
                    session_close=datetime.datetime(2024, 2, 2, 15, 0),
                    session_open_utc=datetime.datetime(2024, 2, 2, 0, 0),
                    session_close_utc=datetime.datetime(2024, 2, 2, 6, 0),
                ),
            ]
            cal_repo = _MultiTzCalendarRepo(cal_days)
            idx_repo = _MultiTzIndexRepo()

            sec_feb_path = raw_dir / "1Sec" / "AAPL_2024-02.parquet"
            _write_raw_1min_parquet(
                sec_feb_path,
                [
                    {
                        "timestamp": _et_to_utc(datetime.date(2024, 2, 2), 9, 30)
                        + datetime.timedelta(seconds=2),
                        "open": 100.0,
                        "high": 101.0,
                        "low": 99.5,
                        "close": 100.5,
                        "volume": 50.0,
                        "trade_count": 3.0,
                        "vwap": 100.2,
                    },
                    {
                        "timestamp": _et_to_utc(datetime.date(2024, 2, 2), 9, 30)
                        + datetime.timedelta(seconds=12),
                        "open": 100.5,
                        "high": 102.0,
                        "low": 100.0,
                        "close": 101.5,
                        "volume": 75.0,
                        "trade_count": 5.0,
                        "vwap": 101.0,
                    },
                ],
            )
            min_jan_path = raw_dir / "1Min" / "AAPL_2024-01.parquet"
            min_feb_path = raw_dir / "1Min" / "AAPL_2024-02.parquet"
            _write_raw_1min_parquet(
                min_jan_path,
                [
                    {
                        "timestamp": datetime.datetime(2024, 1, 29, 1, 0),
                        "open": 95.0,
                        "high": 96.0,
                        "low": 94.0,
                        "close": 95.5,
                        "volume": 40.0,
                    },
                    {
                        "timestamp": _et_to_utc(datetime.date(2024, 1, 29), 10, 0),
                        "open": 100.0,
                        "high": 102.0,
                        "low": 99.0,
                        "close": 101.0,
                        "volume": 100.0,
                    },
                ],
            )
            _write_raw_1min_parquet(
                min_feb_path,
                [
                    {
                        "timestamp": datetime.datetime(2024, 2, 2, 2, 0),
                        "open": 96.0,
                        "high": 98.0,
                        "low": 95.0,
                        "close": 97.5,
                        "volume": 60.0,
                    },
                    {
                        "timestamp": _et_to_utc(datetime.date(2024, 2, 2), 14, 0),
                        "open": 101.0,
                        "high": 105.0,
                        "low": 100.5,
                        "close": 104.0,
                        "volume": 200.0,
                    },
                ],
            )

            t1 = datetime.datetime(2024, 2, 3, 12, 0)
            bar_records = [
                BarIndexRecord(
                    symbol="AAPL",
                    timeframe="1Sec",
                    year=2024,
                    month=2,
                    started_at=datetime.datetime(2024, 2, 1),
                    ended_at=datetime.datetime(2024, 3, 1),
                    file_path=str(sec_feb_path),
                    is_audited=True,
                    audited_at=t1,
                ),
                BarIndexRecord(
                    symbol="AAPL",
                    timeframe="1Min",
                    year=2024,
                    month=1,
                    started_at=datetime.datetime(2024, 1, 1),
                    ended_at=datetime.datetime(2024, 2, 1),
                    file_path=str(min_jan_path),
                    is_audited=True,
                    audited_at=t1,
                ),
                BarIndexRecord(
                    symbol="AAPL",
                    timeframe="1Min",
                    year=2024,
                    month=2,
                    started_at=datetime.datetime(2024, 2, 1),
                    ended_at=datetime.datetime(2024, 3, 1),
                    file_path=str(min_feb_path),
                    is_audited=True,
                    audited_at=t1,
                ),
            ]
            bar_repo = _FakeBarIndexRepo(bar_records)

            ny_runner = MarketDataSummaryRunner(
                summary_dir=summary_dir,
                bar_index_repo=bar_repo,
                calendar_repo=cal_repo,
                summary_index_repo=idx_repo,
                market_timezone="America/New_York",
            )
            ny_assignments = (
                validate_summary_assignment("1Sec", ("5Sec", "15Sec")),
                validate_summary_assignment(
                    "1Min", ("5Min", "1Hour", "1Day", "1Week", "1Month")
                ),
            )
            ny_report = ny_runner.run(assignments=ny_assignments, max_workers=1)
            self.assertEqual(ny_report.timezone, "America/New_York")
            self.assertEqual(ny_report.timezone_slug, "new_york")
            self.assertEqual(ny_report.months_failed, 0)
            self.assertTrue((summary_dir / "new_york" / "5Sec" / "2024-02.parquet").is_file())
            self.assertTrue((summary_dir / "new_york" / "15Sec" / "2024-02.parquet").is_file())
            self.assertTrue((summary_dir / "new_york" / "5Min" / "2024-02.parquet").is_file())
            self.assertTrue((summary_dir / "new_york" / "1Week" / "2024-02.parquet").is_file())
            self.assertTrue((summary_dir / "new_york" / "1Month" / "2024-02.parquet").is_file())
            self.assertEqual(
                idx_repo.rows[("America/New_York", "5Sec", 2024, 2)].source_timeframe,
                "1Sec",
            )
            self.assertEqual(
                idx_repo.rows[("America/New_York", "1Week", 2024, 2)].source_timeframe,
                "1Min",
            )
            self.assertEqual(
                idx_repo.rows[("America/New_York", "1Week", 2024, 2)].source_file_count,
                2,
            )

            ny_rerun = ny_runner.run(assignments=ny_assignments, max_workers=1)
            self.assertEqual(ny_rerun.months_built, 0)

            # Advance Jan 2024 audited_at -> invalidates Feb 2024 1Week (prior-month peek)!
            bar_records[1] = bar_records[1].model_copy(
                update={"audited_at": datetime.datetime(2024, 2, 4, 12, 0)}
            )
            bar_repo_updated = _FakeBarIndexRepo(bar_records)
            ny_runner_updated = MarketDataSummaryRunner(
                summary_dir=summary_dir,
                bar_index_repo=bar_repo_updated,
                calendar_repo=cal_repo,
                summary_index_repo=idx_repo,
                market_timezone="America/New_York",
            )
            feb_only = ny_runner_updated.run(
                assignments=(validate_summary_assignment("1Min", ("1Day", "1Week")),),
                start_ym=(2024, 2),
                end_ym=(2024, 2),
                max_workers=1,
            )
            self.assertEqual(feb_only.months_built, 1)
            self.assertEqual(feb_only.months_skipped_up_to_date, 1)

            # Multi-timezone build in Asia/Tokyo -> disjoint summary/tokyo/ folder & index rows
            tokyo_runner = MarketDataSummaryRunner(
                summary_dir=summary_dir,
                bar_index_repo=bar_repo,
                calendar_repo=cal_repo,
                summary_index_repo=idx_repo,
                market_timezone="tokyo",
            )
            tokyo_report = tokyo_runner.run(
                assignments=(validate_summary_assignment("1Min", ("1Day", "1Week")),),
                max_workers=1,
            )
            self.assertEqual(tokyo_report.timezone, "Asia/Tokyo")
            self.assertEqual(tokyo_report.timezone_slug, "tokyo")
            self.assertTrue((summary_dir / "tokyo" / "1Day" / "2024-02.parquet").is_file())
            self.assertTrue((summary_dir / "tokyo" / "1Week" / "2024-02.parquet").is_file())
            self.assertIn(("Asia/Tokyo", "1Day", 2024, 2), idx_repo.rows)
            self.assertIn(("America/New_York", "1Day", 2024, 2), idx_repo.rows)

            # Fail-fast on invalid timezone or 1Tick
            with self.assertRaises(ValueError):
                MarketDataSummaryRunner(
                    summary_dir=summary_dir,
                    bar_index_repo=bar_repo,
                    calendar_repo=cal_repo,
                    summary_index_repo=idx_repo,
                    market_timezone="Mars/Olympus",
                )
            with self.assertRaises(ValueError):
                MarketDataSummaryRunner(
                    summary_dir=summary_dir,
                    bar_index_repo=bar_repo,
                    calendar_repo=cal_repo,
                    summary_index_repo=idx_repo,
                    source_timeframe="1Tick",
                )


class TestSummaryConfigAndHelpers(unittest.TestCase):
    def test_market_data_config_summary_directory_default_and_override(self) -> None:
        cfg_default = MarketDataConfig(
            root_directory=Path("/Volumes/backtesting_main/data"),
            assets_file="_assets.parquet",
            index_file="_index.parquet",
            aggregated_data_monthly_file="_m.parquet",
            aggregated_data_daily_file="_d.parquet",
        )
        self.assertEqual(
            cfg_default.resolved_summary_directory,
            Path("/Volumes/backtesting_main/summary"),
        )
        cfg_override = MarketDataConfig(
            root_directory=Path("/Volumes/backtesting_main/data"),
            assets_file="_assets.parquet",
            index_file="_index.parquet",
            aggregated_data_monthly_file="_m.parquet",
            aggregated_data_daily_file="_d.parquet",
            summary_directory=Path("/custom/summary"),
        )
        self.assertEqual(cfg_override.resolved_summary_directory, Path("/custom/summary"))

    def test_parse_year_month_and_atomic_write(self) -> None:
        self.assertEqual(parse_year_month("2024-07"), (2024, 7))
        with self.assertRaises(ValueError):
            parse_year_month("2024-13")
        with self.assertRaises(ValueError):
            parse_year_month("2024")

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "nested" / "2024-01.parquet"
            tbl = pa.table({"a": [1, 2, 3]})
            write_parquet_atomic(tbl, out)
            self.assertTrue(out.is_file())
            self.assertEqual(pq.read_table(out).num_rows, 3)

    def test_summary_index_repository_mock_db_et_utc_and_symbol_mapping(self) -> None:
        executed: list[tuple[object, object]] = []
        executemany_calls: list[tuple[object, list[object]]] = []
        stored_row: dict[str, Any] = {
            "timezone": "America/New_York",
            "timeframe": JOB_BAR_1DAY_ET,
            "source_timeframe": "1Min",
            "year": 2024,
            "month": 1,
            "started_at_local": datetime.datetime(2024, 1, 1, 0, 0),
            "ended_at_local": datetime.datetime(2024, 2, 1, 0, 0),
            "started_at_utc": datetime.datetime(2024, 1, 1, 5, 0),
            "ended_at_utc": datetime.datetime(2024, 2, 1, 5, 0),
            "output_file_path": "/Volumes/backtesting_main/summary/new_york/1Day/2024-01.parquet",
            "source_file_count": 5000,
            "source_max_audited_at": datetime.datetime(2024, 2, 2, 10, 0),
            "row_count": 120000,
            "symbol_count": 5000,
            "built_at": datetime.datetime(2024, 2, 3, 12, 0),
            "updated_at": datetime.datetime(2024, 2, 3, 12, 0),
        }
        stored_symbol_row: dict[str, Any] = {
            "timezone": "America/New_York",
            "timeframe": JOB_BAR_1DAY_ET,
            "year": 2024,
            "month": 1,
            "symbol": "AAPL",
            "row_count": 48,
            "updated_at": datetime.datetime(2024, 2, 3, 12, 0),
        }

        class _FakeCursorResult:
            def __init__(self, rows: list[dict[str, Any]]) -> None:
                self._rows = rows

            def fetchall(self) -> list[dict[str, Any]]:
                return self._rows

        class _FakeCursor:
            def executemany(self, query: object, params_seq: Sequence[object]) -> None:
                executemany_calls.append((query, list(params_seq)))

            def __enter__(self) -> _FakeCursor:
                return self

            def __exit__(self, *args: object) -> None:
                return None

        class _FakeConn:
            def execute(self, query: object, params: object = None) -> _FakeCursorResult:
                executed.append((query, params))
                q_str = str(query)
                if "summary_symbols" in q_str:
                    return _FakeCursorResult([stored_symbol_row])
                return _FakeCursorResult([stored_row])

            def cursor(self) -> _FakeCursor:
                return _FakeCursor()

            def __enter__(self) -> _FakeConn:
                return self

            def __exit__(self, *args: object) -> None:
                return None

        class _FakePool:
            def connection(self) -> _FakeConn:
                return _FakeConn()

            def transaction(self) -> _FakeConn:
                return _FakeConn()

        repo = SummaryIndexRepository(_FakePool())  # type: ignore[arg-type]
        rec = SummaryIndexRecord(
            timeframe=JOB_BAR_1DAY_ET,
            source_timeframe="1Min",
            year=2024,
            month=1,
            started_at_local=datetime.datetime(2024, 1, 1, 0, 0, tzinfo=NY_TZ),
            ended_at_local=datetime.datetime(2024, 2, 1, 0, 0, tzinfo=NY_TZ),
            started_at_utc=datetime.datetime(2024, 1, 1, 5, 0, tzinfo=UTC_TZ),
            ended_at_utc=datetime.datetime(2024, 2, 1, 5, 0, tzinfo=UTC_TZ),
            output_file_path="/Volumes/backtesting_main/summary/new_york/1Day/2024-01.parquet",
            source_file_count=5000,
            source_max_audited_at=datetime.datetime(2024, 2, 2, 10, 0),
            row_count=120000,
            symbol_count=5000,
            built_at=datetime.datetime(2024, 2, 3, 12, 0),
            updated_at=datetime.datetime(2024, 2, 3, 12, 0),
        )
        repo.upsert(rec, symbol_row_counts=[("AAPL", 48), ("MSFT", 46)])
        # Verify upsert stripped tzinfo to naive local & naive UTC and wrote summary_symbols
        upsert_params = executed[0][1]
        assert isinstance(upsert_params, tuple)
        self.assertEqual(upsert_params[0], "America/New_York")
        self.assertEqual(upsert_params[1], JOB_BAR_1DAY_ET)
        self.assertEqual(upsert_params[5], datetime.datetime(2024, 1, 1, 0, 0))
        self.assertIsNone(upsert_params[5].tzinfo)
        self.assertEqual(upsert_params[6], datetime.datetime(2024, 2, 1, 0, 0))
        self.assertIsNone(upsert_params[6].tzinfo)
        self.assertEqual(upsert_params[7], datetime.datetime(2024, 1, 1, 5, 0))
        self.assertIsNone(upsert_params[7].tzinfo)
        self.assertEqual(upsert_params[8], datetime.datetime(2024, 2, 1, 5, 0))
        self.assertIsNone(upsert_params[8].tzinfo)
        self.assertEqual(len(executemany_calls), 1)
        self.assertEqual(len(executemany_calls[0][1]), 2)

        by_tf = repo.get_by_timeframe(JOB_BAR_1DAY_ET)
        self.assertIn((2024, 1), by_tf)
        loaded = by_tf[(2024, 1)]
        self.assertEqual(loaded.timezone, "America/New_York")
        self.assertEqual(loaded.timeframe, JOB_BAR_1DAY_ET)
        self.assertEqual(loaded.symbol_count, 5000)
        self.assertEqual(loaded.started_at_local, datetime.datetime(2024, 1, 1, 0, 0))
        self.assertEqual(loaded.ended_at_local, datetime.datetime(2024, 2, 1, 0, 0))
        self.assertEqual(loaded.started_at_utc, datetime.datetime(2024, 1, 1, 5, 0))
        self.assertEqual(loaded.ended_at_utc, datetime.datetime(2024, 2, 1, 5, 0))

        by_month = repo.get_by_month(2024, 1, timeframes=[JOB_BAR_1DAY_ET])
        self.assertIn(JOB_BAR_1DAY_ET, by_month)

        in_range = repo.get_range(
            JOB_BAR_1DAY_ET, start_ym=(2024, 1), end_ym=(2024, 1)
        )
        self.assertEqual(len(in_range), 1)

        syms = repo.get_symbols_by_month(2024, 1, timeframe=JOB_BAR_1DAY_ET)
        self.assertEqual(len(syms), 1)
        self.assertEqual(syms[0].timezone, "America/New_York")
        self.assertEqual(syms[0].symbol, "AAPL")
        self.assertEqual(syms[0].row_count, 48)

        months = repo.get_months_by_symbol("AAPL", timeframe=JOB_BAR_1DAY_ET)
        self.assertEqual(len(months), 1)
        self.assertEqual((months[0].year, months[0].month), (2024, 1))

    def test_summary_index_repository_multi_timezone_isolation_and_init_sql(self) -> None:
        # Verify init.sql contains idempotent timezone migration blocks
        init_sql = (
            Path(__file__).resolve().parents[2] / "market_data" / "db" / "init.sql"
        ).read_text(encoding="utf-8")
        self.assertIn("PRIMARY KEY (timezone, date)", init_sql)
        self.assertIn("PRIMARY KEY (timezone, timeframe, year, month)", init_sql)
        self.assertIn("PRIMARY KEY (timezone, timeframe, year, month, symbol)", init_sql)
        self.assertIn("RENAME COLUMN started_at_et TO started_at_local", init_sql)
        self.assertIn("RENAME COLUMN ended_at_et TO ended_at_local", init_sql)
        self.assertIn("idx_summary_index_local_range", init_sql)

        # Verify legacy alias construction on SummaryIndexRecord
        legacy_rec = SummaryIndexRecord.model_validate(
            {
                "timeframe": "1Day",
                "source_timeframe": "1Min",
                "year": 2024,
                "month": 1,
                "started_at_et": datetime.datetime(2024, 1, 1, 0, 0),
                "ended_at_et": datetime.datetime(2024, 2, 1, 0, 0),
                "started_at_utc": datetime.datetime(2024, 1, 1, 5, 0),
                "ended_at_utc": datetime.datetime(2024, 2, 1, 5, 0),
                "output_file_path": "/tmp/summary/new_york/1Day/2024-01.parquet",
            }
        )
        self.assertEqual(legacy_rec.timezone, "America/New_York")
        self.assertEqual(legacy_rec.started_at_local, datetime.datetime(2024, 1, 1, 0, 0))

        # Verify Tokyo and New York queries pass distinct timezone params
        seen_params: list[object] = []

        class _FakeCursorResult:
            def __init__(self, rows: list[dict[str, Any]]) -> None:
                self._rows = rows

            def fetchall(self) -> list[dict[str, Any]]:
                return self._rows

        class _FakeCursor:
            def executemany(self, query: object, params_seq: Sequence[object]) -> None:
                seen_params.append(list(params_seq))

            def __enter__(self) -> _FakeCursor:
                return self

            def __exit__(self, *args: object) -> None:
                return None

        class _FakeConn:
            def execute(self, query: object, params: object = None) -> _FakeCursorResult:
                seen_params.append(params)
                return _FakeCursorResult([])

            def cursor(self) -> _FakeCursor:
                return _FakeCursor()

            def __enter__(self) -> _FakeConn:
                return self

            def __exit__(self, *args: object) -> None:
                return None

        class _FakePool:
            def connection(self) -> _FakeConn:
                return _FakeConn()

            def transaction(self) -> _FakeConn:
                return _FakeConn()

        repo = SummaryIndexRepository(_FakePool())  # type: ignore[arg-type]
        tokyo_rec = SummaryIndexRecord(
            timezone="tokyo",
            timeframe="1Day",
            source_timeframe="1Min",
            year=2024,
            month=1,
            started_at_local=datetime.datetime(2024, 1, 1, 0, 0),
            ended_at_local=datetime.datetime(2024, 2, 1, 0, 0),
            started_at_utc=datetime.datetime(2023, 12, 31, 15, 0),
            ended_at_utc=datetime.datetime(2024, 1, 31, 15, 0),
            output_file_path="/tmp/summary/tokyo/1Day/2024-01.parquet",
        )
        repo.upsert(tokyo_rec, symbol_row_counts=[("7203", 20)])
        # INSERT into summary_index has normalized 'Asia/Tokyo'
        assert isinstance(seen_params[0], tuple)
        self.assertEqual(seen_params[0][0], "Asia/Tokyo")
        # DELETE summary_symbols scoped to 'Asia/Tokyo'
        self.assertEqual(seen_params[1], ("Asia/Tokyo", "1Day", 2024, 1))
        # INSERT summary_symbols scoped to 'Asia/Tokyo'
        assert isinstance(seen_params[2], list)
        self.assertEqual(seen_params[2][0][0], "Asia/Tokyo")

        repo.get_by_timeframe("1Day", timezone="jst")
        self.assertEqual(seen_params[-1], ("Asia/Tokyo", "1Day"))

        repo.get_by_month(2024, 1, timeframes=["1Day"], timezone="Asia/Tokyo")
        self.assertEqual(seen_params[-1], ["Asia/Tokyo", 2024, 1, ["1Day"]])

        repo.get_symbols_by_month(2024, 1, timeframe="1Day", timezone="tokyo")
        self.assertEqual(seen_params[-1], ["Asia/Tokyo", 2024, 1, "1Day"])

        repo.get_months_by_symbol("7203", timeframe="1Day", timezone="tokyo")
        self.assertEqual(seen_params[-1], ["Asia/Tokyo", "7203", "1Day"])


if __name__ == "__main__":
    unittest.main()
