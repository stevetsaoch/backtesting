from __future__ import annotations

import datetime
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pandas as pd
import pyarrow.parquet as pq
from nautilus_trader.persistence.catalog import ParquetDataCatalog

from market_data.schemas import BarIndexRecord, NautilusBarIndexRecord
from market_data.transformer.runner import CatalogTransformRunner
from market_data.transformer.transformer import (
    CatalogDataTransformer,
    _bars_from_prepared_df,
    build_bar_type,
    build_equity_instrument,
    dt_to_epoch_ns,
    epoch_ns_to_naive_utc,
    parse_catalog_interval_ns,
    prepare_bars_df,
    resolve_bar_spec,
)


def _make_raw_bars(
    symbol: str,
    timestamps: list[tuple[int, int, int, int, int]],
    *,
    base_price: float = 100.0,
) -> pd.DataFrame:
    rows = []
    for i, (y, mo, d, h, mi) in enumerate(timestamps):
        px = base_price + i * 0.1234
        rows.append(
            {
                "symbol": symbol,
                "timestamp": pd.Timestamp(year=y, month=mo, day=d, hour=h, minute=mi),
                "open": px,
                "high": px + 1.0,
                "low": px - 0.5,
                "close": px + 0.25,
                "volume": float(1000 + i * 100),
                "trade_count": float(10 + i),
                "vwap": px + 0.1,
            }
        )
    return pd.DataFrame(rows)


def _write_raw_parquet(path: Path, df: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path, engine="pyarrow", compression="snappy", index=False)


def _make_bar_index_record(
    symbol: str,
    year: int,
    month: int,
    file_path: Path,
    *,
    timeframe: str = "1Min",
    audited_at: datetime.datetime | None = None,
) -> BarIndexRecord:
    start = datetime.datetime(year, month, 1)
    end = (
        datetime.datetime(year + 1, 1, 1)
        if month == 12
        else datetime.datetime(year, month + 1, 1)
    )
    return BarIndexRecord(
        symbol=symbol,
        timeframe=timeframe,
        year=year,
        month=month,
        started_at=start,
        ended_at=end,
        file_path=str(file_path),
        is_checked=True,
        checked_at=audited_at or datetime.datetime(2026, 12, 26, 10, 0, 0),
        is_audited=True,
        audited_at=audited_at or datetime.datetime(2026, 12, 26, 10, 0, 0),
    )


class _InMemoryRawBarIndexRepo:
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
        if symbols:
            sym_set = set(symbols)
            out = [r for r in out if r.symbol in sym_set]
        return sorted(out, key=lambda r: (r.symbol, r.year, r.month))


class _InMemoryNautilusBarIndexRepo:
    def __init__(self) -> None:
        self.records: dict[tuple[str, str, int, int], NautilusBarIndexRecord] = {}

    def get_by_symbol(
        self,
        symbol: str,
        bar_type: str,
    ) -> dict[tuple[int, int], NautilusBarIndexRecord]:
        return {
            (y, m): rec
            for (s, bt, y, m), rec in self.records.items()
            if s == symbol and bt == bar_type
        }

    def upsert(self, record: NautilusBarIndexRecord) -> None:
        self.records[(record.symbol, record.bar_type, record.year, record.month)] = record


