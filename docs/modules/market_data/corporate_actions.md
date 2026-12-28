# Module: `market_data/corporate_actions/`

## Purpose

The `market_data/corporate_actions/` subpackage syncs Alpaca corporate actions (splits, dividends, mergers, symbol changes) into `market_data.corporate_actions` using composite `(id, symbol)` primary keys and full JSONB payloads.

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `market_data/corporate_actions/manager.py` | 281 | Fetches/normalizes multi-symbol Alpaca corporate action records with rate limiting | `DEFAULT_CORPORATE_ACTIONS_START`, `parse_corporate_action_items()`, `parse_corporate_action_item()`, `CorporateActionsManager`, `main()` |
| `market_data/corporate_actions/repository.py` | 204 | Parameterized CRUD for `market_data.corporate_actions` | `_to_naive_local()`, `CorporateActionsRepository` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        ST["market_data/startup.py"]
        MAIN["main.py"]
        TST["tests/market_data/\ntest_calendar_and_corporate_actions.py"]
    end

    subgraph CA["market_data/corporate_actions/"]
        MGR["manager.py"]
        REPO["repository.py"]
    end

    subgraph Repo["Imports From This Repo"]
        CFG["config.py"]
        RL["market_data/rate_limiter.py"]
        DB["market_data/db/pool.py"]
        SCH["market_data/schemas.py"]
    end

    ST --> MGR
    ST --> REPO
    MAIN --> REPO
    TST --> MGR
    TST --> REPO
    MGR --> REPO
    MGR --> CFG
    MGR --> RL
    MGR --> DB
    MGR --> SCH
    REPO --> DB
    REPO --> SCH
```

---

## Per-File Documentation & Connections

- **`market_data/corporate_actions/manager.py` (281L)** — imports `config`, `market_data.corporate_actions.repository.CorporateActionsRepository`, `market_data.rate_limiter.AlpacaRateLimiter`, `market_data.db.{DatabasePool, init_schema}`, `market_data.schemas.{CorporateActionFields, CorporateActionsSyncResult}`. Used by `market_data/startup.py` (20), `tests/market_data/test_calendar_and_corporate_actions.py` (14).
- **`market_data/corporate_actions/repository.py` (204L)** — imports `market_data.db.pool.DatabasePool`, `market_data.schemas.{CorporateActionFields, CorporateActionsSyncResult}`. Used by `main.py` (120), `market_data/corporate_actions/manager.py` (13), `market_data/startup.py` (21), `tests/market_data/test_calendar_and_corporate_actions.py` (19).

---

## Related Documentation
- Sync flow: [market_data_sync.md](../../market_data_sync.md)
