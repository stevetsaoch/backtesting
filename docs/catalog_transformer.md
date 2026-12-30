# Nautilus catalog transformer (`transform_data.py`, `market_data/transformer/`, `market_data/catalog_codec.py`)

This reference document describes the pipeline that converts audited raw monthly Parquet bar files (tracked in `market_data.bar_index`) into NautilusTrader `ParquetDataCatalog` files, verifies existing catalog files by bar count and first and last UTC timestamps, and records status in `market_data.nautilus_bar_index`.

---

## End-to-End Transform & Audit Flow

```mermaid
flowchart TD
    CLI["python transform_data.py [flags]\n(market_data.transformer.runner.main)"] --> POOL["DatabasePool(POSTGRES_CONFIG)\n+ init_schema(pool)"]
    POOL --> READ["BarIndexRepository.get_audited()\n(market_data.bar_index)"]
    READ --> GROUP["Group BarIndexRecord by (symbol, timeframe)\noptional --limit, --symbols, --exchanges, --statuses"]
    GROUP --> EXEC["ThreadPoolExecutor(--workers, default 4)\n(disjoint symbol directories)"]

    EXEC --> CHECK{"Prior nautilus_bar_index\nstatus valid AND\nsource_audited_at >= bar.audited_at\nAND not --force?"}
    CHECK -- "Yes" --> SKIP["skipped_up_to_date"]
    CHECK -- "No" --> EXISTS{"Raw parquet\nfile exists?"}
    EXISTS -- "No" --> MISS["status = 'missing_raw'"]
    EXISTS -- "Yes" --> AUDIT["CatalogDataTransformer\nexpected_bar_summary vs inspect_catalog_files\n(count, first_ts, last_ts)"]

    AUDIT --> MATCH{"Existing catalog\nmatches raw?"}
    MATCH -- "Yes" --> AM["status = 'audited_match'"]
    MATCH -- "No" --> WRITE{"--dry-run?"}
    WRITE -- "Yes" --> DRY["Report only (no file/DB write)"]
    WRITE -- "No" --> REPLACE["Convert DataFrame -> Nautilus Bars\nWrite catalog interval parquet\nstatus = 'transformed' or 'replaced'"]

    AM --> UPSERT["NautilusBarIndexRepository.upsert()\n(market_data.nautilus_bar_index)"]
    MISS --> UPSERT
    REPLACE --> UPSERT
    UPSERT --> SUM["Print CatalogTransformSummary JSON"]
```

---

## Module Breakdown

| File | Responsibility | Key Symbols |
|---|---|---|
| `transform_data.py` | Thin CLI shim delegating to `market_data.transformer.runner:main` | None |
| `market_data/transformer/runner.py` | Multi-threaded orchestration, incremental skip logic, background launch, CLI parser | `RawBarIndexReader`, `NautilusBarIndexStore`, `CatalogTransformRunner`, `run_catalog_transform()`, `launch_transform_background()`, `main()` |
| `market_data/transformer/transformer.py` | Timeframe parsing, Nautilus `Equity`/`BarType` builders, Parquet→`Bar` conversion, interval file discovery, summary comparison | `MonthTransformOutcome`, `CatalogDataTransformer`, `resolve_bar_spec()`, `build_bar_type()`, `build_equity_instrument()`, `prepare_bars_df()`, `expected_bar_summary()`, `inspect_catalog_files()`, `compare_bar_summaries()` |
| `market_data/transformer/repository.py` | Parameterized Postgres CRUD for `market_data.nautilus_bar_index` | `NautilusBarIndexRepository` (`get_by_symbol()`, `get_by_symbols()`, `get_error_records()`, `upsert()`) |
| `market_data/repair.py` / `repair_errors.py` | Targeted error recovery orchestrator and CLI chaining `get_error_records()` → `BarDataAuditor.audit_target_months()` → `CatalogTransformRunner.transform_target_months()` | `run_error_repair()`, `launch_repair_background()`, `group_error_records()`, `is_spanning_catalog_error()`, `main()` |
| `market_data/catalog_codec.py` | Shared fast interval-filename parser and vectorized Arrow `fixed_size_binary[16]` decoder used by readers | `FIXED_POINT_SCALE`, `parse_iso_ns()`, `parse_interval_filename()`, `decode_fixed128_column()` |

---

## Shared Fixed-Point Codec (`market_data/catalog_codec.py`)

