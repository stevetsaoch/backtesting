"""Unit tests for the read-only Parquet content viewer loader, security, and decoding."""

from __future__ import annotations

import struct
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from gui.data_status.state import extract_table_row_payload
from gui.parquet_viewer.loader import (
    browse_directory,
    build_allowed_roots,
    detect_parquet_kind,
    format_file_size,
    read_parquet_metadata,
    read_parquet_page,
    resolve_allowed_path,
    split_parquet_paths,
)
from gui.parquet_viewer.models import ParquetPair
from gui.parquet_viewer.state import ParquetViewerState
from gui.settings import GuiSettings
from market_data.catalog_codec import FIXED_POINT_SCALE


def _encode_fixed128(value: float | None, *, signed: bool = True) -> bytes | None:
    if value is None:
        return None
    scaled = int(round(value * FIXED_POINT_SCALE))
    if signed:
        return scaled.to_bytes(16, byteorder="little", signed=True)
    return scaled.to_bytes(16, byteorder="little", signed=False)


def _write_nautilus_bars_parquet(
    path: Path,
    *,
    count: int = 5,
    row_group_size: int = 2,
    include_null: bool = False,
) -> tuple[list[int], list[float | None]]:
    base_dt = datetime(2025, 1, 15, 14, 30, 0, tzinfo=timezone.utc)  # 09:30 EST
    base_ns = int(base_dt.timestamp()) * 1_000_000_000
    ts_events = [base_ns + i * 60_000_000_000 for i in range(count)]
    ts_inits = [ts + 500_000 for ts in ts_events]
    opens: list[float | None] = [100.25 + i for i in range(count)]
    if include_null and count > 2:
        opens[1] = None
    highs = [101.5 + i for i in range(count)]
    lows = [99.75 + i for i in range(count)]
    closes = [101.0 + i for i in range(count)]
    volumes = [1250.0 + i * 10 for i in range(count)]

    f128 = pa.binary(16)
    schema = pa.schema(
        [
            pa.field("open", f128),
            pa.field("high", f128),
            pa.field("low", f128),
            pa.field("close", f128),
            pa.field("volume", f128),
            pa.field("ts_event", pa.uint64()),
            pa.field("ts_init", pa.uint64()),
        ]
    )
    table = pa.table(
        {
            "open": pa.array([_encode_fixed128(v, signed=True) for v in opens], type=f128),
            "high": pa.array([_encode_fixed128(v, signed=True) for v in highs], type=f128),
            "low": pa.array([_encode_fixed128(v, signed=True) for v in lows], type=f128),
            "close": pa.array([_encode_fixed128(v, signed=True) for v in closes], type=f128),
            "volume": pa.array([_encode_fixed128(v, signed=False) for v in volumes], type=f128),
            "ts_event": pa.array(ts_events, type=pa.uint64()),
            "ts_init": pa.array(ts_inits, type=pa.uint64()),
        },
        schema=schema,
    )
    pq.write_table(table, path, row_group_size=row_group_size)
    return ts_events, opens


def _write_raw_ohlcv_parquet(path: Path, count: int = 12) -> None:
    base_dt = datetime(2025, 7, 15, 13, 30, 0, tzinfo=timezone.utc)  # 09:30 EDT
    base_ns = int(base_dt.timestamp()) * 1_000_000_000
    table = pa.table(
        {
            "timestamp": pa.array([base_ns + i * 60_000_000_000 for i in range(count)], type=pa.int64()),
            "open": [50.0 + i for i in range(count)],
            "high": [51.0 + i for i in range(count)],
            "low": [49.0 + i for i in range(count)],
            "close": [50.5 + i for i in range(count)],
            "volume": [100 + i for i in range(count)],
        }
    )
    pq.write_table(table, path, row_group_size=5)


