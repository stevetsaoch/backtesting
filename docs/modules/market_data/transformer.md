# Module: `market_data/transformer/`

## Purpose

The `market_data/transformer/` subpackage transforms audited raw monthly Parquet bar files into NautilusTrader `ParquetDataCatalog` interval files, audits existing catalog files by count and first/last timestamp, and persists status in `market_data.nautilus_bar_index`.

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `market_data/transformer/repository.py` | 210 | Parameterized CRUD for `market_data.nautilus_bar_index` | `NautilusBarIndexRepository` |
| `market_data/transformer/runner.py` | 522 | Multi-threaded orchestration, incremental skip logic, background launch, CLI parser | `RawBarIndexReader`, `NautilusBarIndexStore`, `CatalogTransformRunner`, `launch_transform_background()`, `run_catalog_transform()`, `main()` |
| `market_data/transformer/transformer.py` | 573 | Timeframe parsing, Nautilus `Equity`/`BarType` builders, Parquet→`Bar` conversion, summary comparison | `MonthTransformOutcome`, `dt_to_epoch_ns()`, `epoch_ns_to_naive_utc()`, `resolve_bar_spec()`, `build_bar_type()`, `build_equity_instrument()`, `prepare_bars_df()`, `expected_bar_summary()`, `parse_catalog_interval_ns()`, `inspect_catalog_files()`, `compare_bar_summaries()`, `CatalogDataTransformer` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        CLI["transform_data.py"]
        MAIN["main.py"]
        PROV["market_data/provider/catalog_loader.py"]
        TST["tests/market_data/\ntest_catalog_transformer.py\ntest_provider.py\ntests/backtesting/test_mission_refactor.py"]
    end

    subgraph Trans["market_data/transformer/"]
        RUN["runner.py"]
        TRF["transformer.py"]
        REPO["repository.py"]
    end

    subgraph Repo["Imports From This Repo"]
        CFG["config.py"]
        DR["market_data/data/repository.py"]
        DB["market_data/db/pool.py"]
        SCH["market_data/schemas.py"]
    end

    CLI --> RUN
    MAIN --> REPO
    PROV --> TRF
    TST --> RUN
    TST --> TRF
    RUN --> TRF
    RUN --> REPO
    RUN --> CFG
    RUN --> DR
    RUN --> DB
    RUN --> SCH
    TRF --> SCH
    REPO --> DB
    REPO --> SCH
```

---

## Per-File Documentation & Connections

- **`market_data/transformer/repository.py` (210L)** — imports `market_data.db.pool.DatabasePool`, `market_data.schemas.NautilusBarIndexRecord`. Used by `main.py` (130), `market_data/transformer/runner.py` (387).
- **`market_data/transformer/runner.py` (522L)** — imports `config`, `market_data.data.repository.BarIndexRepository`, `market_data.db.{DatabasePool, init_schema}`, `market_data.schemas`, `market_data.transformer.{repository,transformer}`. Used by `transform_data.py` (3), `tests/market_data/test_catalog_transformer.py` (15).
- **`market_data/transformer/transformer.py` (573L)** — imports `market_data.schemas.NautilusTransformStatus`. Used by `market_data/provider/catalog_loader.py` (20), `market_data/transformer/runner.py` (22), `tests/market_data/{test_catalog_transformer,test_provider}.py`, `tests/backtesting/test_mission_refactor.py` (29).

---

## Related Documentation
- Full transform flow: [catalog_transformer.md](../../catalog_transformer.md)
