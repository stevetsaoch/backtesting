# Module: `market_data/asset/`

## Purpose

The `market_data/asset/` subpackage syncs US equity asset metadata from Alpaca into `market_data.assets` using staging-table `COPY` bulk upserts and serves asset queries for auditing and universe construction.

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `market_data/asset/manager.py` | 101 | Fetches Alpaca asset list and invokes `AssetRepository` | `_enum_str()`, `AssetManager` |
| `market_data/asset/repository.py` | 196 | Parameterized CRUD & bulk staging-table upsert for `market_data.assets` | `_to_naive_local()`, `_enum_val()`, `AssetRepository` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        ST["market_data/startup.py"]
        AUD["market_data/data/auditor.py"]
        MAIN["main.py"]
        TST["tests/market_data/test_asset_sync.py"]
    end

    subgraph Asset["market_data/asset/"]
        MGR["manager.py"]
        REPO["repository.py"]
    end

    subgraph Repo["Imports From This Repo"]
        POOL["market_data/db/pool.py"]
        SCH["market_data/schemas.py"]
    end

    ST --> MGR
    ST --> REPO
    AUD --> REPO
    MAIN --> REPO
    TST --> MGR
    TST --> REPO
    MGR --> REPO
    MGR --> SCH
    REPO --> POOL
    REPO --> SCH
```

---

## Per-File Documentation & Connections

- **`market_data/asset/manager.py` (101L)** — imports `market_data.asset.repository.AssetRepository`, `market_data.schemas.{AssetFields, AssetSyncResult}`. Used by `market_data/startup.py` (16), `tests/market_data/test_asset_sync.py` (11).
- **`market_data/asset/repository.py` (196L)** — imports `market_data.db.pool.DatabasePool`, `market_data.schemas.{AssetFields, AssetSyncResult}`. Used by `main.py` (118), `market_data/asset/manager.py` (12), `market_data/data/auditor.py` (31), `market_data/startup.py` (17), `tests/market_data/test_asset_sync.py` (12).

---

## Related Documentation
- Sync flow: [market_data_sync.md](../../market_data_sync.md)
