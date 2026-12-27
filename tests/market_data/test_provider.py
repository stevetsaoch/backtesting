from __future__ import annotations

import datetime
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

import pandas as pd

from market_data.provider import (
    CatalogBarLoader,
    CatalogCoverageError,
    CorporateActionIndex,
    PostgresUniverseProvider,
    StaticUniverseProvider,
    TradingCalendarService,
    et_datetime_to_naive_utc,
    utc_to_ny_time,
)
from market_data.schemas import (
    CorporateActionFields,
    MarketCalendarFields,
    NautilusBarIndexRecord,
)
from market_data.transformer.transformer import (
    CatalogDataTransformer,
    build_bar_type,
    build_equity_instrument,
)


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
    def __init__(self, symbols: list[str]) -> None:
        self._symbols = symbols

    def get_symbols(self, exchanges=None, status=None, statuses=None, asset_class=None):
        return list(self._symbols)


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


if __name__ == "__main__":
    unittest.main()
