from __future__ import annotations

import datetime
import tempfile
import unittest
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pandas as pd
from alpaca.data.timeframe import TimeFrameUnit

from gui.data_status.repair_trigger import (
    RepairJobState,
    build_repair_args,
    is_process_running,
)
from market_data.data.auditor import BarDataAuditor, canonical_filename
from market_data.repair import (
    expand_spanning_error_targets,
    group_error_records,
    is_spanning_catalog_error,
    main as repair_main,
    run_error_repair,
)
from market_data.transformer.transformer import (
    CatalogDataTransformer,
    build_bar_type,
    build_equity_instrument,
    catalog_file_covered_months,
    parse_spanning_filenames_from_error,
)
from market_data.schemas import (
    BarIndexRecord,
    CatalogTransformSummary,
    DataAuditSummary,
    NautilusBarIndexRecord,
    SymbolAuditState,
)
from market_data.transformer.repository import NautilusBarIndexRepository
from market_data.transformer.runner import CatalogTransformRunner
from schemas import DataAuditConfig


class _FakeResult:
    def __init__(self, rows: list[dict[str, object]]) -> None:
        self._rows = rows

    def fetchall(self) -> list[dict[str, object]]:
        return self._rows


class _FakeConn:
    def __init__(self, rows: list[dict[str, object]]) -> None:
        self._rows = rows
        self.executed: list[tuple[str, list[object]]] = []

    def __enter__(self) -> _FakeConn:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    def execute(self, query: Any, params: Sequence[object] = ()) -> _FakeResult:
        sql_text = query.as_string(None) if hasattr(query, "as_string") else str(query)
        self.executed.append((sql_text, list(params)))
        return _FakeResult(self._rows)


class _FakeDB:
    def __init__(self, rows: list[dict[str, object]]) -> None:
        self.conn = _FakeConn(rows)

    def connection(self) -> _FakeConn:
        return self.conn


def _make_nautilus_error_dict(
    *,
    symbol: str = "AAPL",
    timeframe: str = "1Min",
    venue: str = "XNAS",
    year: int = 2025,
    month: int = 12,
    status: str = "failed",
    error_message: str | None = "RuntimeError: boom",
) -> dict[str, object]:
    return {
        "symbol": symbol,
        "timeframe": timeframe,
        "venue": venue,
        "bar_type": f"{symbol}.{venue}-1-MINUTE-LAST-EXTERNAL",
        "year": year,
        "month": month,
        "status": status,
        "source_file_path": f"/tmp/{symbol}/{timeframe}/{year:04d}-{month:02d}.parquet",
        "source_audited_at": datetime.datetime(2026, 1, 1, 10, 0, 0),
        "catalog_file_path": None,
        "raw_bar_count": None,
        "raw_first_bar_at": None,
        "raw_last_bar_at": None,
        "catalog_bar_count": None,
        "catalog_first_bar_at": None,
        "catalog_last_bar_at": None,
        "mismatch_reason": None,
        "error_message": error_message,
        "audited_at": datetime.datetime(2026, 1, 1, 10, 0, 0),
        "transformed_at": None,
        "updated_at": datetime.datetime(2026, 1, 1, 10, 0, 0),
    }


def _make_nautilus_error_record(
    *,
    symbol: str = "AAPL",
    timeframe: str = "1Min",
    venue: str = "XNAS",
    year: int = 2025,
    month: int = 12,
    status: str = "failed",
    error_message: str | None = "RuntimeError: boom",
) -> NautilusBarIndexRecord:
    return NautilusBarIndexRecord(
        symbol=symbol,
        timeframe=timeframe,
        venue=venue,
        bar_type=f"{symbol}.{venue}-1-MINUTE-LAST-EXTERNAL",
        year=year,
        month=month,
        status=status,  # type: ignore[arg-type]
        source_file_path=f"/tmp/{symbol}/{timeframe}/{year:04d}-{month:02d}.parquet",
        error_message=error_message,
    )


def _make_month_bars_df(
    symbol: str,
    year: int,
    month: int,
    *,
    open_price: float = 100.0,
    include_next_month_boundary: bool = False,
) -> pd.DataFrame:
    ts1 = pd.Timestamp(year=year, month=month, day=2, hour=14, minute=30, tz="UTC")
    ts2 = pd.Timestamp(year=year, month=month, day=15, hour=19, minute=59, tz="UTC")
    rows = [
        {
            "symbol": symbol,
            "timestamp": ts1,
            "open": open_price,
            "high": open_price + 1.0,
            "low": open_price - 1.0,
            "close": open_price + 0.5,
            "volume": 1000.0,
            "trade_count": 10.0,
            "vwap": open_price + 0.25,
        },
        {
            "symbol": symbol,
            "timestamp": ts2,
            "open": open_price + 0.5,
            "high": open_price + 2.0,
            "low": open_price - 0.5,
            "close": open_price + 1.5,
            "volume": 2000.0,
            "trade_count": 20.0,
            "vwap": open_price + 1.0,
        },
    ]
    if include_next_month_boundary:
        next_y, next_m = (year + 1, 1) if month == 12 else (year, month + 1)
        rows.append(
            {
                "symbol": symbol,
                "timestamp": pd.Timestamp(
                    year=next_y, month=next_m, day=1, hour=0, minute=0, tz="UTC"
                ),
                "open": 999.0,
                "high": 999.0,
                "low": 999.0,
                "close": 999.0,
                "volume": 1.0,
                "trade_count": 1.0,
                "vwap": 999.0,
            }
        )
    return pd.DataFrame(rows).set_index(["symbol", "timestamp"])