class HelperFunctionsTest(unittest.TestCase):
    def test_resolve_bar_spec_and_invalid_units(self) -> None:
        self.assertEqual(resolve_bar_spec("1Min"), (1, "MINUTE", datetime.timedelta(minutes=1)))
        self.assertEqual(resolve_bar_spec("5Min"), (5, "MINUTE", datetime.timedelta(minutes=5)))
        self.assertEqual(resolve_bar_spec("1Hour"), (1, "HOUR", datetime.timedelta(hours=1)))
        self.assertEqual(resolve_bar_spec("1Day"), (1, "DAY", datetime.timedelta(days=1)))
        with self.assertRaises(ValueError):
            resolve_bar_spec("1Month")
        with self.assertRaises(ValueError):
            resolve_bar_spec("bad")

    def test_parse_catalog_interval_ns(self) -> None:
        fname = "2016-01-04T14-31-00-000000000Z_2016-01-29T21-32-00-000000000Z.parquet"
        parsed = parse_catalog_interval_ns(fname)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        s_ns, e_ns = parsed
        self.assertEqual(epoch_ns_to_naive_utc(s_ns), datetime.datetime(2016, 1, 4, 14, 31, 0))
        self.assertEqual(epoch_ns_to_naive_utc(e_ns), datetime.datetime(2016, 1, 29, 21, 32, 0))
        self.assertIsNone(parse_catalog_interval_ns("not_a_catalog_file.parquet"))

    def test_dt_ns_roundtrip(self) -> None:
        dt = datetime.datetime(2026, 9, 30, 20, 2, 0)
        self.assertEqual(epoch_ns_to_naive_utc(dt_to_epoch_ns(dt)), dt)


