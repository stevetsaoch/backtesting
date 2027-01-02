"""Unit tests for the /data (Assets & Data File Status) page and shared UI polish."""

from __future__ import annotations

import datetime
import tempfile
import unittest
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from gui.components.nav import VIEWER_SHARED_CSS
from gui.components.ui_helpers import FONT_MONO, FONT_SANS
from gui.data_status.loader import (
    build_offline_disk_snapshot,
    build_snapshot_from_records,
    build_symbol_month_matrix,
    derive_raw_audit_status,
    derive_transform_sync_status,
    load_data_status_snapshot,
    load_symbol_status_files,
    query_assets_page,
    query_catalog_files_page,
    query_raw_files_page,
    verify_paths_on_disk,
    verify_symbol_disk_status,
)
from gui.data_status.state import (
    DataStatusState,
    assets_to_table_dicts,
    catalog_files_to_table_dicts,
    format_page_range,
    raw_files_to_table_dicts,
)
from gui.models import AssetStatusRow, DataStatusSnapshot
from gui.settings import GuiPostgresSettings, GuiSettings, load_settings


class _FakeResult:
    def __init__(self, rows: list[dict[str, object]]) -> None:
        self._rows = rows

    def fetchall(self) -> list[dict[str, object]]:
        return self._rows

    def fetchone(self) -> dict[str, object] | None:
        return self._rows[0] if self._rows else None


class _FakeConnection:
    def __init__(self, responses: list[list[dict[str, object]]]) -> None:
        self._responses = list(responses)
        self.queries: list[str] = []

    def __enter__(self) -> _FakeConnection:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    def execute(self, query: Any, params: object = None) -> _FakeResult:
        _ = params
        if hasattr(query, "as_string"):
            self.queries.append(query.as_string(None))
        else:
            self.queries.append(str(query))
        return _FakeResult(self._responses.pop(0) if self._responses else [])


class TestSharedThemePolish(unittest.TestCase):
    def test_precision_observatory_tokens_present(self) -> None:
        for token in (
            "IBM Plex Sans",
            "JetBrains Mono",
            "-webkit-font-smoothing: antialiased",
            "tabular-nums",
            "text-wrap: balance",
            "text-wrap: pretty",
            "--shadow-ring",
            ".hit-expand",
            "scale: 0.96",
            "@keyframes panelEnter",
            ".btn-icon-left",
        ):
            self.assertIn(token, VIEWER_SHARED_CSS)
        self.assertNotIn("transition: all", VIEWER_SHARED_CSS)
        self.assertNotIn("will-change: all", VIEWER_SHARED_CSS)
        self.assertIn("IBM Plex Sans", FONT_SANS)
        self.assertIn("JetBrains Mono", FONT_MONO)


class TestDataStatusSettingsAndDTOs(unittest.TestCase):
    def test_load_settings_parses_postgres_and_raw_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.toml"
            cfg.write_text(
                '[market-data]\n'
                'root_directory = "/tmp/raw_bars"\n'
                '[database.postgres]\n'
                'host = "127.0.0.1"\n'
                'port = 5433\n'
                'username = "reader"\n'
                'password = "secret"\n'
                'database = "backtesting"\n'
            )
            s = load_settings(env_path=cfg)
            self.assertEqual(s.raw_data_dir, Path("/tmp/raw_bars"))
            self.assertIsNotNone(s.postgres)
            assert s.postgres is not None
            self.assertEqual(s.postgres.port, 5433)
            self.assertEqual(s.postgres.username, "reader")
            self.assertEqual(s.postgres.connect_timeout_s, 2)

    def test_dto_frozen_and_forbids_extra(self) -> None:
        row = AssetStatusRow(symbol="AAPL", timeframe="1Min")
        with self.assertRaises(ValidationError):
            row.symbol = "MSFT"  # type: ignore[misc]
        with self.assertRaises(ValidationError):
            AssetStatusRow.model_validate(
                {"symbol": "AAPL", "timeframe": "1Min", "unexpected": 1}
            )