class _FakeBarSet:
    def __init__(self, df: pd.DataFrame) -> None:
        self.df = df


class _TargetedFakeClient:
    def __init__(
        self,
        bars_by_sym_month: dict[str, dict[tuple[int, int], pd.DataFrame]],
    ) -> None:
        self._bars = bars_by_sym_month
        self.calls: list[tuple[str, int, int, Any]] = []
        self.month_discovery_called = False

    def get_stock_bars(self, request: Any) -> _FakeBarSet:
        if request.timeframe.unit == TimeFrameUnit.Month:
            self.month_discovery_called = True
            return _FakeBarSet(pd.DataFrame())
        sym = str(request.symbol_or_symbols)
        start_ts = pd.Timestamp(request.start)
        ym = (int(start_ts.year), int(start_ts.month))
        self.calls.append((sym, ym[0], ym[1], request.end))
        df = self._bars.get(sym, {}).get(ym, pd.DataFrame())
        return _FakeBarSet(df.copy())


class _FakeAssetRepo:
    def get_symbols(
        self,
        *,
        exchanges: Sequence[str] | None = None,
        statuses: Sequence[str] | None = None,
    ) -> list[str]:
        return []


class _FakeBarIndexRepo:
    def __init__(self, initial: Sequence[BarIndexRecord] = ()) -> None:
        self.records: dict[tuple[str, str, int, int], BarIndexRecord] = {
            (r.symbol, r.timeframe, r.year, r.month): r for r in initial
        }
        self.upserted_audited: list[tuple[str, str, int, int]] = []

    def get_by_symbol(self, symbol: str, timeframe: str) -> dict[tuple[int, int], BarIndexRecord]:
        return {
            (y, m): rec
            for (s, tf, y, m), rec in self.records.items()
            if s == symbol and tf == timeframe
        }

    def get_audited(
        self,
        *,
        timeframe: str | None = None,
        symbols: Sequence[str] | None = None,
        exchanges: Sequence[str] | None = None,
        statuses: Sequence[str] | None = None,
    ) -> list[BarIndexRecord]:
        out = [r for r in self.records.values() if r.is_audited]
        if timeframe is not None:
            out = [r for r in out if r.timeframe == timeframe]
        if symbols is not None:
            sym_set = set(symbols)
            out = [r for r in out if r.symbol in sym_set]
        return sorted(out, key=lambda r: (r.symbol, r.year, r.month))

    def upsert_checked(self, **kwargs: Any) -> None:
        raise AssertionError("Targeted audit should not call upsert_checked")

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
        self.upserted_audited.append((symbol, timeframe, year, month))
        self.records[(symbol, timeframe, year, month)] = BarIndexRecord(
            symbol=symbol,
            timeframe=timeframe,
            year=year,
            month=month,
            started_at=started_at,
            ended_at=ended_at,
            file_path=file_path,
            is_checked=True,
            checked_at=checked_at,
            is_audited=True,
            audited_at=audited_at,
        )


class _FakeStateRepo:
    def __init__(self, states: dict[str, SymbolAuditState] | None = None) -> None:
        self.states = states or {}
        self.upsert_calls = 0

    def get_all(self, timeframe: str) -> dict[str, SymbolAuditState]:
        return dict(self.states)

    def upsert(self, **kwargs: Any) -> None:
        self.upsert_calls += 1


class _InMemoryNautilusStore:
    def __init__(self) -> None:
        self.records: dict[tuple[str, str, int, int], NautilusBarIndexRecord] = {}

    def get_by_symbol(
        self, symbol: str, bar_type: str
    ) -> dict[tuple[int, int], NautilusBarIndexRecord]:
        return {
            (y, m): rec
            for (s, bt, y, m), rec in self.records.items()
            if s == symbol and bt == bar_type
        }

    def upsert(self, record: NautilusBarIndexRecord) -> None:
        self.records[(record.symbol, record.bar_type, record.year, record.month)] = record


class _FakeErrorRepo:
    def __init__(self, records: Sequence[NautilusBarIndexRecord]) -> None:
        self._records = list(records)
        self.seen_kwargs: dict[str, Any] = {}

    def get_error_records(
        self,
        *,
        timeframe: str | None = None,
        venue: str | None = None,
        symbols: Sequence[str] | None = None,
        limit: int | None = None,
    ) -> list[NautilusBarIndexRecord]:
        self.seen_kwargs = {
            "timeframe": timeframe,
            "venue": venue,
            "symbols": list(symbols) if symbols is not None else None,
            "limit": limit,
        }
        out = list(self._records)
        if timeframe is not None:
            out = [r for r in out if r.timeframe == timeframe]
        if venue is not None:
            out = [r for r in out if r.venue == venue.upper()]
        if symbols is not None:
            sym_set = set(symbols)
            out = [r for r in out if r.symbol in sym_set]
        if limit is not None:
            out = out[:limit]
        return out