class TestParquetViewerAllowListAndSecurity(unittest.TestCase):
    def test_build_allowed_roots_and_repo_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cat_dir = base / "catalog"
            raw_dir = base / "raw"
            sum_dir = base / "summary"
            evt_dir = base / "events"
            repo_dir = base / "repo"
            for d in (cat_dir, raw_dir, sum_dir, evt_dir, repo_dir / "env"):
                d.mkdir(parents=True)
            idx_file = repo_dir / "env" / "index.parquet"
            pq.write_table(pa.table({"symbol": ["AAPL"]}), idx_file)

            settings = GuiSettings(
                catalog_path=cat_dir,
                raw_data_dir=raw_dir,
                summary_dir=sum_dir,
                events_dir=evt_dir,
            )
            roots = build_allowed_roots(settings, repo_root=repo_dir)
            categories = {r.category for r in roots}
            self.assertEqual(
                categories,
                {"raw_data", "catalog", "summary", "events", "repo_index"},
            )
            idx_root = next(r for r in roots if r.category == "repo_index")
            self.assertTrue(idx_root.is_file)
            self.assertTrue(idx_root.exists)

            resolved, matched = resolve_allowed_path(idx_file, roots)
            self.assertEqual(resolved, idx_file.resolve())
            self.assertEqual(matched.category, "repo_index")

            other_in_env = repo_dir / "env" / "other.parquet"
            pq.write_table(pa.table({"a": [1]}), other_in_env)
            with self.assertRaises(PermissionError):
                resolve_allowed_path(other_in_env, roots)

    def test_blocks_traversal_symlink_escape_and_invalid_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            allowed_dir = base / "allowed"
            outside_dir = base / "outside"
            allowed_dir.mkdir()
            outside_dir.mkdir()

            secret = outside_dir / "secret.parquet"
            pq.write_table(pa.table({"secret": ["nope"]}), secret)

            inside = allowed_dir / "ok.parquet"
            pq.write_table(pa.table({"ok": [1]}), inside)

            not_parquet = allowed_dir / "notes.txt"
            not_parquet.write_text("hello")

            escape_link = allowed_dir / "escape.parquet"
            escape_link.symlink_to(secret)

            settings = GuiSettings(
                catalog_path=allowed_dir,
                summary_dir=allowed_dir,
            )
            roots = build_allowed_roots(settings, repo_root=base / "no_repo")

            resolved, _ = resolve_allowed_path(inside, roots)
            self.assertEqual(resolved, inside.resolve())

            with self.assertRaises(PermissionError):
                resolve_allowed_path(allowed_dir / ".." / "outside" / "secret.parquet", roots)

            with self.assertRaises(PermissionError):
                resolve_allowed_path(secret, roots)

            with self.assertRaises(PermissionError):
                resolve_allowed_path(escape_link, roots)

            with self.assertRaises(ValueError):
                resolve_allowed_path(not_parquet, roots)

            with self.assertRaises(ValueError):
                resolve_allowed_path(allowed_dir, roots, expect_file=True)

            with self.assertRaises(ValueError):
                resolve_allowed_path("", roots)

            with self.assertRaises(ValueError):
                resolve_allowed_path("bad\x00.parquet", roots)

            with self.assertRaises(FileNotFoundError):
                resolve_allowed_path(allowed_dir / "missing.parquet", roots)


class TestParquetViewerBrowsing(unittest.TestCase):
    def test_browse_directory_filters_sorts_and_caps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root_dir = Path(tmp) / "raw"
            root_dir.mkdir()
            for sym in ("MSFT", "AAPL", "AA", "NVDA", "ABT"):
                (root_dir / sym).mkdir()
            (root_dir / ".hidden").mkdir()
            (root_dir / "notes.txt").write_text("ignore")
            pq.write_table(pa.table({"a": [1]}), root_dir / "zeta.parquet")
            pq.write_table(pa.table({"a": [2]}), root_dir / "alpha.parquet")

            settings = GuiSettings(catalog_path=root_dir, summary_dir=root_dir)
            roots = build_allowed_roots(settings, repo_root=Path(tmp) / "no_repo")
            root = roots[0]

            full = browse_directory(root)
            self.assertIsNone(full.error)
            names = [e.name for e in full.entries]
            # Directories come first, dotfiles & .txt excluded
            self.assertEqual(
                names,
                ["AA", "AAPL", "ABT", "MSFT", "NVDA", "alpha.parquet", "zeta.parquet"],
            )

            # Search prioritizes prefix match
            filtered = browse_directory(root, query="aa")
            self.assertEqual([e.name for e in filtered.entries], ["AA", "AAPL"])

            # Cap truncates cleanly
            capped = browse_directory(root, max_entries=3)
            self.assertTrue(capped.truncated)
            self.assertEqual(capped.total_matched, 7)
            self.assertEqual(len(capped.entries), 3)

            # Traversal outside root rejected
            outside = browse_directory(root, target_dir=Path(tmp).parent)
            self.assertIsNotNone(outside.error)


