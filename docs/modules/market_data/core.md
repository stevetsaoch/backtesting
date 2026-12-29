# Module: `market_data/` (Top-Level Core)

## Purpose

The top-level files of `market_data/` provide the system startup orchestrator (`startup.py`), shared Pydantic V2 schemas (`schemas.py`), the adaptive Alpaca API rate limiter (`rate_limiter.py`), and the fast Nautilus Parquet fixed-point codec (`catalog_codec.py`).

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `market_data/catalog_codec.py` | 70 | Interval filename parser & vectorized Arrow `fixed_size_binary[16]` decoder | `FIXED_POINT_SCALE`, `TWO_POW_64`, `parse_iso_ns()`, `parse_interval_filename()`, `decode_fixed128_column()` |
| `market_data/rate_limiter.py` | 151 | Adaptive token/header-aware Alpaca API rate limiter | `AlpacaRateLimiter` |
| `market_data/schemas.py` | 337 | All `market_data` Pydantic V2 DTOs & sync/audit/transform/summary models | `MarketSession` (`overnight`/`pre`/`rth`/`post`), `AssetFields`, `AssetSyncResult`, `SystemStartupResult`, `MarketCalendarFields`, `CorporateActionFields`, `BarIndexRecord`, `SymbolAuditState`, `DataAuditSummary`, `NautilusBarIndexRecord`, `CatalogTransformSummary`, `SummaryIndexRecord`, `SummarySymbolRecord`, `MonthSummaryResult`, `SummaryRunReport`, etc. |
| `market_data/startup.py` | 461 | End-to-end startup orchestration (volume check → `pgdata` → compose → Postgres → assets/calendar/corporate actions → optional bg audit / `--run-summary`) | `StartupError`, `verify_volume_mounted()`, `ensure_pgdata_dir()`, `start_database()`, `startup_sync_*()`, `launch_background_data_audit()`, `system_startup()`, `main()` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        S_CLI["startup.py"]
        GUI_BL["gui/bar_loader.py"]
        PROV["market_data/provider/*"]
        SYNC["market_data/{asset,calendar,corporate_actions}/*"]
        DATA["market_data/data/*"]
        TRANS["market_data/transformer/*"]
        SUM["market_data/summary/*"]
        TST["tests/market_data/*\ntests/backtesting/*"]
    end

    subgraph Core["market_data/ (top-level)"]
        ST["startup.py"]
        SCH["schemas.py"]
        RL["rate_limiter.py"]
        CC["catalog_codec.py"]
    end

    S_CLI --> ST
    GUI_BL --> CC
    PROV --> CC
    PROV --> SCH
    SYNC --> RL
    SYNC --> SCH
    DATA --> RL
    DATA --> SCH
    TRANS --> SCH
    SUM --> SCH
    ST --> SUM
    ST --> SYNC
    ST --> DATA
    ST --> SCH
    TST --> ST
    TST --> SCH
    TST --> RL
```

---

## Per-File Documentation & Connections

- **`market_data/catalog_codec.py` (70L)** — leaf module (no repo imports). Used by `gui/bar_loader.py` (line 13) and `market_data/provider/catalog_loader.py` (line 50).
- **`market_data/rate_limiter.py` (151L)** — leaf module (no repo imports). Used by `market_data/corporate_actions/manager.py` (line 14) and `market_data/data/auditor.py` (line 213).
- **`market_data/schemas.py` (266L)** — leaf Pydantic schema hub imported by every `market_data/*` subpackage, `tests/market_data/*`, `tests/backtesting/test_mission_refactor.py`, and `tests/backtesting/test_session_alignment.py`.
- **`market_data/startup.py` (445L)** — imports `config`, `schemas`, `market_data.db`, `market_data.schemas`, `market_data.{asset,calendar,corporate_actions}.{manager,repository}`, and `market_data.data.auditor`. Used by `startup.py` (line 3) and `tests/market_data/test_startup.py` (line 15).

---

## Related Documentation
- Startup flow: [startup_pipeline.md](../../startup_pipeline.md)
- Codec usage in GUI: [gui.md](../gui.md)