class _FakeTargetedAuditor:
    def __init__(self, *, fail_symbols: list[str] | None = None) -> None:
        self.calls: list[tuple[str | None, dict[str, set[tuple[int, int]]]]] = []
        self._fail_symbols = list(fail_symbols or [])

    def audit_target_months(
        self,
        target_months: Mapping[str, Collection[tuple[int, int]]],
        *,
        timeframe: str | None = None,
        max_workers: int | None = None,
    ) -> DataAuditSummary:
        _ = max_workers
        normalized = {s: set(v) for s, v in target_months.items()}
        self.calls.append((timeframe, normalized))
        return DataAuditSummary(
            timeframe=timeframe or "1Min",
            symbols_total=len(normalized),
            symbols_processed=len(normalized) - len(self._fail_symbols),
            symbols_failed=len(self._fail_symbols),
            files_downloaded=1,
            files_audited=sum(len(v) for v in normalized.values()),
            failed_symbols=list(self._fail_symbols),
        )


class _FakeTargetedTransformer:
    def __init__(
        self,
        venue: str,
        *,
        failed_items: list[str] | None = None,
    ) -> None:
        self.venue = venue
        self.calls: list[tuple[str, dict[str, set[tuple[int, int]]], bool]] = []
        self._failed_items = list(failed_items or [])

    def transform_target_months(
        self,
        target_months: Mapping[str, Collection[tuple[int, int]]],
        *,
        timeframe: str = "1Min",
        max_workers: int = 4,
        force: bool = True,
        dry_run: bool = False,
    ) -> CatalogTransformSummary:
        _ = max_workers, dry_run
        normalized = {s: set(v) for s, v in target_months.items()}
        self.calls.append((timeframe, normalized, force))
        total = sum(len(v) for v in normalized.values())
        failed_cnt = len(self._failed_items)
        return CatalogTransformSummary(
            catalog_path="/tmp/catalog",
            venue=self.venue,
            timeframe=timeframe,
            symbols_total=len(normalized),
            symbols_processed=len(normalized),
            months_total=total,
            months_replaced=max(0, total - failed_cnt),
            months_failed=failed_cnt,
            failed_items=list(self._failed_items),
        )