class TestParquetViewerMetadataDecodingAndPaging(unittest.TestCase):
    def test_nautilus_bars_decoded_vs_raw_and_dst_formatting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cat_file = Path(tmp) / "bars.parquet"
            ts_events, _opens = _write_nautilus_bars_parquet(
                cat_file, count=5, row_group_size=2, include_null=True
            )

            meta = read_parquet_metadata(cat_file)
            self.assertEqual(meta.kind, "nautilus_bars")
            self.assertEqual(meta.num_rows, 5)
            self.assertEqual(meta.num_row_groups, 3)
            self.assertTrue(meta.has_fixed128)
            self.assertTrue(meta.has_ns_timestamps)
            vol_col = next(c for c in meta.columns if c.name == "volume")
            open_col = next(c for c in meta.columns if c.name == "open")
            self.assertFalse(vol_col.signed_fixed128)
            self.assertTrue(open_col.signed_fixed128)

            decoded = read_parquet_page(cat_file, mode="decoded", page_index=0, page_size=50)
            self.assertIsNone(decoded.error)
            self.assertIn("ts_event_utc", decoded.column_names)
            self.assertIn("ts_event_et", decoded.column_names)
            self.assertEqual(decoded.rows[0]["open"], "100.25")
            self.assertEqual(decoded.rows[1]["open"], "null")
            self.assertEqual(decoded.rows[0]["volume"], "1250")
            # 2025-01-15 14:30 UTC == 09:30 EST
            self.assertEqual(decoded.rows[0]["ts_event_utc"], "2025-01-15 14:30:00.000")
            self.assertEqual(decoded.rows[0]["ts_event_et"], "2025-01-15 09:30:00.000")

            raw = read_parquet_page(cat_file, mode="raw", page_index=0, page_size=50)
            self.assertIsNone(raw.error)
            self.assertIn("ts_event", raw.column_names)
            self.assertNotIn("ts_event_utc", raw.column_names)
            self.assertTrue(raw.rows[0]["open"].startswith("0x"))
            self.assertEqual(raw.rows[0]["ts_event"], str(ts_events[0]))

    def test_raw_ohlcv_pagination_and_filtering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            raw_file = Path(tmp) / "raw.parquet"
            _write_raw_ohlcv_parquet(raw_file, count=12)

            meta = read_parquet_metadata(raw_file)
            self.assertEqual(meta.kind, "ohlcv_raw")
            self.assertEqual(meta.num_rows, 12)
            self.assertEqual(meta.num_row_groups, 3)

            # Page 0 (0..4)
            p0 = read_parquet_page(raw_file, mode="decoded", page_index=0, page_size=5)
            self.assertEqual(p0.total_pages, 3)
            self.assertEqual(p0.start_row, 0)
            self.assertEqual(p0.end_row, 5)
            self.assertEqual(p0.rows[0]["_row_idx"], "0")
            # 2025-07-15 13:30 UTC == 09:30 EDT
            self.assertEqual(p0.rows[0]["timestamp_utc"], "2025-07-15 13:30:00.000")
            self.assertEqual(p0.rows[0]["timestamp_et"], "2025-07-15 09:30:00.000")

            # Tail page requested far past end clamps cleanly
            tail = read_parquet_page(raw_file, mode="decoded", page_index=99, page_size=5)
            self.assertEqual(tail.page_index, 2)
            self.assertEqual(tail.start_row, 10)
            self.assertEqual(tail.end_row, 12)
            self.assertEqual(tail.rows[0]["_row_idx"], "10")
            self.assertEqual(len(tail.rows), 2)

            # Single-column filter
            filtered = read_parquet_page(
                raw_file,
                mode="decoded",
                page_index=0,
                page_size=50,
                filter_column="close",
                filter_text="55.5",
            )
            self.assertTrue(filtered.filter_active)
            self.assertEqual(filtered.filtered_total, 1)
            self.assertEqual(filtered.rows[0]["close"], "55.5")

            # Scan cap reports truncation
            capped = read_parquet_page(
                raw_file,
                mode="decoded",
                page_index=0,
                page_size=50,
                filter_text="5",
                max_filter_scan_rows=4,
            )
            self.assertTrue(capped.filter_truncated)

    def test_empty_and_corrupt_files_handled_gracefully(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            empty_file = Path(tmp) / "empty.parquet"
            schema = pa.schema([pa.field("symbol", pa.string()), pa.field("close", pa.float64())])
            pq.write_table(schema.empty_table(), empty_file)

            meta = read_parquet_metadata(empty_file)
            self.assertEqual(meta.num_rows, 0)
            page = read_parquet_page(empty_file)
            self.assertIsNone(page.error)
            self.assertEqual(page.total_rows, 0)
            self.assertEqual(page.rows, [])

            corrupt_file = Path(tmp) / "corrupt.parquet"
            corrupt_file.write_bytes(b"not a valid parquet file" + struct.pack("<I", 42))
            bad_page = read_parquet_page(corrupt_file)
            self.assertIsNotNone(bad_page.error)

    def test_helpers_and_kind_detection(self) -> None:
        self.assertEqual(split_parquet_paths(None), [])
        self.assertEqual(
            split_parquet_paths("/a.parquet; /b.parquet ;"),
            ["/a.parquet", "/b.parquet"],
        )
        self.assertEqual(format_file_size(None), "—")
        self.assertEqual(format_file_size(512), "512 B")
        self.assertEqual(format_file_size(2048), "2.0 KB")

        pair = ParquetPair(
            title="AAPL",
            raw_paths=["/raw/a.parquet"],
            catalog_paths=["/cat/a.parquet"],
            initial_side="catalog",
        )
        self.assertTrue(pair.has_both)

        summary_schema = pa.schema([pa.field("symbol", pa.string()), pa.field("close", pa.float64()), pa.field("atr", pa.float64())])
        self.assertEqual(detect_parquet_kind(summary_schema), "summary")

        events_schema = pa.schema([pa.field("event_type", pa.string()), pa.field("mission_id", pa.string())])
        self.assertEqual(detect_parquet_kind(events_schema), "events")

        generic_schema = pa.schema([pa.field("foo", pa.int64())])
        self.assertEqual(detect_parquet_kind(generic_schema), "generic")

        state = ParquetViewerState(GuiSettings())
        state.pair = pair
        self.assertEqual(state.paths_for_side("raw"), ["/raw/a.parquet"])
        self.assertEqual(state.paths_for_side("catalog"), ["/cat/a.parquet"])

    def test_extract_table_row_payload_and_no_parent_emit_in_inspect_slots(self) -> None:
        self.assertEqual(
            extract_table_row_payload({"file_path": "/a.parquet"}),
            {"file_path": "/a.parquet"},
        )
        self.assertEqual(
            extract_table_row_payload([{"file_path": "/b.parquet"}]),
            {"file_path": "/b.parquet"},
        )
        self.assertIsNone(extract_table_row_payload([]))
        self.assertIsNone(extract_table_row_payload("bad"))

        # Guard against NiceGUI 4.2.0 slotComponents regression ($parent.$emit misses ui.table)
        repo_root = Path(__file__).resolve().parents[2]
        for rel in (
            "gui/data_status/raw_files_tab.py",
            "gui/data_status/symbol_detail_dialog.py",
        ):
            src = (repo_root / rel).read_text()
            self.assertNotIn("$parent.$emit", src, f"{rel} still uses fragile $parent.$emit")
            self.assertIn("$event.view.getElement(", src, f"{rel} should emit via getElement(table.id)")


if __name__ == "__main__":
    unittest.main()