class TestStatusDerivationAndSnapshot(unittest.TestCase):
    def test_derive_raw_audit_status(self) -> None:
        self.assertEqual(derive_raw_audit_status(False, False), "unknown")
        self.assertEqual(derive_raw_audit_status(True, False), "checked_only")
        self.assertEqual(derive_raw_audit_status(True, True), "audited")
        self.assertEqual(derive_raw_audit_status(False, True), "audited")

    def test_derive_transform_sync_status(self) -> None:
        t1 = datetime.datetime(2026, 1, 10, 12, 0)
        t2 = datetime.datetime(2026, 1, 12, 12, 0)
        self.assertEqual(
            derive_transform_sync_status(
                is_audited=False,
                raw_audited_at=None,
                catalog_status=None,
                source_audited_at=None,
            ),
            "pending_audit",
        )
        self.assertEqual(
            derive_transform_sync_status(
                is_audited=True,
                raw_audited_at=t1,
                catalog_status=None,
                source_audited_at=None,
            ),
            "not_transformed",
        )
        self.assertEqual(
            derive_transform_sync_status(
                is_audited=True,
                raw_audited_at=t1,
                catalog_status="transformed",
                source_audited_at=t2,
            ),
            "up_to_date",
        )
        self.assertEqual(
            derive_transform_sync_status(
                is_audited=True,
                raw_audited_at=t2,
                catalog_status="audited_match",
                source_audited_at=t1,
            ),
            "stale",
        )
        self.assertEqual(
            derive_transform_sync_status(
                is_audited=True,
                raw_audited_at=t2,
                catalog_status="failed",
                source_audited_at=t1,
            ),
            "failed",
        )
        self.assertEqual(
            derive_transform_sync_status(
                is_audited=True,
                raw_audited_at=t2,
                catalog_status="missing_raw",
                source_audited_at=t1,
            ),
            "missing_raw",
        )
        self.assertEqual(
            derive_transform_sync_status(
                is_audited=True,
                raw_audited_at=t2,
                catalog_status="skipped_empty",
                source_audited_at=t1,
            ),
            "skipped_empty",
        )

    def _sample_snapshot(self) -> DataStatusSnapshot:
        t_old = datetime.datetime(2026, 2, 1, 10, 0)
        t_new = datetime.datetime(2026, 2, 5, 10, 0)
        return build_snapshot_from_records(
            timeframe="1Min",
            asset_rows=[
                {
                    "id": "uuid-1",
                    "symbol": "AAPL",
                    "name": "Apple Inc.",
                    "exchange": "NASDAQ",
                    "asset_class": "us_equity",
                    "status": "active",
                },
                {
                    "id": "uuid-2",
                    "symbol": "OLDCO",
                    "name": "Old Corp",
                    "exchange": "NYSE",
                    "asset_class": "us_equity",
                    "status": "inactive",
                },
            ],
            audit_state_rows=[
                {
                    "symbol": "AAPL",
                    "timeframe": "1Min",
                    "last_checked_at": t_new,
                    "last_audited_at": t_new,
                    "has_no_data": False,
                    "is_inactive_complete": False,
                },
                {
                    "symbol": "OLDCO",
                    "timeframe": "1Min",
                    "last_checked_at": t_old,
                    "last_audited_at": None,
                    "has_no_data": True,
                    "is_inactive_complete": True,
                },
            ],
            bar_index_rows=[
                {
                    "symbol": "AAPL",
                    "timeframe": "1Min",
                    "year": 2026,
                    "month": 1,
                    "file_path": "/raw/AAPL/1Min/2026-01.parquet",
                    "is_checked": True,
                    "checked_at": t_old,
                    "is_audited": True,
                    "audited_at": t_old,
                },
                {
                    "symbol": "AAPL",
                    "timeframe": "1Min",
                    "year": 2026,
                    "month": 2,
                    "file_path": "/raw/AAPL/1Min/2026-02.parquet",
                    "is_checked": True,
                    "checked_at": t_new,
                    "is_audited": True,
                    "audited_at": t_new,
                },
                {
                    "symbol": "AAPL",
                    "timeframe": "1Min",
                    "year": 2026,
                    "month": 3,
                    "file_path": "/raw/AAPL/1Min/2026-03.parquet",
                    "is_checked": True,
                    "checked_at": t_new,
                    "is_audited": False,
                    "audited_at": None,
                },
            ],
            nautilus_rows=[
                {
                    "symbol": "AAPL",
                    "timeframe": "1Min",
                    "venue": "SIM",
                    "bar_type": "AAPL.SIM-1-MINUTE-LAST-EXTERNAL",
                    "year": 2026,
                    "month": 1,
                    "status": "audited_match",
                    "source_file_path": "/raw/AAPL/1Min/2026-01.parquet",
                    "source_audited_at": t_old,
                    "catalog_file_path": "/cat/2026-01.parquet",
                    "raw_bar_count": 100,
                    "raw_first_bar_at": t_old,
                    "raw_last_bar_at": t_old,
                    "catalog_bar_count": 100,
                    "catalog_first_bar_at": t_old,
                    "catalog_last_bar_at": t_old,
                    "mismatch_reason": None,
                    "error_message": None,
                    "audited_at": t_old,
                    "transformed_at": t_old,
                    "updated_at": t_old,
                },
                {
                    "symbol": "AAPL",
                    "timeframe": "1Min",
                    "venue": "SIM",
                    "bar_type": "AAPL.SIM-1-MINUTE-LAST-EXTERNAL",
                    "year": 2026,
                    "month": 2,
                    "status": "failed",
                    "source_file_path": "/raw/AAPL/1Min/2026-02.parquet",
                    "source_audited_at": t_old,
                    "catalog_file_path": None,
                    "raw_bar_count": 100,
                    "raw_first_bar_at": t_old,
                    "raw_last_bar_at": t_old,
                    "catalog_bar_count": 98,
                    "catalog_first_bar_at": t_old,
                    "catalog_last_bar_at": t_new,
                    "mismatch_reason": "bar_count mismatch",
                    "error_message": "boom",
                    "audited_at": t_old,
                    "transformed_at": None,
                    "updated_at": t_old,
                },
            ],
            available_timeframes=["1Min"],
        )

    def test_snapshot_rollups_and_filters(self) -> None:
        snap = self._sample_snapshot()
        self.assertEqual(snap.source, "postgres_live")
        self.assertEqual(snap.summary.total_assets, 2)
        self.assertEqual(snap.summary.active_assets, 1)
        self.assertEqual(snap.summary.inactive_assets, 1)
        self.assertEqual(snap.summary.raw_total_files, 3)
        self.assertEqual(snap.summary.raw_audited_files, 2)
        self.assertEqual(snap.summary.raw_checked_only_files, 1)
        self.assertEqual(snap.summary.catalog_verified_files, 1)
        self.assertEqual(snap.summary.error_files, 1)

        state = DataStatusState(GuiSettings())
        state.snapshot = snap

        state.selected_exchanges = ["NASDAQ"]
        self.assertEqual([a.symbol for a in state.filtered_assets()], ["AAPL"])
        state.selected_exchanges = []

        state.selected_asset_status = "inactive"
        self.assertEqual([a.symbol for a in state.filtered_assets()], ["OLDCO"])
        state.selected_asset_status = None

        state.raw_audit_filter = "checked_only"
        self.assertEqual([r.ym_label for r in state.filtered_raw_files()], ["2026-03"])
        state.raw_audit_filter = None

        state.raw_transform_filter = "failed"
        self.assertEqual([r.ym_label for r in state.filtered_raw_files()], ["2026-02"])
        state.raw_transform_filter = None

        state.catalog_mismatch_only = True
        cat_filtered = state.filtered_catalog_files()
        self.assertEqual([c.ym_label for c in cat_filtered], ["2026-02"])
        self.assertEqual(cat_filtered[0].bar_count_delta, -2)
        self.assertIs(cat_filtered[0].timestamps_match, False)

        # Table dict serializers
        self.assertEqual(len(assets_to_table_dicts(snap.assets)), 2)
        self.assertEqual(len(raw_files_to_table_dicts(snap.raw_files)), 3)
        self.assertEqual(len(catalog_files_to_table_dicts(snap.catalog_files)), 2)

        # Matrix helper
        matrix = build_symbol_month_matrix("AAPL", "1Min", snap.raw_files, snap.catalog_files)
        self.assertEqual([m.ym_label for m in matrix], ["2026-03", "2026-02", "2026-01"])

    def test_replaced_rows_exclude_historical_mismatch_from_issue_and_filter(self) -> None:
        t_old = datetime.datetime(2026, 2, 1, 10, 0)
        t_new = datetime.datetime(2026, 2, 5, 10, 0)
        snap = build_snapshot_from_records(
            timeframe="1Min",
            asset_rows=[
                {
                    "id": "uuid-1",
                    "symbol": "AAPL",
                    "name": "Apple Inc.",
                    "exchange": "NASDAQ",
                    "asset_class": "us_equity",
                    "status": "active",
                }
            ],
            audit_state_rows=[],
            bar_index_rows=[
                {
                    "symbol": "AAPL",
                    "timeframe": "1Min",
                    "year": 2026,
                    "month": 1,
                    "file_path": "/raw/AAPL/1Min/2026-01.parquet",
                    "is_checked": True,
                    "checked_at": t_new,
                    "is_audited": True,
                    "audited_at": t_new,
                },
                {
                    "symbol": "AAPL",
                    "timeframe": "1Min",
                    "year": 2026,
                    "month": 2,
                    "file_path": "/raw/AAPL/1Min/2026-02.parquet",
                    "is_checked": True,
                    "checked_at": t_new,
                    "is_audited": True,
                    "audited_at": t_new,
                },
            ],
            nautilus_rows=[
                {
                    "symbol": "AAPL",
                    "timeframe": "1Min",
                    "venue": "SIM",
                    "bar_type": "AAPL.SIM-1-MINUTE-LAST-EXTERNAL",
                    "year": 2026,
                    "month": 1,
                    "status": "replaced",
                    "source_file_path": "/raw/AAPL/1Min/2026-01.parquet",
                    "source_audited_at": t_new,
                    "catalog_file_path": "/cat/2026-01.parquet",
                    "raw_bar_count": 500,
                    "raw_first_bar_at": t_old,
                    "raw_last_bar_at": t_new,
                    "catalog_bar_count": 500,
                    "catalog_first_bar_at": t_old,
                    "catalog_last_bar_at": t_new,
                    "mismatch_reason": "bar_count mismatch: raw=500 vs catalog=455",
                    "error_message": None,
                    "audited_at": t_new,
                    "transformed_at": t_new,
                    "updated_at": t_new,
                },
                {
                    "symbol": "AAPL",
                    "timeframe": "1Min",
                    "venue": "SIM",
                    "bar_type": "AAPL.SIM-1-MINUTE-LAST-EXTERNAL",
                    "year": 2026,
                    "month": 2,
                    "status": "replaced",
                    "source_file_path": "/raw/AAPL/1Min/2026-02.parquet",
                    "source_audited_at": t_new,
                    "catalog_file_path": "/cat/2026-02.parquet",
                    "raw_bar_count": 500,
                    "raw_first_bar_at": t_old,
                    "raw_last_bar_at": t_new,
                    "catalog_bar_count": 500,
                    "catalog_first_bar_at": t_old,
                    "catalog_last_bar_at": t_new,
                    "mismatch_reason": "bar_count mismatch: raw=500 vs catalog=455",
                    "error_message": "post-replace check failed",
                    "audited_at": t_new,
                    "transformed_at": t_new,
                    "updated_at": t_new,
                },
            ],
        )

        # In-memory mismatch filter excludes resolved replaced row, keeps row with error_message
        state = DataStatusState(GuiSettings())
        state.snapshot = snap
        state.catalog_mismatch_only = True
        self.assertEqual([c.ym_label for c in state.filtered_catalog_files()], ["2026-02"])

        # Table dict serializer clears active issue for resolved replaced row, keeps historical_mismatch
        dicts = {d["ym_label"]: d for d in catalog_files_to_table_dicts(snap.catalog_files)}
        self.assertEqual(dicts["2026-01"]["issue_summary"], "—")
        self.assertEqual(dicts["2026-01"]["full_issue"], "")
        self.assertIn("bar_count mismatch", dicts["2026-01"]["historical_mismatch"])
        self.assertEqual(dicts["2026-02"]["issue_summary"], "post-replace check failed")
        self.assertEqual(dicts["2026-02"]["full_issue"], "post-replace check failed")
        self.assertIn("bar_count mismatch", dicts["2026-02"]["historical_mismatch"])

        # Matrix helper clears historical mismatch_reason on replaced rows while preserving error_message
        matrix = {
            m.ym_label: m
            for m in build_symbol_month_matrix("AAPL", "1Min", snap.raw_files, snap.catalog_files)
        }
        self.assertIsNone(matrix["2026-01"].mismatch_reason)
        self.assertIsNone(matrix["2026-01"].error_message)
        self.assertIsNone(matrix["2026-02"].mismatch_reason)
        self.assertEqual(matrix["2026-02"].error_message, "post-replace check failed")

        # SQL mismatch_only filter guards mismatch_reason with status <> 'replaced'
        settings = GuiSettings(
            postgres=GuiPostgresSettings(
                host="127.0.0.1",
                port=5432,
                username="u",
                password="p",
                database="db",
            )
        )
        fake_cat = _FakeConnection(responses=[[{"cnt": 0}], []])
        query_catalog_files_page(
            settings,
            timeframe="1Min",
            mismatch_only=True,
            limit=50,
            offset=0,
            connect_fn=lambda _pg: fake_cat,
        )
        self.assertEqual(len(fake_cat.queries), 2)
        for q in fake_cat.queries:
            self.assertIn("n.mismatch_reason IS NOT NULL AND n.status <> 'replaced'", q)