class TestRepositoryGetErrorRecords(unittest.TestCase):
    def test_filters_and_ordering(self) -> None:
        db = _FakeDB(
            [
                _make_nautilus_error_dict(symbol="AAPL", status="failed"),
                _make_nautilus_error_dict(symbol="MSFT", status="missing_raw"),
            ]
        )
        repo = NautilusBarIndexRepository(db)  # type: ignore[arg-type]
        rows = repo.get_error_records(
            timeframe="1Min",
            venue="xnas",
            symbols=["AAPL", "MSFT"],
            limit=10,
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual([r.symbol for r in rows], ["AAPL", "MSFT"])
        sql_text, params = db.conn.executed[0]
        self.assertIn("status = ANY(%s)", sql_text)
        self.assertIn("timeframe = %s", sql_text)
        self.assertIn("venue = %s", sql_text)
        self.assertIn("symbol = ANY(%s)", sql_text)
        self.assertIn("ORDER BY timeframe, venue, symbol, year, month", sql_text)
        self.assertIn("LIMIT %s", sql_text)
        self.assertEqual(params[0], ["failed", "missing_raw"])
        self.assertEqual(params[1], "1Min")
        self.assertEqual(params[2], "XNAS")
        self.assertEqual(params[3], ["AAPL", "MSFT"])
        self.assertEqual(params[4], 10)

    def test_empty_symbols_and_zero_or_negative_limit(self) -> None:
        db = _FakeDB([])
        repo = NautilusBarIndexRepository(db)  # type: ignore[arg-type]
        self.assertEqual(repo.get_error_records(symbols=[]), [])
        self.assertEqual(repo.get_error_records(limit=0), [])
        self.assertEqual(db.conn.executed, [])
        with self.assertRaises(ValueError):
            repo.get_error_records(limit=-1)


class TestAuditorTargetMonths(unittest.TestCase):
    def test_bypasses_skips_and_preserves_half_open_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Pre-create mismatched 2025-12 parquet and healthy 2025-11 parquet
            sym_dir = root / "AAPL" / "1Min"
            sym_dir.mkdir(parents=True)
            old_nov = _make_month_bars_df("AAPL", 2025, 11, open_price=50.0)
            nov_path = sym_dir / canonical_filename(2025, 11)
            old_nov.to_parquet(nov_path, engine="pyarrow", compression="snappy")

            old_dec = _make_month_bars_df("AAPL", 2025, 12, open_price=100.0)
            dec_path = sym_dir / canonical_filename(2025, 12)
            old_dec.to_parquet(dec_path, engine="pyarrow", compression="snappy")

            # Remote has updated 2025-12 (plus stray 2026-01-01 boundary bar) and missing 2025-10
            remote_dec = _make_month_bars_df(
                "AAPL",
                2025,
                12,
                open_price=105.0,
                include_next_month_boundary=True,
            )
            remote_oct = _make_month_bars_df("AAPL", 2025, 10, open_price=90.0)
            client = _TargetedFakeClient(
                {
                    "AAPL": {
                        (2025, 10): remote_oct,
                        (2025, 12): remote_dec,
                    }
                }
            )
            bar_repo = _FakeBarIndexRepo(
                [
                    BarIndexRecord(
                        symbol="AAPL",
                        timeframe="1Min",
                        year=2025,
                        month=12,
                        started_at=datetime.datetime(2025, 12, 1),
                        ended_at=datetime.datetime(2026, 1, 1),
                        file_path=str(dec_path),
                        is_checked=True,
                        is_audited=True,
                        audited_at=datetime.datetime(2026, 1, 10),
                    )
                ]
            )
            # Mark symbol as inactive_complete and freshly checked — must be bypassed
            state_repo = _FakeStateRepo(
                {
                    "AAPL": SymbolAuditState(
                        symbol="AAPL",
                        timeframe="1Min",
                        last_checked_at=datetime.datetime(2026, 12, 29, 12, 0),
                        is_inactive_complete=True,
                    )
                }
            )
            auditor = BarDataAuditor(
                client=client,  # type: ignore[arg-type]
                root_directory=root,
                asset_repository=_FakeAssetRepo(),  # type: ignore[arg-type]
                bar_index_repository=bar_repo,  # type: ignore[arg-type]
                symbol_state_repository=state_repo,  # type: ignore[arg-type]
                audit_config=DataAuditConfig(
                    freshness_hours=24.0,
                    audit_every_n=4,
                    max_workers=1,
                ),
                now_fn=lambda: datetime.datetime(
                    2026, 12, 29, 12, 0, tzinfo=datetime.timezone.utc
                ),
            )

            summary = auditor.audit_target_months(
                {"AAPL": [(2025, 10), (2025, 12)]},
                timeframe="1Min",
            )

            self.assertFalse(client.month_discovery_called)
            self.assertEqual(summary.symbols_processed, 1)
            self.assertEqual(summary.files_downloaded, 1)
            self.assertEqual(summary.files_audited, 1)
            self.assertEqual(summary.files_replaced_on_mismatch, 1)
            # Healthy 2025-11 was never fetched or touched
            self.assertEqual([(c[0], c[1], c[2]) for c in client.calls], [("AAPL", 2025, 10), ("AAPL", 2025, 12)])
            # Half-open end requested as month_end - 1us
            for _, yr, mo, req_end in client.calls:
                next_y, next_m = (yr + 1, 1) if mo == 12 else (yr, mo + 1)
                expected_end = datetime.datetime(
                    next_y, next_m, 1, tzinfo=datetime.timezone.utc
                ) - datetime.timedelta(microseconds=1)
                req_end_utc = (
                    req_end.astimezone(datetime.timezone.utc)
                    if req_end.tzinfo is not None
                    else req_end.replace(tzinfo=datetime.timezone.utc)
                )
                self.assertEqual(req_end_utc, expected_end)
            # Saved 2025-12 dropped the stray 2026-01-01 boundary bar
            reloaded_dec = pd.read_parquet(dec_path)
            self.assertEqual(len(reloaded_dec), 2)
            # symbol_audit_state was left untouched
            self.assertEqual(state_repo.upsert_calls, 0)
            # 2025-10 was re-downloaded
            self.assertTrue((sym_dir / canonical_filename(2025, 10)).is_file())


class TestTransformerTargetMonths(unittest.TestCase):
    def test_only_transforms_targeted_months_and_reports_missing_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog_dir = root / "catalog"
            nov_path = root / "AAPL" / "1Min" / "2025-11.parquet"
            dec_path = root / "AAPL" / "1Min" / "2025-12.parquet"
            nov_path.parent.mkdir(parents=True)
            _make_month_bars_df("AAPL", 2025, 11).reset_index().to_parquet(
                nov_path, index=False
            )
            _make_month_bars_df("AAPL", 2025, 12).reset_index().to_parquet(
                dec_path, index=False
            )

            bar_repo = _FakeBarIndexRepo(
                [
                    BarIndexRecord(
                        symbol="AAPL",
                        timeframe="1Min",
                        year=2025,
                        month=11,
                        started_at=datetime.datetime(2025, 11, 1),
                        ended_at=datetime.datetime(2025, 12, 1),
                        file_path=str(nov_path),
                        is_checked=True,
                        is_audited=True,
                        audited_at=datetime.datetime(2026, 1, 5),
                    ),
                    BarIndexRecord(
                        symbol="AAPL",
                        timeframe="1Min",
                        year=2025,
                        month=12,
                        started_at=datetime.datetime(2025, 12, 1),
                        ended_at=datetime.datetime(2026, 1, 1),
                        file_path=str(dec_path),
                        is_checked=True,
                        is_audited=True,
                        audited_at=datetime.datetime(2026, 1, 5),
                    ),
                ]
            )
            nautilus_repo = _InMemoryNautilusStore()
            runner = CatalogTransformRunner(
                catalog_path=catalog_dir,
                venue="XNAS",
                bar_index_repo=bar_repo,
                nautilus_index_repo=nautilus_repo,
            )

            # Target 2025-12 (exists) and 2025-10 (missing audited bar_index row), NOT 2025-11
            summary = runner.transform_target_months(
                {"AAPL": [(2025, 10), (2025, 12)]},
                timeframe="1Min",
                max_workers=1,
            )

            self.assertEqual(summary.months_total, 2)
            self.assertEqual(summary.months_transformed, 1)
            self.assertEqual(summary.months_missing_raw, 1)
            self.assertEqual(summary.symbols_with_errors, 1)
            keys = set(nautilus_repo.records.keys())
            self.assertEqual(
                keys,
                {("AAPL", "AAPL.XNAS-1-MINUTE-LAST-EXTERNAL", 2025, 12)},
            )
            self.assertTrue(any("2025-10" in item for item in summary.failed_items))


class TestRepairOrchestratorAndCLI(unittest.TestCase):
    def test_group_and_spanning_detection(self) -> None:
        self.assertTrue(
            is_spanning_catalog_error(
                "Existing catalog file(s) span outside month window: foo.parquet"
            )
        )
        self.assertFalse(is_spanning_catalog_error("RuntimeError: bad parquet"))
        grouped = group_error_records(
            [
                _make_nautilus_error_record(symbol="AAPL", timeframe="1Min", venue="XNAS", year=2025, month=12),
                _make_nautilus_error_record(symbol="MSFT", timeframe="5Min", venue="XNAS", year=2025, month=11),
            ]
        )
        self.assertEqual(
            grouped,
            {
                ("1Min", "XNAS"): {"AAPL": {(2025, 12)}},
                ("5Min", "XNAS"): {"MSFT": {(2025, 11)}},
            },
        )

    def test_dry_run_skips_audit_and_transform(self) -> None:
        err_repo = _FakeErrorRepo(
            [
                _make_nautilus_error_record(
                    symbol="AAPL",
                    year=2026,
                    month=12,
                    error_message=(
                        "Existing catalog file(s) span outside month window: "
                        "2026-11-02T09-01-00-000000000Z_2026-12-01T00-01-00-000000000Z.parquet"
                    ),
                )
            ]
        )
        auditor = _FakeTargetedAuditor()
        created: list[_FakeTargetedTransformer] = []

        def _factory(venue: str) -> _FakeTargetedTransformer:
            t = _FakeTargetedTransformer(venue)
            created.append(t)
            return t

        summary = run_error_repair(
            dry_run=True,
            nautilus_index_repo=err_repo,
            auditor=auditor,
            transformer_factory=_factory,
        )
        self.assertTrue(summary.dry_run)
        self.assertEqual(summary.targeted_count, 2)
        self.assertEqual(summary.expanded_months, 1)
        self.assertEqual(summary.targeted_symbols, 1)
        self.assertEqual(summary.groups[0].expanded_months, 1)
        self.assertEqual(len(summary.spanning_catalog_items), 1)
        self.assertEqual(auditor.calls, [])
        self.assertEqual(created, [])

    def test_chains_audit_then_transform_per_group(self) -> None:
        err_repo = _FakeErrorRepo(
            [
                _make_nautilus_error_record(symbol="AAPL", timeframe="1Min", venue="XNAS", year=2025, month=12),
                _make_nautilus_error_record(symbol="MSFT", timeframe="5Min", venue="ARCX", year=2025, month=11),
            ]
        )
        auditor = _FakeTargetedAuditor(fail_symbols=[])
        created: list[_FakeTargetedTransformer] = []

        def _factory(venue: str) -> _FakeTargetedTransformer:
            failed = (
                ["MSFT 2025-11: Existing catalog file(s) span outside month window: z.parquet"]
                if venue == "ARCX"
                else []
            )
            t = _FakeTargetedTransformer(venue, failed_items=failed)
            created.append(t)
            return t

        summary = run_error_repair(
            nautilus_index_repo=err_repo,
            auditor=auditor,
            transformer_factory=_factory,
            max_workers=2,
        )
        self.assertEqual(summary.targeted_count, 2)
        self.assertEqual(len(auditor.calls), 2)
        self.assertEqual(len(created), 2)
        self.assertEqual(summary.transform_months_replaced, 1)
        self.assertEqual(summary.transform_months_failed, 1)
        self.assertEqual(len(summary.spanning_catalog_items), 1)
        self.assertEqual(len(summary.remaining_failed), 1)

    def test_cli_background_strips_bg_and_log_file(self) -> None:
        with patch("market_data.repair.launch_repair_background", return_value=4242) as mock_launch:
            rc = repair_main(
                [
                    "--timeframe",
                    "1Min",
                    "--limit",
                    "5",
                    "--bg",
                    "--log-file",
                    "logs/custom_repair.log",
                ]
            )
        self.assertEqual(rc, 0)
        mock_launch.assert_called_once()
        args, kwargs = mock_launch.call_args
        self.assertEqual(kwargs["extra_args"], ["--timeframe", "1Min", "--limit", "5"])
        self.assertEqual(kwargs["log_path"], Path("logs/custom_repair.log"))
        _ = args


class TestSpanningMonthExpansionAndSafeReplace(unittest.TestCase):
    def test_covered_months_and_parse_spanning_filenames(self) -> None:
        msg = (
            "Existing catalog file(s) span outside month window: "
            "2026-11-02T09-01-00-000000000Z_2026-12-01T00-01-00-000000000Z.parquet"
        )
        self.assertEqual(
            parse_spanning_filenames_from_error(msg),
            ["2026-11-02T09-01-00-000000000Z_2026-12-01T00-01-00-000000000Z.parquet"],
        )
        covered = catalog_file_covered_months(
            "2026-11-02T09-01-00-000000000Z_2026-12-01T00-01-00-000000000Z.parquet",
            datetime.timedelta(minutes=1),
        )
        self.assertEqual(covered, [(2026, 11), (2026, 12)])
        # Regular month-end close-shifted bar belongs strictly to 2026-11
        normal = catalog_file_covered_months(
            "2026-11-02T09-01-00-000000000Z_2026-12-01T00-00-00-000000000Z.parquet",
            datetime.timedelta(minutes=1),
        )
        self.assertEqual(normal, [(2026, 11)])

    def test_expand_skips_files_beyond_safe_month_bound(self) -> None:
        rec = _make_nautilus_error_record(
            symbol="AAPL",
            timeframe="1Min",
            venue="XNAS",
            year=2026,
            month=12,
            error_message=(
                "Existing catalog file(s) span outside month window: "
                "2026-08-01T09-01-00-000000000Z_2026-12-01T00-01-00-000000000Z.parquet"
            ),
        )
        grouped, expanded = expand_spanning_error_targets([rec], max_spanning_months=3)
        self.assertEqual(grouped[("1Min", "XNAS")]["AAPL"], {(2026, 12)})
        self.assertEqual(expanded, {})

    def test_end_to_end_spanning_repair_replaces_both_months(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog_dir = root / "catalog"
            sym_dir = root / "AAPL" / "1Min"
            sym_dir.mkdir(parents=True)

            # Old 2026-11 raw parquet includes leaked 2026-12-01 00:00:00Z bar
            nov_raw_with_leak = _make_month_bars_df(
                "AAPL", 2026, 11, open_price=120.0, include_next_month_boundary=True
            )
            nov_path = sym_dir / canonical_filename(2026, 11)
            nov_raw_with_leak.to_parquet(nov_path, engine="pyarrow", compression="snappy")

            dec_raw = _make_month_bars_df("AAPL", 2026, 12, open_price=130.0)
            dec_path = sym_dir / canonical_filename(2026, 12)
            dec_raw.to_parquet(dec_path, engine="pyarrow", compression="snappy")

            # Seed the exact spanning catalog file produced before 12e3859
            bar_type, _ = build_bar_type("AAPL", "XNAS", "1Min")
            bar_dir = CatalogDataTransformer(catalog_dir).bar_dir(bar_type)
            bar_dir.mkdir(parents=True, exist_ok=True)
            spanning_name = (
                "2026-11-02T09-01-00-000000000Z_2026-12-01T00-01-00-000000000Z.parquet"
            )
            spanning_file = bar_dir / spanning_name
            spanning_file.write_bytes(b"stale-spanning-placeholder")

            # Fake Alpaca client returns clean 2026-11 (no leaked bar) and 2026-12
            clean_nov = _make_month_bars_df("AAPL", 2026, 11, open_price=120.0)
            client = _TargetedFakeClient(
                {"AAPL": {(2026, 11): clean_nov, (2026, 12): dec_raw}}
            )
            bar_repo = _FakeBarIndexRepo(
                [
                    BarIndexRecord(
                        symbol="AAPL",
                        timeframe="1Min",
                        year=2026,
                        month=11,
                        started_at=datetime.datetime(2026, 11, 1),
                        ended_at=datetime.datetime(2026, 12, 1),
                        file_path=str(nov_path),
                        is_checked=True,
                        is_audited=True,
                        audited_at=datetime.datetime(2026, 12, 1),
                    ),
                    BarIndexRecord(
                        symbol="AAPL",
                        timeframe="1Min",
                        year=2026,
                        month=12,
                        started_at=datetime.datetime(2026, 12, 1),
                        ended_at=datetime.datetime(2027, 1, 1),
                        file_path=str(dec_path),
                        is_checked=True,
                        is_audited=True,
                        audited_at=datetime.datetime(2026, 12, 20),
                    ),
                ]
            )
            nautilus_store = _InMemoryNautilusStore()
            # 2026-11 previously healthy 'transformed', 2026-12 'failed' on spanning file
            nautilus_store.upsert(
                NautilusBarIndexRecord(
                    symbol="AAPL",
                    timeframe="1Min",
                    venue="XNAS",
                    bar_type=str(bar_type),
                    year=2026,
                    month=11,
                    status="transformed",
                    source_file_path=str(nov_path),
                    source_audited_at=datetime.datetime(2026, 12, 1),
                )
            )
            err_rec = _make_nautilus_error_record(
                symbol="AAPL",
                timeframe="1Min",
                venue="XNAS",
                year=2026,
                month=12,
                status="failed",
                error_message=(
                    f"Existing catalog file(s) span outside month window: {spanning_name}"
                ),
            )
            nautilus_store.upsert(err_rec)

            auditor = BarDataAuditor(
                client=client,  # type: ignore[arg-type]
                root_directory=root,
                asset_repository=_FakeAssetRepo(),  # type: ignore[arg-type]
                bar_index_repository=bar_repo,  # type: ignore[arg-type]
                audit_config=DataAuditConfig(max_workers=1),
                now_fn=lambda: datetime.datetime(
                    2026, 12, 29, 22, 0, tzinfo=datetime.timezone.utc
                ),
            )
            runner = CatalogTransformRunner(
                catalog_path=catalog_dir,
                venue="XNAS",
                bar_index_repo=bar_repo,
                nautilus_index_repo=nautilus_store,
            )

            summary = run_error_repair(
                nautilus_index_repo=_FakeErrorRepo([err_rec]),
                auditor=auditor,
                transformer_factory=lambda venue: runner,
                max_workers=1,
            )

            self.assertEqual(summary.targeted_count, 2)
            self.assertEqual(summary.expanded_months, 1)
            self.assertEqual(summary.audit_files_replaced, 1)
            self.assertEqual(summary.transform_months_transformed, 2)
            self.assertEqual(summary.transform_months_failed, 0)
            self.assertEqual(summary.remaining_failed, [])
            self.assertFalse(spanning_file.exists())
            self.assertEqual(
                nautilus_store.records[("AAPL", str(bar_type), 2026, 11)].status,
                "transformed",
            )
            self.assertEqual(
                nautilus_store.records[("AAPL", str(bar_type), 2026, 12)].status,
                "transformed",
            )
            # Raw 2026-11 had its leaked 2026-12-01 boundary bar stripped
            self.assertEqual(len(pd.read_parquet(nov_path)), 2)

    def test_spanning_file_kept_when_uncovered_or_missing_raw(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog_dir = root / "catalog"
            sym_dir = root / "AAPL" / "1Min"
            sym_dir.mkdir(parents=True)
            dec_path = sym_dir / canonical_filename(2026, 12)
            dec_df = _make_month_bars_df("AAPL", 2026, 12).reset_index()
            # Include a 2026-12-01 00:00:00Z bar (shifts to 00:01:00Z) so it overlaps
            # the spanning file's end timestamp 2026-12-01T00-01-00Z.
            dec_df.loc[0, "timestamp"] = pd.Timestamp(
                year=2026, month=12, day=1, hour=0, minute=0, tz="UTC"
            )
            dec_df.to_parquet(dec_path, index=False)

            bar_type, _ = build_bar_type("AAPL", "XNAS", "1Min")
            bar_dir = CatalogDataTransformer(catalog_dir).bar_dir(bar_type)
            bar_dir.mkdir(parents=True, exist_ok=True)
            spanning_name = (
                "2026-11-02T09-01-00-000000000Z_2026-12-01T00-01-00-000000000Z.parquet"
            )
            spanning_file = bar_dir / spanning_name
            spanning_file.write_bytes(b"must-not-delete")

            bar_repo = _FakeBarIndexRepo(
                [
                    BarIndexRecord(
                        symbol="AAPL",
                        timeframe="1Min",
                        year=2026,
                        month=12,
                        started_at=datetime.datetime(2026, 12, 1),
                        ended_at=datetime.datetime(2027, 1, 1),
                        file_path=str(dec_path),
                        is_checked=True,
                        is_audited=True,
                        audited_at=datetime.datetime(2026, 12, 20),
                    ),
                ]
            )
            nautilus_store = _InMemoryNautilusStore()
            runner = CatalogTransformRunner(
                catalog_path=catalog_dir,
                venue="XNAS",
                bar_index_repo=bar_repo,
                nautilus_index_repo=nautilus_store,
            )

            # Case 1: only 2026-12 targeted (2026-11 uncovered) -> must NOT delete
            res1 = runner.transform_target_months(
                {"AAPL": [(2026, 12)]}, timeframe="1Min", max_workers=1
            )
            self.assertEqual(res1.months_failed, 1)
            self.assertTrue(spanning_file.exists())

            # Case 2: both targeted, but 2026-11 has no audited raw file -> must NOT delete
            res2 = runner.transform_target_months(
                {"AAPL": [(2026, 11), (2026, 12)]}, timeframe="1Min", max_workers=1
            )
            self.assertEqual(res2.months_missing_raw, 1)
            self.assertEqual(res2.months_failed, 1)
            self.assertTrue(spanning_file.exists())
            _ = build_equity_instrument


class TestDataStatusRepairTrigger(unittest.TestCase):
    def test_build_repair_args(self) -> None:
        self.assertEqual(build_repair_args(timeframe="1Min"), ["--timeframe", "1Min"])
        self.assertEqual(build_repair_args(timeframe=""), [])
        self.assertEqual(build_repair_args(timeframe=None), [])

    def test_guards_and_duplicate_launch_prevention(self) -> None:
        state = RepairJobState()
        self.assertFalse(state.can_launch(error_count=0, db_live=True))
        self.assertFalse(state.can_launch(error_count=3, db_live=False))
        self.assertTrue(state.can_launch(error_count=3, db_live=True))

        launched_calls: list[tuple[list[str], Path]] = []

        def _fake_launch(extra_args: Sequence[str], log_path: Path) -> int:
            launched_calls.append((list(extra_args), log_path))
            return 9999

        ok, msg = state.launch(
            error_count=2,
            db_live=True,
            timeframe="1Min",
            log_path=Path("logs/repair_errors.log"),
            launch_fn=_fake_launch,
            pid_alive_fn=lambda pid: pid == 9999,
        )
        self.assertTrue(ok)
        self.assertIn("9999", msg)
        self.assertIn("logs/repair_errors.log", msg)
        self.assertEqual(launched_calls, [(["--timeframe", "1Min"], Path("logs/repair_errors.log"))])

        # Duplicate launch blocked while PID is alive
        self.assertFalse(state.can_launch(error_count=2, db_live=True, pid_alive_fn=lambda _: True))
        ok2, msg2 = state.launch(
            error_count=2,
            db_live=True,
            timeframe="1Min",
            launch_fn=_fake_launch,
            pid_alive_fn=lambda _: True,
        )
        self.assertFalse(ok2)
        self.assertIn("already running", msg2)
        self.assertEqual(len(launched_calls), 1)

        # Once PID exits, button can launch again and status prompts refresh
        self.assertTrue(state.can_launch(error_count=1, db_live=True, pid_alive_fn=lambda _: False))
        done_msg = state.status_message(pid_alive_fn=lambda _: False)
        self.assertIsNotNone(done_msg)
        assert done_msg is not None
        self.assertIn("Refresh", done_msg)

    def test_is_process_running_handles_invalid_and_missing_pid(self) -> None:
        self.assertFalse(is_process_running(None))
        self.assertFalse(is_process_running(0))
        self.assertFalse(is_process_running(-5))
        with patch("os.kill", side_effect=ProcessLookupError):
            self.assertFalse(is_process_running(123456))
        with (
            patch("os.kill", return_value=None),
            patch("subprocess.check_output", return_value="Z\n"),
        ):
            self.assertFalse(is_process_running(123456))
        with (
            patch("os.kill", return_value=None),
            patch("subprocess.check_output", return_value="S+\n"),
        ):
            self.assertTrue(is_process_running(123456))
        with (
            patch("os.kill", side_effect=PermissionError),
            patch("subprocess.check_output", return_value="R\n"),
        ):
            self.assertTrue(is_process_running(123456))

    def test_popen_handle_is_polled_and_reaped_on_exit(self) -> None:
        class _FakeProc:
            def __init__(self) -> None:
                self.pid = 7777
                self.poll_calls = 0
                self.returncode: int | None = None

            def poll(self) -> int | None:
                self.poll_calls += 1
                return self.returncode

        fake_proc = _FakeProc()
        state = RepairJobState()
        ok, msg = state.launch(
            error_count=3,
            db_live=True,
            timeframe="1Min",
            log_path=Path("logs/repair_errors.log"),
            popen_fn=lambda args, log_path: fake_proc,  # type: ignore[arg-type,return-value]
        )
        self.assertTrue(ok)
        self.assertIn("7777", msg)
        # Running while poll() returns None (even if os.kill/ps were not called)
        self.assertTrue(state.is_running(pid_alive_fn=lambda _: False))
        self.assertEqual(fake_proc.poll_calls, 1)
        # Once process exits, poll() reaps it and clears pid/_proc
        fake_proc.returncode = 0
        self.assertFalse(state.is_running(pid_alive_fn=lambda _: True))
        self.assertEqual(fake_proc.poll_calls, 2)
        self.assertIsNone(state.pid)
        done_msg = state.status_message()
        self.assertIsNotNone(done_msg)
        assert done_msg is not None
        self.assertIn("finished", done_msg)


if __name__ == "__main__":
    unittest.main()
