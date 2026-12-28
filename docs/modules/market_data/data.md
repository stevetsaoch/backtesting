# Module: `market_data/data/`

## Purpose

The `market_data/data/` subpackage implements the resumable Alpaca monthly bar auditor (`BarDataAuditor`) and the Postgres repositories backing `market_data.bar_index` and `market_data.symbol_audit_state`.

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `market_data/data/auditor.py` | 1074 | Downloads, normalizes, verifies, and atomically writes monthly Parquet bars with adaptive rate limiting | `parse_timeframe()`, `parse_feed()`, `parse_adjustment()`, `parse_asof()`, `month_bounds_utc()`, `canonical_filename()`, `bars_match_first_and_last()`, `BarDataAuditor`, `launch_audit_background()`, `run_data_audit()`, `main()` |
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
        AUD["auditor.py"]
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

- **`market_data/data/auditor.py` (1074L)** — imports `config`, `market_data.asset.repository.AssetRepository`, `market_data.data.repository.{BarIndexRepository, SymbolAuditStateRepository}`, `market_data.db.{DatabasePool, init_schema}`, `market_data.schemas`, `schemas.DataAuditConfig`, `market_data.rate_limiter.AlpacaRateLimiter`. Used by `audit_data.py` (3), `market_data/startup.py` (22), `tests/market_data/{test_data_auditor,test_calendar_and_corporate_actions}.py`.
- **`market_data/data/repository.py` (301L)** — imports `market_data.db.pool.DatabasePool`, `market_data.schemas.{BarIndexRecord, SymbolAuditState}`. Used by `market_data/data/auditor.py` (32), `market_data/transformer/runner.py` (385).

---

## Related Documentation
- Audit decision tree: [bar_data_auditor.md](../../bar_data_auditor.md)