class CatalogTransformPipelineTest(unittest.TestCase):
    def test_transform_new_month_writes_equity_and_close_shifted_bars(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw_path = root / "raw" / "AAA" / "1Min" / "2026-09.parquet"
            raw_df = _make_raw_bars(
                "AAA",
                [
                    (2026, 9, 1, 13, 30),
                    (2026, 9, 1, 13, 31),
                    (2026, 9, 30, 20, 1),
                ],
            )
            _write_raw_parquet(raw_path, raw_df)

            catalog_path = root / "catalog"
            raw_repo = _InMemoryRawBarIndexRepo(
                [_make_bar_index_record("AAA", 2026, 9, raw_path)]
            )
            naut_repo = _InMemoryNautilusBarIndexRepo()

            runner = CatalogTransformRunner(
                catalog_path=catalog_path,
                venue="SIM",
                bar_index_repo=raw_repo,
                nautilus_index_repo=naut_repo,
            )
            summary = runner.run(timeframe="1Min", max_workers=1)

            self.assertEqual(summary.months_transformed, 1)
            self.assertEqual(summary.months_failed, 0)

            rec = naut_repo.records[("AAA", "AAA.SIM-1-MINUTE-LAST-EXTERNAL", 2026, 9)]
            self.assertEqual(rec.status, "transformed")
            self.assertEqual(rec.raw_bar_count, 3)
            self.assertEqual(rec.catalog_bar_count, 3)
            self.assertEqual(rec.raw_first_bar_at, datetime.datetime(2026, 9, 1, 13, 31, 0))
            self.assertEqual(rec.raw_last_bar_at, datetime.datetime(2026, 9, 30, 20, 2, 0))
            self.assertEqual(rec.catalog_first_bar_at, rec.raw_first_bar_at)
            self.assertEqual(rec.catalog_last_bar_at, rec.raw_last_bar_at)
            self.assertIsNotNone(rec.catalog_file_path)
            assert rec.catalog_file_path is not None
            self.assertTrue(Path(rec.catalog_file_path).is_file())

            # Verify ts_event == ts_init == close in written parquet
            tbl = pq.read_table(rec.catalog_file_path, columns=["ts_event", "ts_init"])
            self.assertEqual(tbl.num_rows, 3)
            self.assertEqual(tbl["ts_event"].to_pylist(), tbl["ts_init"].to_pylist())
            self.assertEqual(
                epoch_ns_to_naive_utc(tbl["ts_event"][0].as_py()),
                datetime.datetime(2026, 9, 1, 13, 31, 0),
            )
            self.assertEqual(
                epoch_ns_to_naive_utc(tbl["ts_event"][-1].as_py()),
                datetime.datetime(2026, 9, 30, 20, 2, 0),
            )

            # Verify equity written
            eq_files = list((catalog_path / "data" / "equity" / "AAA.SIM").glob("*.parquet"))
            self.assertEqual(len(eq_files), 1)

    def test_second_month_reuses_existing_equity_and_respects_source_audited_at(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p_sep = root / "raw" / "AAA" / "1Min" / "2026-09.parquet"
            p_oct = root / "raw" / "AAA" / "1Min" / "2026-10.parquet"
            _write_raw_parquet(p_sep, _make_raw_bars("AAA", [(2026, 9, 1, 13, 30)]))
            _write_raw_parquet(p_oct, _make_raw_bars("AAA", [(2026, 10, 1, 13, 30)]))

            t1 = datetime.datetime(2026, 12, 26, 10, 0, 0)
            t2 = datetime.datetime(2026, 12, 26, 12, 0, 0)
            catalog_path = root / "catalog"
            raw_repo = _InMemoryRawBarIndexRepo(
                [
                    _make_bar_index_record("AAA", 2026, 9, p_sep, audited_at=t1),
                    _make_bar_index_record("AAA", 2026, 10, p_oct, audited_at=t1),
                ]
            )
            naut_repo = _InMemoryNautilusBarIndexRepo()
            runner = CatalogTransformRunner(
                catalog_path=catalog_path,
                venue="SIM",
                bar_index_repo=raw_repo,
                nautilus_index_repo=naut_repo,
            )

            s1 = runner.run(timeframe="1Min", max_workers=1)
            self.assertEqual(s1.months_transformed, 2)
            eq_file = next((catalog_path / "data" / "equity" / "AAA.SIM").glob("*.parquet"))
            eq_mtime = eq_file.stat().st_mtime_ns

            # Second run with unchanged audited_at -> both skipped up-to-date
            s2 = runner.run(timeframe="1Min", max_workers=1)
            self.assertEqual(s2.months_skipped_up_to_date, 2)
            self.assertEqual(s2.months_transformed, 0)

            # Force run -> audits existing catalog directly, no rewrite
            bar_file_sep = Path(
                naut_repo.records[("AAA", "AAA.SIM-1-MINUTE-LAST-EXTERNAL", 2026, 9)].catalog_file_path  # type: ignore[arg-type]
            )
            sep_mtime = bar_file_sep.stat().st_mtime_ns
            s3 = runner.run(timeframe="1Min", max_workers=1, force=True)
            self.assertEqual(s3.months_audited_match, 2)
            self.assertEqual(bar_file_sep.stat().st_mtime_ns, sep_mtime)
            self.assertEqual(eq_file.stat().st_mtime_ns, eq_mtime)

            # Re-audit Sep raw (newer audited_at) -> triggers automatic re-audit without --force
            raw_repo._records[0] = _make_bar_index_record("AAA", 2026, 9, p_sep, audited_at=t2)
            s4 = runner.run(timeframe="1Min", max_workers=1)
            self.assertEqual(s4.months_audited_match, 1)
            self.assertEqual(s4.months_skipped_up_to_date, 1)

    def test_existing_mismatched_bar_count_replaces_old_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog_path = root / "catalog"
            bar_type, bar_step = build_bar_type("AAA", "SIM", "1Min")
            instrument = build_equity_instrument("AAA", "SIM")

            # Seed partial catalog (2 bars, simulating Oct 5 partial month)
            partial_df = _make_raw_bars(
                "AAA", [(2026, 9, 1, 13, 30), (2026, 9, 1, 13, 31)]
            )
            CatalogDataTransformer(catalog_path).transfer(partial_df, bar_type, instrument)
            bar_dir = catalog_path / "data" / "bar" / str(bar_type)
            old_files = list(bar_dir.glob("*.parquet"))
            self.assertEqual(len(old_files), 1)
            old_file = old_files[0]

            # Full audited raw month (3 bars extending to Sep 30)
            raw_path = root / "raw" / "AAA" / "1Min" / "2026-09.parquet"
            full_df = _make_raw_bars(
                "AAA",
                [
                    (2026, 9, 1, 13, 30),
                    (2026, 9, 1, 13, 31),
                    (2026, 9, 30, 20, 1),
                ],
            )
            _write_raw_parquet(raw_path, full_df)

            raw_repo = _InMemoryRawBarIndexRepo(
                [_make_bar_index_record("AAA", 2026, 9, raw_path)]
            )
            naut_repo = _InMemoryNautilusBarIndexRepo()
            runner = CatalogTransformRunner(
                catalog_path=catalog_path,
                venue="SIM",
                bar_index_repo=raw_repo,
                nautilus_index_repo=naut_repo,
            )
            summary = runner.run(timeframe="1Min", max_workers=1)
            self.assertEqual(summary.months_replaced, 1)
            self.assertEqual(summary.months_failed, 0)

            # Old partial file removed, single new full file exists
            self.assertFalse(old_file.exists())
            new_files = list(bar_dir.glob("*.parquet"))
            self.assertEqual(len(new_files), 1)
            self.assertEqual(pq.ParquetFile(new_files[0]).metadata.num_rows, 3)

            rec = naut_repo.records[("AAA", str(bar_type), 2026, 9)]
            self.assertEqual(rec.status, "replaced")
            self.assertEqual(rec.raw_bar_count, 3)
            self.assertEqual(rec.catalog_bar_count, 3)
            self.assertEqual(rec.catalog_first_bar_at, rec.raw_first_bar_at)
            self.assertEqual(rec.catalog_last_bar_at, rec.raw_last_bar_at)
            self.assertIsNotNone(rec.mismatch_reason)
            assert rec.mismatch_reason is not None
            self.assertIn("bar_count mismatch", rec.mismatch_reason)
            self.assertIn("last_bar_at mismatch", rec.mismatch_reason)

    def test_existing_mismatched_dry_run_reports_pre_replacement_stats(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog_path = root / "catalog"
            bar_type, bar_step = build_bar_type("AAA", "SIM", "1Min")
            instrument = build_equity_instrument("AAA", "SIM")

            partial_df = _make_raw_bars(
                "AAA", [(2026, 9, 1, 13, 30), (2026, 9, 1, 13, 31)]
            )
            CatalogDataTransformer(catalog_path).transfer(partial_df, bar_type, instrument)

            full_df = _make_raw_bars(
                "AAA",
                [
                    (2026, 9, 1, 13, 30),
                    (2026, 9, 1, 13, 31),
                    (2026, 9, 30, 20, 1),
                ],
            )
            outcome = CatalogDataTransformer(catalog_path).transform_and_audit_month(
                full_df,
                year=2026,
                month=9,
                bar_type=bar_type,
                instrument=instrument,
                bar_step=bar_step,
                dry_run=True,
            )
            self.assertEqual(outcome.status, "replaced")
            self.assertEqual(outcome.raw_bar_count, 3)
            self.assertEqual(outcome.catalog_bar_count, 2)
            self.assertEqual(
                outcome.catalog_last_bar_at, datetime.datetime(2026, 9, 1, 13, 32, 0)
            )
            self.assertEqual(
                outcome.raw_last_bar_at, datetime.datetime(2026, 9, 30, 20, 2, 0)
            )
            self.assertIn("bar_count mismatch", outcome.mismatch_reason or "")
            self.assertIn("last_bar_at mismatch", outcome.mismatch_reason or "")

    def test_existing_mismatched_timestamp_same_count_replaces_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog_path = root / "catalog"
            bar_type, _ = build_bar_type("AAA", "SIM", "1Min")
            instrument = build_equity_instrument("AAA", "SIM")

            # Catalog has 2 bars ending at 13:32
            old_df = _make_raw_bars("AAA", [(2026, 9, 1, 13, 30), (2026, 9, 1, 13, 31)])
            CatalogDataTransformer(catalog_path).transfer(old_df, bar_type, instrument)

            # Raw has 2 bars ending at 13:35 (same count, different last timestamp)
            raw_path = root / "raw" / "AAA" / "1Min" / "2026-09.parquet"
            new_df = _make_raw_bars("AAA", [(2026, 9, 1, 13, 30), (2026, 9, 1, 13, 34)])
            _write_raw_parquet(raw_path, new_df)

            raw_repo = _InMemoryRawBarIndexRepo(
                [_make_bar_index_record("AAA", 2026, 9, raw_path)]
            )
            naut_repo = _InMemoryNautilusBarIndexRepo()
            summary = CatalogTransformRunner(
                catalog_path=catalog_path,
                venue="SIM",
                bar_index_repo=raw_repo,
                nautilus_index_repo=naut_repo,
            ).run(timeframe="1Min", max_workers=1)

            self.assertEqual(summary.months_replaced, 1)
            rec = naut_repo.records[("AAA", str(bar_type), 2026, 9)]
            self.assertEqual(rec.catalog_bar_count, 2)
            self.assertEqual(rec.catalog_first_bar_at, rec.raw_first_bar_at)
            self.assertEqual(rec.catalog_last_bar_at, rec.raw_last_bar_at)
            self.assertIn("last_bar_at mismatch", rec.mismatch_reason or "")
            assert rec.catalog_file_path is not None
            self.assertIn("13-35-00", Path(rec.catalog_file_path).name)

    def test_cross_month_spanning_file_fails_safely_without_deleting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog_path = root / "catalog"
            bar_type, _ = build_bar_type("AAA", "SIM", "1Min")
            instrument = build_equity_instrument("AAA", "SIM")

            # Write a single file spanning Jan 2026 through Feb 2026
            spanning_df = _make_raw_bars(
                "AAA", [(2026, 1, 31, 20, 0), (2026, 2, 2, 14, 30)]
            )
            bars_df = prepare_bars_df(spanning_df, datetime.timedelta(minutes=1))
            catalog = ParquetDataCatalog(catalog_path)
            catalog.write_data([instrument])
            catalog.write_data(_bars_from_prepared_df(bars_df, bar_type, instrument))

            bar_dir = catalog_path / "data" / "bar" / str(bar_type)
            spanning_file = next(bar_dir.glob("*.parquet"))

            # Transform Jan only -> must refuse to delete spanning file
            raw_path = root / "raw" / "AAA" / "1Min" / "2026-01.parquet"
            _write_raw_parquet(raw_path, _make_raw_bars("AAA", [(2026, 1, 31, 20, 0)]))

            raw_repo = _InMemoryRawBarIndexRepo(
                [_make_bar_index_record("AAA", 2026, 1, raw_path)]
            )
            naut_repo = _InMemoryNautilusBarIndexRepo()
            summary = CatalogTransformRunner(
                catalog_path=catalog_path,
                venue="SIM",
                bar_index_repo=raw_repo,
                nautilus_index_repo=naut_repo,
            ).run(timeframe="1Min", max_workers=1)

            self.assertEqual(summary.months_failed, 1)
            self.assertTrue(spanning_file.exists())
            rec = naut_repo.records[("AAA", str(bar_type), 2026, 1)]
            self.assertEqual(rec.status, "failed")
            self.assertIn("span outside month window", rec.error_message or "")

    def test_dry_run_makes_no_disk_or_repo_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog_path = root / "catalog"
            raw_path = root / "raw" / "AAA" / "1Min" / "2026-09.parquet"
            _write_raw_parquet(raw_path, _make_raw_bars("AAA", [(2026, 9, 1, 13, 30)]))

            raw_repo = _InMemoryRawBarIndexRepo(
                [_make_bar_index_record("AAA", 2026, 9, raw_path)]
            )
            naut_repo = _InMemoryNautilusBarIndexRepo()
            summary = CatalogTransformRunner(
                catalog_path=catalog_path,
                venue="SIM",
                bar_index_repo=raw_repo,
                nautilus_index_repo=naut_repo,
            ).run(timeframe="1Min", max_workers=1, dry_run=True)

            self.assertTrue(summary.dry_run)
            self.assertEqual(summary.months_transformed, 1)
            self.assertFalse(catalog_path.exists())
            self.assertEqual(len(naut_repo.records), 0)

    def test_missing_empty_duplicate_and_dotted_symbols_with_workers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog_path = root / "catalog"

            p_dotted = root / "raw" / "AAC.U" / "1Min" / "2026-09.parquet"
            _write_raw_parquet(p_dotted, _make_raw_bars("AAC.U", [(2026, 9, 1, 13, 30)]))

            p_missing = root / "raw" / "MISS" / "1Min" / "2026-09.parquet"

            p_empty = root / "raw" / "EMP" / "1Min" / "2026-09.parquet"
            _write_raw_parquet(p_empty, pd.DataFrame())

            p_dup = root / "raw" / "DUP" / "1Min" / "2026-09.parquet"
            _write_raw_parquet(
                p_dup,
                _make_raw_bars("DUP", [(2026, 9, 1, 13, 30), (2026, 9, 1, 13, 30)]),
            )

            raw_repo = _InMemoryRawBarIndexRepo(
                [
                    _make_bar_index_record("AAC.U", 2026, 9, p_dotted),
                    _make_bar_index_record("MISS", 2026, 9, p_missing),
                    _make_bar_index_record("EMP", 2026, 9, p_empty),
                    _make_bar_index_record("DUP", 2026, 9, p_dup),
                ]
            )
            naut_repo = _InMemoryNautilusBarIndexRepo()
            summary = CatalogTransformRunner(
                catalog_path=catalog_path,
                venue="SIM",
                bar_index_repo=raw_repo,
                nautilus_index_repo=naut_repo,
            ).run(timeframe="1Min", max_workers=2)

            self.assertEqual(summary.months_transformed, 1)
            self.assertEqual(summary.months_missing_raw, 1)
            self.assertEqual(summary.months_skipped_empty, 1)
            self.assertEqual(summary.months_failed, 1)
            self.assertEqual(
                naut_repo.records[("AAC.U", "AAC.U.SIM-1-MINUTE-LAST-EXTERNAL", 2026, 9)].status,
                "transformed",
            )
            self.assertEqual(
                naut_repo.records[("MISS", "MISS.SIM-1-MINUTE-LAST-EXTERNAL", 2026, 9)].status,
                "missing_raw",
            )
            self.assertEqual(
                naut_repo.records[("EMP", "EMP.SIM-1-MINUTE-LAST-EXTERNAL", 2026, 9)].status,
                "skipped_empty",
            )
            self.assertEqual(
                naut_repo.records[("DUP", "DUP.SIM-1-MINUTE-LAST-EXTERNAL", 2026, 9)].status,
                "failed",
            )
            self.assertIn(
                "duplicate timestamp",
                naut_repo.records[("DUP", "DUP.SIM-1-MINUTE-LAST-EXTERNAL", 2026, 9)].error_message
                or "",
            )

    def test_midnight_rollover_boundary_stays_disjoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog_path = root / "catalog"
            p_jan = root / "raw" / "AAA" / "1Min" / "2026-01.parquet"
            p_feb = root / "raw" / "AAA" / "1Min" / "2026-02.parquet"
            # Jan 23:59 raw closes at Feb 1 00:00; Feb 00:00 raw closes at Feb 1 00:01
            _write_raw_parquet(p_jan, _make_raw_bars("AAA", [(2026, 1, 31, 23, 59)]))
            _write_raw_parquet(p_feb, _make_raw_bars("AAA", [(2026, 2, 1, 0, 0)]))

            raw_repo = _InMemoryRawBarIndexRepo(
                [
                    _make_bar_index_record("AAA", 2026, 1, p_jan),
                    _make_bar_index_record("AAA", 2026, 2, p_feb),
                ]
            )
            naut_repo = _InMemoryNautilusBarIndexRepo()
            runner = CatalogTransformRunner(
                catalog_path=catalog_path,
                venue="SIM",
                bar_index_repo=raw_repo,
                nautilus_index_repo=naut_repo,
            )
            s1 = runner.run(timeframe="1Min", max_workers=1)
            self.assertEqual(s1.months_transformed, 2)
            self.assertEqual(s1.months_failed, 0)

            s2 = runner.run(timeframe="1Min", max_workers=1, force=True)
            self.assertEqual(s2.months_audited_match, 2)
            self.assertEqual(s2.months_failed, 0)

    def test_stray_month_end_bar_dropped_without_colliding_with_next_month(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog_path = root / "catalog"
            p_dec = root / "raw" / "AAA" / "1Min" / "2025-12.parquet"
            p_jan = root / "raw" / "AAA" / "1Min" / "2026-01.parquet"

            # Seed 2026-01 catalog first (open 2026-01-01 00:00 -> close 2026-01-01 00:01)
            jan_df = _make_raw_bars("AAA", [(2026, 1, 1, 0, 0)])
            _write_raw_parquet(p_jan, jan_df)
            bar_type, _ = build_bar_type("AAA", "SIM", "1Min")
            instrument = build_equity_instrument("AAA", "SIM")
            CatalogDataTransformer(catalog_path).transfer(jan_df, bar_type, instrument)

            # 2025-12 raw has valid 2025-12-31 23:59 bar plus stray boundary bars
            _write_raw_parquet(
                p_dec,
                _make_raw_bars(
                    "AAA",
                    [
                        (2025, 11, 30, 23, 59),
                        (2025, 12, 31, 23, 59),
                        (2026, 1, 1, 0, 0),
                    ],
                ),
            )

            raw_repo = _InMemoryRawBarIndexRepo(
                [
                    _make_bar_index_record("AAA", 2025, 12, p_dec),
                    _make_bar_index_record("AAA", 2026, 1, p_jan),
                ]
            )
            naut_repo = _InMemoryNautilusBarIndexRepo()
            runner = CatalogTransformRunner(
                catalog_path=catalog_path,
                venue="SIM",
                bar_index_repo=raw_repo,
                nautilus_index_repo=naut_repo,
            )

            summary = runner.run(timeframe="1Min", max_workers=1)
            self.assertEqual(summary.months_transformed, 1)
            self.assertEqual(summary.months_audited_match, 1)
            self.assertEqual(summary.months_failed, 0)

            dec_rec = naut_repo.records[("AAA", str(bar_type), 2025, 12)]
            jan_rec = naut_repo.records[("AAA", str(bar_type), 2026, 1)]
            self.assertEqual(dec_rec.status, "transformed")
            self.assertEqual(dec_rec.raw_bar_count, 1)
            self.assertEqual(dec_rec.raw_first_bar_at, datetime.datetime(2026, 1, 1, 0, 0, 0))
            self.assertEqual(dec_rec.raw_last_bar_at, datetime.datetime(2026, 1, 1, 0, 0, 0))
            self.assertEqual(jan_rec.status, "audited_match")
            self.assertEqual(jan_rec.raw_bar_count, 1)
            self.assertEqual(jan_rec.raw_first_bar_at, datetime.datetime(2026, 1, 1, 0, 1, 0))

    def test_only_out_of_window_bars_returns_skipped_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog_path = root / "catalog"
            bar_type, bar_step = build_bar_type("AAA", "SIM", "1Min")
            instrument = build_equity_instrument("AAA", "SIM")

            stray_only = _make_raw_bars("AAA", [(2026, 1, 1, 0, 0)])
            outcome = CatalogDataTransformer(catalog_path).transform_and_audit_month(
                stray_only,
                year=2025,
                month=12,
                bar_type=bar_type,
                instrument=instrument,
                bar_step=bar_step,
            )
            self.assertEqual(outcome.status, "skipped_empty")
            self.assertEqual(outcome.raw_bar_count, 0)


if __name__ == "__main__":
    unittest.main()