class TestOfflineFallbackAndDiskVerification(unittest.TestCase):
    def test_load_snapshot_without_postgres_falls_back_to_disk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = Path(tmp) / "raw"
            (raw_dir / "AAPL").mkdir(parents=True)
            (raw_dir / "MSFT").mkdir(parents=True)
            cat_dir = Path(tmp) / "catalog"
            bt_dir = cat_dir / "data" / "bar" / "AAPL.SIM-1-MINUTE-LAST-EXTERNAL"
            bt_dir.mkdir(parents=True)
            (bt_dir / "part1.parquet").write_bytes(b"ok")

            settings = GuiSettings(raw_data_dir=raw_dir, catalog_path=cat_dir, postgres=None)
            snap = load_data_status_snapshot(settings)
            self.assertEqual(snap.source, "offline_disk")
            self.assertEqual(snap.summary.disk_raw_symbol_dirs, 2)
            self.assertEqual(snap.summary.disk_catalog_bar_types, 1)
            self.assertEqual(snap.summary.disk_catalog_parquet_files, 1)

    def test_load_snapshot_connection_error_falls_back(self) -> None:
        settings = GuiSettings(
            postgres=GuiPostgresSettings(
                host="127.0.0.1",
                port=5432,
                username="u",
                password="p",
                database="db",
            ),
            catalog_path=Path("/nonexistent/catalog"),
        )

        def _boom(_pg: GuiPostgresSettings) -> Any:
            raise OSError("connection refused")

        snap = load_data_status_snapshot(settings, connect_fn=_boom)
        self.assertEqual(snap.source, "offline_disk")
        self.assertIn("connection refused", snap.offline_reason or "")

    def test_load_snapshot_with_mock_connection(self) -> None:
        settings = GuiSettings(
            postgres=GuiPostgresSettings(
                host="127.0.0.1",
                port=5432,
                username="u",
                password="p",
                database="db",
            )
        )
        fake = _FakeConnection(
            responses=[
                # 1. timeframes
                [{"timeframe": "1Min"}],
                # 2. SQL summary KPI row
                [
                    {
                        "raw_total": 637418,
                        "raw_audited": 636557,
                        "raw_checked_only": 861,
                        "pending_tx": 636425,
                        "stale_tx": 0,
                        "cat_total": 132,
                        "cat_verified": 132,
                        "error_files": 0,
                        "total_assets": 33320,
                        "active_assets": 14467,
                        "inactive_assets": 18853,
                    }
                ],
                # 3. exchanges
                [{"exchange": "NASDAQ"}, {"exchange": "NYSE"}],
                # 4. years
                [{"year": 2026}, {"year": 2025}],
                # 5. assets count
                [{"cnt": 33320}],
                # 6. assets page
                [
                    {
                        "id": "1",
                        "symbol": "SPY",
                        "name": "SPDR",
                        "exchange": "NYSE",
                        "asset_class": "us_equity",
                        "status": "active",
                        "last_checked_at": None,
                        "last_audited_at": None,
                        "has_no_data": False,
                        "is_inactive_complete": False,
                        "raw_total": 100,
                        "raw_audited": 100,
                        "raw_checked_only": 0,
                        "cat_ok": 100,
                        "cat_stale": 0,
                        "cat_not_tx": 0,
                        "cat_failed": 0,
                        "cat_missing": 0,
                        "min_ym": 202001,
                        "max_ym": 202612,
                    }
                ],
                # 7. catalog count
                [{"cnt": 132}],
                # 8. catalog page
                [],
            ]
        )
        snap = load_data_status_snapshot(settings, connect_fn=lambda _pg: fake)
        self.assertEqual(snap.source, "postgres_live")
        self.assertEqual(snap.summary.total_assets, 33320)
        self.assertEqual(snap.summary.raw_total_files, 637418)
        # Regression guard: initial snapshot must NOT eagerly load all 637k raw rows
        self.assertEqual(snap.raw_files, [])
        self.assertEqual(len(snap.assets), 1)
        self.assertEqual(snap.assets[0].first_ym, "2020-01")
        self.assertEqual(snap.assets[0].last_ym, "2026-12")

    def test_paginated_query_helpers_and_symbol_detail(self) -> None:
        settings = GuiSettings(
            postgres=GuiPostgresSettings(
                host="127.0.0.1",
                port=5432,
                username="u",
                password="p",
                database="db",
            )
        )
        fake_assets = _FakeConnection(
            responses=[
                [{"cnt": 1}],
                [
                    {
                        "id": "1",
                        "symbol": "AAPL",
                        "name": "Apple Inc.",
                        "exchange": "NASDAQ",
                        "asset_class": "us_equity",
                        "status": "active",
                        "raw_total": 12,
                        "raw_audited": 12,
                        "raw_checked_only": 0,
                        "cat_ok": 12,
                        "cat_stale": 0,
                        "cat_not_tx": 0,
                        "cat_failed": 0,
                        "cat_missing": 0,
                        "min_ym": 202601,
                        "max_ym": 202612,
                    }
                ],
            ]
        )
        a_rows, a_total = query_assets_page(
            settings, timeframe="1Min", limit=50, offset=0, connect_fn=lambda _pg: fake_assets
        )
        self.assertEqual(a_total, 1)
        self.assertEqual(a_rows[0].symbol, "AAPL")

        fake_raw = _FakeConnection(
            responses=[
                [{"cnt": 500}],
                [
                    {
                        "symbol": "AAPL",
                        "timeframe": "1Min",
                        "year": 2026,
                        "month": 1,
                        "file_path": "/raw/AAPL/1Min/2026-01.parquet",
                        "is_checked": True,
                        "is_audited": True,
                        "audited_at": datetime.datetime(2026, 2, 1, 10, 0),
                        "catalog_status": None,
                    }
                ],
            ]
        )
        r_rows, r_total = query_raw_files_page(
            settings,
            timeframe="1Min",
            audit_status="audited",
            limit=200,
            offset=0,
            connect_fn=lambda _pg: fake_raw,
        )
        self.assertEqual(r_total, 500)
        self.assertEqual(r_rows[0].transform_status, "not_transformed")

        fake_cat = _FakeConnection(responses=[[{"cnt": 0}], []])
        c_rows, c_total = query_catalog_files_page(
            settings,
            timeframe="1Min",
            mismatch_only=True,
            limit=200,
            offset=0,
            connect_fn=lambda _pg: fake_cat,
        )
        self.assertEqual((c_rows, c_total), ([], 0))

        fake_sym = _FakeConnection(
            responses=[
                [
                    {
                        "symbol": "AAPL",
                        "timeframe": "1Min",
                        "year": 2026,
                        "month": 1,
                        "file_path": "/raw/AAPL/1Min/2026-01.parquet",
                        "is_checked": True,
                        "is_audited": True,
                    }
                ],
                [],
            ]
        )
        sym_raw, sym_cat = load_symbol_status_files(
            settings, symbol="AAPL", timeframe="1Min", connect_fn=lambda _pg: fake_sym
        )
        self.assertEqual(len(sym_raw), 1)
        self.assertEqual(len(sym_cat), 0)

        self.assertEqual(format_page_range(0, 200, 637418, "raw files"), "Showing 1–200 of 637,418 raw files")
        self.assertEqual(format_page_range(0, 0, 0, "assets"), "0 assets")

    def test_offline_disk_snapshot_respects_time_budget(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = Path(tmp) / "raw"
            (raw_dir / "AAPL").mkdir(parents=True)
            cat_dir = Path(tmp) / "catalog"
            (cat_dir / "data" / "bar" / "AAPL.SIM-1-MINUTE-LAST-EXTERNAL").mkdir(parents=True)
            snap = build_offline_disk_snapshot(raw_dir, cat_dir, scan_budget_s=0.5)
            self.assertEqual(snap.source, "offline_disk")
            self.assertEqual(snap.summary.disk_raw_symbol_dirs, 1)
            self.assertEqual(snap.summary.disk_catalog_bar_types, 1)

    def test_verify_paths_on_disk_and_symbol_disk_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p1 = Path(tmp) / "a.parquet"
            p2 = Path(tmp) / "b.parquet"
            p_missing = Path(tmp) / "missing.parquet"
            p1.write_bytes(b"1")
            p2.write_bytes(b"2")

            res = verify_paths_on_disk(
                [str(p1), f"{p1};{p2}", f"{p1};{p_missing}", str(p_missing)]
            )
            self.assertEqual(res[str(p1)], "present")
            self.assertEqual(res[f"{p1};{p2}"], "present")
            self.assertEqual(res[f"{p1};{p_missing}"], "missing")
            self.assertEqual(res[str(p_missing)], "missing")

            snap = build_snapshot_from_records(
                timeframe="1Min",
                asset_rows=[],
                audit_state_rows=[],
                bar_index_rows=[
                    {
                        "symbol": "AAPL",
                        "timeframe": "1Min",
                        "year": 2026,
                        "month": 1,
                        "file_path": str(p1),
                        "is_checked": True,
                        "is_audited": True,
                    }
                ],
                nautilus_rows=[
                    {
                        "symbol": "AAPL",
                        "timeframe": "1Min",
                        "venue": "SIM",
                        "bar_type": "AAPL.SIM-1-MINUTE-LAST-EXTERNAL",
                        "year": 2026,
                        "month": 1,
                        "status": "transformed",
                        "source_file_path": str(p1),
                        "catalog_file_path": str(p_missing),
                    }
                ],
            )
            raw_m, cat_m = verify_symbol_disk_status(snap.raw_files, snap.catalog_files)
            self.assertEqual(raw_m[(2026, 1)], "present")
            self.assertEqual(cat_m[(2026, 1)], "missing")


class TestAuditTrigger(unittest.TestCase):
    def test_build_audit_args(self) -> None:
        from gui.data_status.audit_trigger import build_audit_args

        self.assertEqual(build_audit_args(), [])
        self.assertEqual(build_audit_args(timeframe="  "), [])
        self.assertEqual(build_audit_args(timeframe="1Min"), ["--timeframe", "1Min"])

    def test_audit_job_state_launch_guards_and_reap(self) -> None:
        from collections.abc import Sequence

        from gui.data_status.audit_trigger import AuditJobState

        state = AuditJobState()
        self.assertFalse(state.can_launch(db_live=False))
        self.assertTrue(state.can_launch(db_live=True))

        ok, msg = state.launch(db_live=False)
        self.assertFalse(ok)
        self.assertIn("Postgres", msg)

        calls: list[tuple[list[str], Path]] = []

        def fake_launch(args: Sequence[str], log_path: Path) -> int:
            calls.append((list(args), log_path))
            return 4242

        ok, msg = state.launch(
            db_live=True,
            timeframe="1Min",
            log_path=Path("logs/test_audit.log"),
            launch_fn=fake_launch,
            pid_alive_fn=lambda _pid: True,
        )
        self.assertTrue(ok)
        self.assertIn("4242", msg)
        self.assertEqual(calls, [(["--timeframe", "1Min"], Path("logs/test_audit.log"))])
        self.assertFalse(state.can_launch(db_live=True, pid_alive_fn=lambda _pid: True))

        dup_ok, dup_msg = state.launch(
            db_live=True,
            launch_fn=fake_launch,
            pid_alive_fn=lambda _pid: True,
        )
        self.assertFalse(dup_ok)
        self.assertIn("already running", dup_msg)

        # Once process exits, job clears and can be launched again.
        self.assertFalse(state.is_running(pid_alive_fn=lambda _pid: False))
        self.assertTrue(state.can_launch(db_live=True, pid_alive_fn=lambda _pid: False))
        status = state.status_message(pid_alive_fn=lambda _pid: False)
        self.assertIsNotNone(status)
        self.assertIn("finished", status or "")

    def test_data_is_registered_at_root_and_viewer_at_viewer(self) -> None:
        from nicegui import app

        from gui.app import build_ui

        settings = GuiSettings(catalog_path=Path("/tmp/unused-catalog"))
        build_ui(settings)
        by_path = {getattr(r, "path", None): r for r in app.routes}
        self.assertIn("/", by_path)
        self.assertIn("/data", by_path)
        self.assertIn("/viewer", by_path)
        self.assertEqual(by_path["/"].endpoint.__module__, "gui.data_status.page")  # type: ignore[union-attr]
        self.assertEqual(by_path["/data"].endpoint.__module__, "gui.data_status.page")  # type: ignore[union-attr]
        self.assertEqual(by_path["/viewer"].endpoint.__module__, "gui.app")  # type: ignore[union-attr]


if __name__ == "__main__":
    unittest.main()
