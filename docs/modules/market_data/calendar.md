# Module: `market_data/calendar/`

## Purpose

The `market_data/calendar/` subpackage fetches Alpaca US market calendar entries, derives DST-aware UTC session open/close timestamps from `America/New_York`, and upserts them into `market_data.market_calendar`.

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `market_data/calendar/manager.py` | 165 | Fetches Alpaca calendar rows, converts ET→UTC, runs standalone CLI | `NY_TZ`, `DEFAULT_CALENDAR_START`, `_parse_et_datetime()`, `et_to_naive_utc()`, `parse_calendar_item()`, `MarketCalendarManager` |
| `market_data/calendar/repository.py` | 148 | Parameterized Postgres CRUD for `market_data.market_calendar` | `_to_naive()`, `MarketCalendarRepository` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        ST["market_data/startup.py"]
        MAIN["main.py"]
        TST["tests/market_data/\ntest_calendar_and_corporate_actions.py"]
    end

    subgraph Cal["market_data/calendar/"]
        MGR["manager.py"]
        REPO["repository.py"]
    end

    subgraph Repo["Imports From This Repo"]
        CFG["config.py"]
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
    MGR --> DB
    MGR --> SCH
    REPO --> DB
    REPO --> SCH
```

---

## Per-File Documentation & Connections

- **`market_data/calendar/manager.py` (165L)** — imports `config.{ALPACA_CONFIG, POSTGRES_CONFIG}`, `market_data.calendar.repository.MarketCalendarRepository`, `market_data.db.{DatabasePool, init_schema}`, `market_data.schemas.{MarketCalendarFields, MarketCalendarSyncResult}`. Used by `market_data/startup.py` (18), `tests/market_data/test_calendar_and_corporate_actions.py` (9).
- **`market_data/calendar/repository.py` (148L)** — imports `market_data.db.pool.DatabasePool`, `market_data.schemas.{MarketCalendarFields, MarketCalendarSyncResult}`. Used by `main.py` (119), `market_data/calendar/manager.py` (12), `market_data/startup.py` (19), `tests/market_data/test_calendar_and_corporate_actions.py` (13).

---

## Related Documentation
- Sync flow: [market_data_sync.md](../../market_data_sync.md)
