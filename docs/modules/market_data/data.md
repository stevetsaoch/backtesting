# Module: `market_data/data/`

## Purpose

The `market_data/data/` subpackage implements the resumable Alpaca monthly bar auditor (`BarDataAuditor`) and the Postgres repositories backing `market_data.bar_index` and `market_data.symbol_audit_state`.

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `market_data/data/auditor/__init__.py` | 41 | Re-exports `BarDataAuditor`, `AlpacaRateLimiter`, `run_data_audit`, `launch_audit_background`, `main`, and helpers | `BarDataAuditor`, `AlpacaRateLimiter`, `run_data_audit()`, `launch_audit_background()`, `main()` |
| `market_data/data/auditor/__main__.py` | 6 | Module entrypoint for `python -m market_data.data.auditor` | None |
| `market_data/data/auditor/cli.py` | 248 | CLI parser, `run_data_audit()`, and `launch_audit_background()` | `launch_audit_background()`, `run_data_audit()`, `main()` |
| `market_data/data/auditor/core.py` | 609 | `BarDataAuditor` orchestration, symbol skips, progressive 4-count rule, and mismatch checks | `BarDataAuditor` |
| `market_data/data/auditor/fetcher.py` | 171 | Alpaca bar fetch helpers and batched month discovery | Fetcher helpers |
| `market_data/data/auditor/helpers.py` | 194 | Argument parsers, UTC month bounds, atomic Parquet writer, and bar comparison helpers | `parse_timeframe()`, `parse_feed()`, `parse_adjustment()`, `parse_asof()`, `month_bounds_utc()`, `canonical_filename()`, `bars_match_first_and_last()` |
| `market_data/data/repository.py` | 301 | CRUD for `market_data.bar_index` and `market_data.symbol_audit_state` | `BarIndexRepository`, `SymbolAuditStateRepository` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        CLI["audit_data.py"]
        ST["market_data/startup.py"]
        TR["market_data/transformer/runner.py"]
        TST["tests/market_data/\ntest_data_auditor.py\ntest_calendar_and_corporate_actions.py"]
    end

    subgraph Data["market_data/data/"]
        AUD["auditor/"]
        REPO["repository.py"]
    end

    subgraph Repo["Imports From This Repo"]
        CFG["config.py"]
        AS["market_data/asset/repository.py"]
        DB["market_data/db/pool.py"]
        RL["market_data/rate_limiter.py"]
        SCH["market_data/schemas.py"]
        RSCH["schemas.py (DataAuditConfig)"]
    end

    CLI --> AUD
    ST --> AUD
    TR --> REPO
    TST --> AUD
    AUD --> REPO
    AUD --> CFG
    AUD --> AS
    AUD --> DB
    AUD --> RL
    AUD --> SCH
    AUD --> RSCH
    REPO --> DB
    REPO --> SCH
```

---

## Per-File Documentation & Connections

- **`market_data/data/auditor/` package** replaces the former monolithic `auditor.py`. It imports `config`, `market_data.asset.repository.AssetRepository`, `market_data.data.repository.{BarIndexRepository, SymbolAuditStateRepository}`, `market_data.db.{DatabasePool, init_schema}`, `market_data.schemas`, `schemas.DataAuditConfig`, and `market_data.rate_limiter.AlpacaRateLimiter`. It is used by `audit_data.py`, `market_data/startup.py`, `tests/market_data/test_data_auditor.py`, and `tests/market_data/test_calendar_and_corporate_actions.py`.
- **`market_data/data/repository.py` (301L)** imports `market_data.db.pool.DatabasePool` and `market_data.schemas.{BarIndexRecord, SymbolAuditState}`. It is used by `market_data/data/auditor/` and `market_data/transformer/runner.py`.

---

## Related Documentation
- Audit decision tree: [bar_data_auditor.md](../../bar_data_auditor.md)