NautilusTrader stores bar prices and volumes as little-endian 128-bit fixed-point integers (`fixed_size_binary[16]`, scaled by `1e16`) in files named:

```text
YYYY-MM-DDTHH-MM-SS-NNNNNNNNNZ_YYYY-MM-DDTHH-MM-SS-NNNNNNNNNZ.parquet
```

`catalog_codec.py` provides two shared helpers reused by `market_data/provider/catalog_loader.py` and `gui/bar_loader.py`:
- **`parse_interval_filename(filename)`**: extracts `(start_ns, end_ns)` UTC from the filename so loaders can prune irrelevant files without opening Parquet footers.
- **`decode_fixed128_column(col, signed=...)`**: vectorized NumPy decode of Arrow `fixed_size_binary[16]` arrays into contiguous `float64` arrays while respecting Arrow array offsets and null bitmaps.

---

## CLI Usage & Flags

```bash
python transform_data.py                                        # incremental transform (4 workers)
python transform_data.py --symbols AAPL MSFT --force            # force re-audit & rewrite
python transform_data.py --exchanges NASDAQ --statuses active   # filter universe
python transform_data.py --limit 10 --dry-run                   # smoke test without writes
python transform_data.py --bg --log-file logs/transform_data.log
```

| Flag | Purpose |
|---|---|
| `--catalog-path` | Override `[nautilus].catalog_path` |
| `--venue` | Override `[venue].name` |
| `--timeframe` | Override `[market-data.audit].timeframe` |
| `--symbols` / `--exchanges` / `--statuses` | Scope audited rows queried from `market_data.bar_index` |
| `--workers` | Worker thread count (default `4`; each thread handles disjoint symbol directories) |
| `--limit` | Cap number of symbols processed (smoke testing) |
| `--force` | Ignore prior `source_audited_at` skip check |
| `--dry-run` | Audit and report without modifying catalog files or Postgres |
| `--background` / `--bg`, `--log-file` | Spawn detached subprocess logging to `logs/transform_data.log` |

---

## Invariants & Operational Notes
- **Idempotent incremental skips**: months whose prior `nautilus_bar_index.status` is in `{"transformed", "audited_match", "replaced"}` and whose `source_audited_at >= bar_rec.audited_at` are skipped unless `--force` is passed.
- **Post-replacement catalog stats**: after a non-dry-run replacement (`status = 'replaced'`), `catalog_bar_count`, `catalog_first_bar_at`, and `catalog_last_bar_at` are re-inspected from the newly written catalog file (matching what is on disk), while `mismatch_reason` is retained as audit history of what triggered replacement. `--dry-run` continues to report the pre-replacement catalog stats.
- **Disjoint symbol concurrency**: worker threads process distinct `(symbol, timeframe)` groups, avoiding write collisions on the same symbol's catalog directory.
- **Half-open month boundary contract**: each raw monthly partition covers `[month_start, month_end)` in UTC (open timestamps). Before shifting timestamps forward by `+bar_step` in `prepare_bars_df()`, `transform_and_audit_month()` defensively calls `filter_raw_bars_to_month()` to drop any out-of-window boundary bar (e.g. a stray `2026-01-01 00:00:00Z` bar in `2025-12` raw data), logging a warning. If filtering leaves zero rows, the month returns `skipped_empty`. The close-shifted catalog window remains `[month_start + bar_step, month_end]` so adjacent months stay disjoint, and `find_month_catalog_files()` continues to fail safely on genuinely cross-month catalog files.
- **Bounded spanning-month repair (`repair_errors.py`)**: when a `failed` row reports `"Existing catalog file(s) span outside month window: <file>"` covering `2..3` calendar months (e.g. a `2026-11` catalog file containing a leaked `2026-12-01 00:01:00Z` bar), `expand_spanning_error_targets()` expands the symbol's repair batch to include all covered months (e.g. `2026-11` + `2026-12`), re-audits them under `[month_start, month_end)`, and `CatalogTransformRunner.transform_target_months()` safely deletes the spanning file only after verifying every covered month is in the batch and has an audited raw Parquet file on disk. Files spanning `> 3` months or with missing raw data remain untouched and fail non-destructively.
- **Timestamp convention**: bar timestamps (`raw_*_bar_at`, `catalog_*_bar_at`) are stored as naive UTC; metadata timestamps follow the table convention documented in [architecture.md](architecture.md).
